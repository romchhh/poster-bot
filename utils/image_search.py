"""Image search for approve / create-post (§6.1). Prefer Serper; DuckDuckGo fallback."""

from __future__ import annotations

import logging
import os
import re
from typing import Any

import httpx

logger = logging.getLogger(__name__)

SERPER_API_KEY = (os.getenv("SERPER_API_KEY") or "").strip()
IMAGE_SEARCH_COUNT = int(os.getenv("IMAGE_SEARCH_COUNT", "5") or "5")


async def search_images(query: str, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Return list of {url, title, source} (max limit, default 5)."""
    q = (query or "").strip()
    if not q:
        return []
    n = max(3, min(int(limit or IMAGE_SEARCH_COUNT), 5))
    if SERPER_API_KEY:
        try:
            return await _serper_images(q, n)
        except Exception:
            logger.exception("serper image search failed")
    try:
        return await _duckduckgo_images(q, n)
    except Exception:
        logger.exception("ddg image search failed")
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


async def _duckduckgo_images(query: str, limit: int) -> list[dict[str, Any]]:
    """Unofficial DDG image endpoint (best-effort, no key)."""
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        # token
        r = await client.get(
            "https://duckduckgo.com/",
            params={"q": query},
            headers={"User-Agent": "Mozilla/5.0"},
        )
        m = re.search(r"vqd=([\d-]+)&", r.text)
        vqd = m.group(1) if m else None
        if not vqd:
            # alternate token scrape
            m2 = re.search(r'vqd="([\d-]+)"', r.text)
            vqd = m2.group(1) if m2 else None
        params = {
            "l": "us-en",
            "o": "json",
            "q": query,
            "vqd": vqd or "1",
            "f": ",,,",
            "p": "1",
        }
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://duckduckgo.com/",
        }
        resp = await client.get(
            "https://duckduckgo.com/i.js", params=params, headers=headers
        )
        if resp.status_code != 200:
            return []
        try:
            data = resp.json()
        except Exception:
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


async def download_image_bytes(url: str) -> bytes | None:
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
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
