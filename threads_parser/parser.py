import asyncio
import logging
import platform
import random
from datetime import datetime, timezone
from pathlib import Path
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


def _sort_posts(posts: list[Post]) -> list[Post]:
    """Newest first; undated posts last."""
    epoch = datetime.fromtimestamp(0, tz=timezone.utc)

    def key(p: Post):
        dt = p.published_at
        if dt is None:
            return (1, epoch)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (0, dt)

    return sorted(posts, key=key, reverse=True)


def _chromium_executable() -> str | None:
    """Prefer an already-installed Chromium when Playwright guesses the wrong arch."""
    root = Path(
        __import__("os").environ.get("PLAYWRIGHT_BROWSERS_PATH")
        or (Path.home() / "Library/Caches/ms-playwright")
    )
    machine = platform.machine().lower()
    prefer = ("arm64", "aarch64") if ("arm" in machine or "aarch" in machine) else ("x64", "amd64")
    other = ("x64",) if prefer[0].startswith("arm") else ("arm64", "aarch64")
    for arch in (*prefer, *other):
        for pattern in (
            f"chromium_headless_shell-*/chrome-headless-shell-mac-{arch}/chrome-headless-shell",
            f"chromium-*/chrome-mac-{arch}/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            f"chromium-*/chrome-mac-{arch}/chrome",
        ):
            matches = sorted(root.glob(pattern), reverse=True)
            for path in matches:
                if path.is_file():
                    return str(path)
    return None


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
            launch_kwargs = {"headless": self.s.headless, **proxy_args(self.s)}
            exe = _chromium_executable()
            if exe:
                launch_kwargs["executable_path"] = exe
            try:
                self._browser = await self._pw.chromium.launch(**launch_kwargs)
            except Exception:
                if "executable_path" in launch_kwargs:
                    launch_kwargs.pop("executable_path", None)
                    self._browser = await self._pw.chromium.launch(**launch_kwargs)
                else:
                    raise
            self._context = await self._browser.new_context(
                storage_state=state, locale=self.s.locale, timezone_id=self.s.timezone,
                viewport={"width": 1280, "height": 900},
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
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
                    await asyncio.gather(*tasks, return_exceptions=True)
                    tasks.clear()
                if limited and not found:
                    raise RateLimited("Threads повернув 429")
                if not found:
                    log.warning("0 постів для %r. Або немає результатів, або Threads "
                                "змінив формат даних (див. extractor.py)", query)
                # зберігаємо оновлені cookies, щоб сесія жила довше
                self.sessions.save(await self._context.storage_state())
            finally:
                for task in list(tasks):
                    if not task.done():
                        task.cancel()
                await page.close()
            return _sort_posts(list(found.values()))[:limit]

    async def search(self, query: str, *, mode: str = "keyword",
                     recent: bool = True, limit: int = 30) -> list[Post]:
        return await self._scrape(search_url(query, mode, recent), query, limit)

    async def profile(self, username: str, *, limit: int = 20) -> list[Post]:
        """Пости конкретного видання/автора."""
        name = username.lstrip("@")
        posts = await self._scrape(f"{BASE_URL}/@{quote(name, safe='._')}", f"@{name}", limit * 3)
        return [p for p in posts if p.author.username.lower() == name.lower()][:limit]

    async def _ingest(self, posts: list[Post], *, persist: bool = True) -> list[Post]:
        fresh = []
        seen_local: set[str] = set()
        for post in posts:
            if post.id in seen_local:
                continue
            if persist and self.storage.exists(post.id):
                continue
            for processor in self.processors:
                post = await processor(post)
                if post is None:
                    break
            if post is None:
                continue
            if self.s.download_media:
                await self.media.download(post)
            if persist:
                if not self.storage.add(post):
                    continue
            seen_local.add(post.id)
            fresh.append(post)
        return fresh

    async def collect(
        self,
        keywords=(),
        topics=(),
        profiles=(),
        limit: int = 30,
        *,
        persist: bool = True,
    ) -> list[Post]:
        """Один прохід по всіх джерелах.

        persist=True (CLI/monitor): дедуп у локальній SQLite.
        persist=False (SkyPost poll): без глобального дедупу — фільтр на стороні бота
        по кожній папці, інакше пост «згорає» після невдалої доставки / між scope.
        """
        jobs = ([(self.search, q, {"mode": "keyword"}) for q in keywords]
                + [(self.search, q, {"mode": "topic"}) for q in topics]
                + [(self.profile, u, {}) for u in profiles])
        fresh: list[Post] = []
        seen: set[str] = set()
        for func, arg, kwargs in jobs:
            batch = await self._ingest(
                await func(arg, limit=limit, **kwargs), persist=persist
            )
            for post in batch:
                if post.id in seen:
                    continue
                seen.add(post.id)
                fresh.append(post)
        return _sort_posts(fresh)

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
