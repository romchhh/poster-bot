"""Image search for approve / create-post (§6.1). Prefer Serper; DDG + Wikimedia fallbacks."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from typing import Any
from urllib.parse import unquote

import httpx

logger = logging.getLogger(__name__)

SERPER_API_KEY = (os.getenv("SERPER_API_KEY") or "").strip()
IMAGE_SEARCH_COUNT = int(os.getenv("IMAGE_SEARCH_COUNT", "5") or "5")

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


async def search_images(query: str, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Return list of {url, title, source} (max limit, default 5)."""
    q = (query or "").strip()
    if not q:
        return []
    n = max(3, min(int(limit or IMAGE_SEARCH_COUNT), 5))

    providers = []
    if SERPER_API_KEY:
        providers.append(("serper", _serper_images))
    providers.append(("ddg", _duckduckgo_images))
    providers.append(("wikimedia", _wikimedia_images))

    last_err: Exception | None = None
    for name, fn in providers:
        try:
            out = await fn(q, n)
            if out:
                return out
            logger.info("image search %s returned 0 for %r", name, q[:80])
        except Exception as e:
            last_err = e
            logger.exception("image search %s failed", name)
    if last_err:
        logger.warning("all image search providers failed; last=%s", last_err)
    return []


async def _serper_images(query: str, limit: int) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            "https://google.serper.dev/images",
            headers={
                "X-API-KEY": SERPER_API_KEY,
                "Content-Type": "application/json",
            },
            json={"q": query, "num": limit},
        )
        resp.raise_for_status()
        data = resp.json()
    out = []
    for item in data.get("images") or []:
        url = item.get("imageUrl") or item.get("link")
        if not url:
            continue
        out.append(
            {
                "url": url,
                "title": (item.get("title") or "")[:120],
                "source": item.get("source") or item.get("link") or "",
            }
        )
        if len(out) >= limit:
            break
    return out


def _extract_vqd(html: str) -> str | None:
    """DDG vqd tokens vary: digits/dashes, or longer base64-ish forms."""
    for pattern in (
        r"vqd=([^\s&\"']+)",
        r'vqd"?:\s*"([^"]+)"',
        r"vqd'?:\s*'([^']+)'",
        r"vqd=([\w\-.\/=+]+)",
    ):
        m = re.search(pattern, html)
        if m:
            token = unquote(m.group(1)).strip().rstrip("\"',;")
            if token and token not in {"1", "null", "undefined"}:
                return token
    return None


async def _duckduckgo_images(query: str, limit: int) -> list[dict[str, Any]]:
    """Unofficial DDG image endpoint (best-effort, no key)."""
    headers = {"User-Agent": _UA, "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"}
    async with httpx.AsyncClient(timeout=25, follow_redirects=True, headers=headers) as client:
        r = await client.get("https://duckduckgo.com/", params={"q": query})
        vqd = _extract_vqd(r.text)
        if not vqd:
            # Sometimes token is only on the HTML lite / search page
            r2 = await client.get(
                "https://duckduckgo.com/",
                params={"q": query, "iax": "images", "ia": "images"},
            )
            vqd = _extract_vqd(r2.text)
        if not vqd:
            logger.warning("ddg: no vqd for query=%r", query[:80])
            return []

        params = {
            "l": "us-en",
            "o": "json",
            "q": query,
            "vqd": vqd,
            "f": ",,,",
            "p": "1",
        }
        img_headers = {
            **headers,
            "Referer": "https://duckduckgo.com/",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }
        data = None
        for attempt in range(3):
            resp = await client.get(
                "https://duckduckgo.com/i.js", params=params, headers=img_headers
            )
            # DDG інколи відповідає 202 поки індекс «прогрівається»
            if resp.status_code in (200, 202):
                try:
                    data = resp.json()
                except Exception:
                    data = None
                if data and (data.get("results") or []):
                    break
            else:
                logger.warning("ddg i.js status=%s", resp.status_code)
                return []
            await asyncio.sleep(0.35 * (attempt + 1))
        if not data:
            return []
    out = []
    for item in data.get("results") or []:
        url = item.get("image")
        if not url:
            continue
        out.append(
            {
                "url": url,
                "title": (item.get("title") or "")[:120],
                "source": item.get("url") or "",
            }
        )
        if len(out) >= limit:
            break
    return out


async def _wikimedia_images(query: str, limit: int) -> list[dict[str, Any]]:
    """Stable free fallback via Wikimedia Commons API."""
    headers = {
        "User-Agent": "SkyPostBot/1.0 (Telegram bot image search; +https://t.me)",
    }
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers=headers) as client:
        resp = await client.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrsearch": query,
                "gsrlimit": max(limit, 5),
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
                "iiurlwidth": 1280,
            },
        )
        resp.raise_for_status()
        data = resp.json()
    pages = (data.get("query") or {}).get("pages") or {}
    out: list[dict[str, Any]] = []
    for page in pages.values():
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = (info.get("mime") or "").lower()
        if mime and not mime.startswith("image/"):
            continue
        url = info.get("thumburl") or info.get("url")
        if not url:
            continue
        title = (page.get("title") or "").removeprefix("File:").replace("_", " ")
        out.append(
            {
                "url": url,
                "title": title[:120],
                "source": info.get("descriptionurl") or "https://commons.wikimedia.org/",
            }
        )
        if len(out) >= limit:
            break
    return out


async def download_image_bytes(url: str) -> bytes | None:
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": _UA})
            if resp.status_code == 200 and resp.content:
                ctype = (resp.headers.get("content-type") or "").lower()
                if "image" in ctype or url.lower().endswith(
                    (".jpg", ".jpeg", ".png", ".webp", ".gif")
                ):
                    return resp.content
                if len(resp.content) > 8_000:
                    return resp.content
    except Exception:
        logger.exception("download_image_bytes")
    return None
