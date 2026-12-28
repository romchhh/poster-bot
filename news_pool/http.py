"""Асинхронний HTTP-клієнт: повтори, backoff, умовні запити (ETag), ліміти по хостах."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Mapping, Optional

import httpx

from .settings import PoolSettings
from .urls import host_of, is_http_url, sanitize_url

log = logging.getLogger("news_pool.http")

_RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524}


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int = 0
    content: bytes = b""
    headers: Mapping[str, str] = field(default_factory=dict)
    not_modified: bool = False
    error: Optional[str] = None
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.error is None and (self.not_modified or 200 <= self.status < 300)

    @property
    def transient(self) -> bool:
        """Помилка, яку має сенс повторити пізніше."""
        err = (self.error or "").lower()
        if err.startswith(("invalidurl", "invalid_url", "unsupportedprotocol")):
            return False
        return self.status == 0 or self.status in _RETRY_STATUS


class Fetcher:
    def __init__(self, settings: PoolSettings, transport: httpx.AsyncBaseTransport | None = None):
        self.s = settings
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.request_timeout, connect=10.0),
            follow_redirects=True,
            headers={
                "User-Agent": settings.user_agent,
                "Accept-Language": "uk,en;q=0.8,de;q=0.5",
            },
            transport=transport,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20),
        )
        self._global = asyncio.Semaphore(settings.concurrency)
        self._host_sems: dict[str, asyncio.Semaphore] = defaultdict(
            lambda: asyncio.Semaphore(settings.per_host_concurrency)
        )
        self._host_last: dict[str, float] = {}
        self._host_lock: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _pace(self, host: str) -> None:
        async with self._host_lock[host]:
            wait = self._host_last.get(host, 0.0) + self.s.per_host_delay - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._host_last[host] = time.monotonic()

    async def get(
        self, url: str, *, headers: Mapping[str, str] | None = None,
        etag: str | None = None, last_modified: str | None = None,
        accept: str | None = None, retries: int | None = None,
    ) -> FetchResult:
        url = sanitize_url(url)
        if not is_http_url(url):
            return FetchResult(url=url, final_url=url, error="invalid_url")
        h: dict[str, str] = dict(headers or {})
        if accept:
            h["Accept"] = accept
        if etag:
            h["If-None-Match"] = etag
        if last_modified:
            h["If-Modified-Since"] = last_modified
        host = host_of(url)
        attempts = (self.s.max_retries if retries is None else retries) + 1
        last = FetchResult(url=url, final_url=url, error="not started")

        for attempt in range(attempts):
            async with self._global, self._host_sems[host]:
                await self._pace(host)
                last = await self._once(url, h)
            if last.ok or not last.transient or attempt == attempts - 1:
                return last
            delay = self._retry_delay(last, attempt)
            log.debug("retry %s in %.1fs (status=%s err=%s)", url, delay, last.status, last.error)
            await asyncio.sleep(delay)
        return last

    def _retry_delay(self, res: FetchResult, attempt: int) -> float:
        ra = res.headers.get("retry-after") if res.headers else None
        if ra and ra.isdigit():
            return min(float(ra), 60.0)
        return self.s.backoff_base ** (attempt + 1) + random.uniform(0, 0.5)

    async def _once(self, url: str, headers: Mapping[str, str]) -> FetchResult:
        try:
            async with self._client.stream("GET", url, headers=headers) as resp:
                chunks: list[bytes] = []
                size = 0
                truncated = False
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > self.s.max_download_bytes:
                        truncated = True
                        break
                    chunks.append(chunk)
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                if resp.status_code == 304:
                    return FetchResult(url, str(resp.url), 304, b"", hdrs, not_modified=True)
                err = None if 200 <= resp.status_code < 300 else f"HTTP {resp.status_code}"
                return FetchResult(url, str(resp.url), resp.status_code, b"".join(chunks), hdrs,
                                   error=err, truncated=truncated)
        except httpx.TimeoutException:
            return FetchResult(url, url, 0, error="timeout")
        except (httpx.InvalidURL, httpx.UnsupportedProtocol) as e:
            return FetchResult(url, url, 0, error=f"{type(e).__name__}: {e}")
        except httpx.HTTPError as e:
            return FetchResult(url, url, 0, error=f"{type(e).__name__}: {e}")
