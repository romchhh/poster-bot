import asyncio
import logging
import random
from urllib.parse import quote, urlencode

from .config import Settings
from .errors import RateLimited, SessionExpired
from .extractor import extract_posts, json_blobs_from_html, json_blobs_from_response
from .media import MediaDownloader
from .models import Post
from .session import BASE_URL, SessionManager, check_url, has_auth_cookie, proxy_args
from .storage import Storage

log = logging.getLogger(__name__)


def search_url(query: str, mode: str = "keyword", recent: bool = True) -> str:
    if mode not in ("keyword", "topic"):
        raise ValueError("mode: 'keyword' або 'topic'")
    params = {"q": query.lstrip("#"), "serp_type": "tags" if mode == "topic" else "default"}
    if recent:
        params["filter"] = "recent"
    return f"{BASE_URL}/search?{urlencode(params)}"


class ThreadsParser:
    """async with ThreadsParser(settings) as parser: await parser.collect([...])"""

    def __init__(self, settings: Settings | None = None, processors: list | None = None):
        self.s = settings or Settings()
        self.processors = processors or []
        self.sessions = SessionManager(self.s)
        self.storage = Storage(self.s.db_file)
        self.media = MediaDownloader(self.s)
        self._pw = self._browser = self._context = None
        self._lock = asyncio.Lock()      # один акаунт - один запит одночасно
        self._first = True

    async def __aenter__(self):
        try:
            state = self.sessions.load()
            from playwright.async_api import async_playwright
            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(
                headless=self.s.headless, **proxy_args(self.s))
            self._context = await self._browser.new_context(
                storage_state=state, locale=self.s.locale, timezone_id=self.s.timezone,
                viewport={"width": 1280, "height": 900})
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def close(self):
        for obj, method in ((self._context, "close"), (self._browser, "close"), (self._pw, "stop")):
            if obj:
                try:
                    await getattr(obj, method)()
                except Exception:
                    log.debug("Помилка під час закриття", exc_info=True)
        self._context = self._browser = self._pw = None
        await self.media.close()
        self.storage.close()

    async def _throttle(self):
        if self.storage.requests_last_day(self.s.account) >= self.s.daily_limit:
            raise RateLimited(f"Вичерпано локальний ліміт {self.s.daily_limit} за 24 год")
        if not self._first:
            await asyncio.sleep(random.uniform(self.s.min_delay, self.s.max_delay))
        self._first = False
        self.storage.log_request(self.s.account)

    async def _scrape(self, url: str, query: str, limit: int) -> list[Post]:
        async with self._lock:
            await self._throttle()
            page = await self._context.new_page()
            found: dict[str, Post] = {}
            tasks: set[asyncio.Task] = set()
            limited = False

            def add(blob):
                for post in extract_posts(blob, query):
                    found.setdefault(post.id, post)

            async def read(response):
                try:
                    for blob in json_blobs_from_response(await response.text()):
                        add(blob)
                except Exception:
                    log.debug("Не вдалося прочитати відповідь", exc_info=True)

            def on_response(response):
                nonlocal limited
                if "/graphql" not in response.url:
                    return
                if response.status == 429:
                    limited = True
                    return
                task = asyncio.create_task(read(response))
                tasks.add(task)

            page.on("response", on_response)
            try:
                resp = await page.goto(url, wait_until="domcontentloaded",
                                       timeout=self.s.nav_timeout_ms)
                if resp and resp.status == 429:
                    raise RateLimited("HTTP 429 від Threads")
                await page.wait_for_timeout(4000)
                check_url(page.url)
                if not has_auth_cookie(await self._context.cookies()):
                    raise SessionExpired("Threads скинув сесію")
                # перша порція даних вшита прямо в HTML
                for blob in json_blobs_from_html(await page.content()):
                    add(blob)

                idle = 0
                for _ in range(self.s.scrolls):
                    if len(found) >= limit or limited or idle >= 2:
                        break
                    before = len(found)
                    await page.mouse.wheel(0, random.randint(2500, 4000))
                    await page.wait_for_timeout(random.randint(2000, 4000))
                    idle = idle + 1 if len(found) == before else 0

                if tasks:
                    await asyncio.gather(*tasks)
                if limited and not found:
                    raise RateLimited("Threads повернув 429")
                if not found:
                    log.warning("0 постів для %r. Або немає результатів, або Threads "
                                "змінив формат даних (див. extractor.py)", query)
                # зберігаємо оновлені cookies, щоб сесія жила довше
                self.sessions.save(await self._context.storage_state())
            finally:
                await page.close()
            return list(found.values())[:limit]

    async def search(self, query: str, *, mode: str = "keyword",
                     recent: bool = True, limit: int = 30) -> list[Post]:
        return await self._scrape(search_url(query, mode, recent), query, limit)

    async def profile(self, username: str, *, limit: int = 20) -> list[Post]:
        """Пости конкретного видання/автора."""
        name = username.lstrip("@")
        posts = await self._scrape(f"{BASE_URL}/@{quote(name, safe='._')}", f"@{name}", limit * 3)
        return [p for p in posts if p.author.username.lower() == name.lower()][:limit]

    async def _ingest(self, posts: list[Post]) -> list[Post]:
        fresh = []
        for post in posts:
            if self.storage.exists(post.id):
                continue
            for processor in self.processors:
                post = await processor(post)
                if post is None:
                    break
            if post is None:
                continue
            if self.s.download_media:
                await self.media.download(post)
            if self.storage.add(post):
                fresh.append(post)
        return fresh

    async def collect(self, keywords=(), topics=(), profiles=(), limit: int = 30) -> list[Post]:
        """Один прохід по всіх джерелах. Повертає тільки нові пости."""
        jobs = ([(self.search, q, {"mode": "keyword"}) for q in keywords]
                + [(self.search, q, {"mode": "topic"}) for q in topics]
                + [(self.profile, u, {}) for u in profiles])
        fresh = []
        for func, arg, kwargs in jobs:
            fresh += await self._ingest(await func(arg, limit=limit, **kwargs))
        return fresh

    async def monitor(self, on_post, interval: int = 900, **sources):
        """Постійний моніторинг. on_post - ваша async-функція.

        Пост стає 'done' тільки після успішної обробки, інакше 'failed'.
        SessionExpired/ChallengeRequired пробрасуються нагору: потрібна людина.
        """
        while True:
            try:
                for post in await self.collect(**sources):
                    try:
                        await on_post(post)
                        self.storage.mark(post.id, "done")
                    except Exception:
                        log.exception("Обробка поста %s впала", post.id)
                        self.storage.mark(post.id, "failed")
                pause = interval
            except RateLimited as e:
                log.warning("%s. Пауза 1 год", e)
                pause = 3600
            except (OSError, TimeoutError) as e:
                log.warning("Мережа: %s", e)
                pause = interval
            except Exception as e:
                if type(e).__module__.startswith("playwright"):
                    log.warning("Браузер: %s", e)
                    pause = interval
                else:
                    raise
            await asyncio.sleep(pause)
