"""Логін в акаунт і збереження сесії (cookies + localStorage).

Пароль модуль не бачить і не зберігає: ви логінитесь самі у вікні браузера
(включно з 2FA), а ми забираємо готову сесію. На сервер без екрана переносимо
файл data/sessions/<account>.json.
"""
import json
import os
import time
from pathlib import Path

from .config import Settings
from .errors import ChallengeRequired, SessionExpired

BASE_URL = "https://www.threads.com"
DOMAINS = ("threads.com", "threads.net", "instagram.com")


def has_auth_cookie(cookies: list[dict]) -> bool:
    now = time.time()
    for c in cookies:
        domain = c.get("domain", "").lstrip(".")
        if (c.get("name") == "sessionid" and c.get("value")
                and any(domain == d or domain.endswith("." + d) for d in DOMAINS[:2])):
            expires = c.get("expires", -1)
            if expires in (-1, None) or expires > now:
                return True
    return False


def check_url(url: str) -> None:
    """Кидає виняток, якщо нас викинуло на логін або перевірку."""
    low = url.lower()
    if "/challenge" in low or "/checkpoint" in low:
        raise ChallengeRequired(f"Потрібна ручна перевірка акаунта: {url}")
    if "/login" in low or "/accounts/login" in low:
        raise SessionExpired("Threads перенаправив на сторінку логіну")


class SessionManager:
    def __init__(self, settings: Settings):
        self.s = settings

    @property
    def path(self) -> Path:
        return self.s.session_file

    def load(self) -> dict:
        if not self.path.exists():
            raise SessionExpired(f"Немає сесії {self.path}. Запустіть: "
                                 f"python -m threads_parser --account {self.s.account} login")
        state = json.loads(self.path.read_text(encoding="utf-8"))
        if not has_auth_cookie(state.get("cookies", [])):
            raise SessionExpired("У збереженій сесії немає чинного sessionid")
        return state

    def save(self, state: dict) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, self.path)
        return self.path

    def import_cookies(self, cookies_file: str | Path) -> Path:
        """Імпорт cookies, експортованих з браузера розширенням (JSON-список)."""
        raw = json.loads(Path(cookies_file).read_text(encoding="utf-8"))
        same_site = {"strict": "Strict", "lax": "Lax", "no_restriction": "None", "none": "None"}
        cookies = []
        for c in raw:
            if not any(d in c.get("domain", "") for d in DOMAINS):
                continue
            cookies.append({
                "name": c["name"], "value": c["value"], "domain": c["domain"],
                "path": c.get("path", "/"),
                "expires": c.get("expirationDate", c.get("expires", -1)),
                "httpOnly": bool(c.get("httpOnly")), "secure": bool(c.get("secure")),
                "sameSite": same_site.get(str(c.get("sameSite", "")).lower(), "Lax"),
            })
        if not has_auth_cookie(cookies):
            raise SessionExpired("У файлі немає cookie sessionid для threads.com")
        return self.save({"cookies": cookies, "origins": []})

    async def login_interactive(self, timeout: int = 300) -> Path:
        """Відкриває видимий браузер і чекає, поки ви залогінитесь."""
        import asyncio

        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=False, **proxy_args(self.s))
            context = await browser.new_context(locale=self.s.locale,
                                                timezone_id=self.s.timezone)
            page = await context.new_page()
            await page.goto(f"{BASE_URL}/login")
            print(f"Увійдіть в акаунт у вікні браузера (є {timeout} сек)...")
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if has_auth_cookie(await context.cookies()):
                    await asyncio.sleep(5)     # даємо дописатися решті cookies
                    path = self.save(await context.storage_state())
                    await browser.close()
                    return path
                await asyncio.sleep(2)
            await browser.close()
        raise SessionExpired("Логін не завершено вчасно")


def proxy_args(settings: Settings) -> dict:
    if not settings.proxy:
        return {}
    from urllib.parse import unquote, urlparse
    u = urlparse(settings.proxy)
    proxy = {"server": f"{u.scheme}://{u.hostname}:{u.port}"}
    if u.username:
        proxy |= {"username": unquote(u.username), "password": unquote(u.password or "")}
    return {"proxy": proxy}
