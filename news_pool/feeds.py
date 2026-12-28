"""Парсинг RSS/Atom (feedparser) у FeedEntry + автовиявлення стрічок + Google News."""
from __future__ import annotations

import asyncio
import calendar
import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlsplit

import feedparser
from bs4 import BeautifulSoup

from .models import FeedEntry, MediaItem, utcnow
from .sources import FeedSpec, Source
from .text import html_to_text, normalize_ws
from .urls import absolutize, canonical_url, is_http_url, sanitize_url

log = logging.getLogger("news_pool.feeds")

_IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")
_VID_EXT = (".mp4", ".webm", ".m3u8", ".mov")


def _struct_to_dt(t: Any) -> Optional[datetime]:
    if not t:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)
    except (OverflowError, ValueError, TypeError):
        return None


def _upgrade_image(url: str) -> str:
    """BBC віддає мініатюри 240px; такий самий шлях існує в 976px."""
    if "ichef.bbci.co.uk" in url:
        return re.sub(r"/(?:ace/standard|news)/(?:\d{2,3})/", lambda m: m.group(0).replace(
            m.group(0).split("/")[-2], "976"), url, count=1)
    return url


def _classify_media(url: str, mtype: str = "", medium: str = "") -> Optional[str]:
    mtype = (mtype or "").lower()
    medium = (medium or "").lower()
    low = url.lower().split("?")[0]
    if medium == "video" or mtype.startswith("video") or low.endswith(_VID_EXT):
        return "video"
    if medium == "image" or mtype.startswith("image") or low.endswith(_IMG_EXT):
        return "image"
    if mtype.startswith(("audio", "application")):
        return None
    return "image" if medium == "" and mtype == "" and not low.endswith((".mp3", ".pdf")) else None


def _entry_media(entry: Any, base: str) -> list[MediaItem]:
    out: list[MediaItem] = []

    def add(url: Optional[str], mtype: str = "", medium: str = "", caption: str | None = None) -> None:
        u = absolutize(base, url)
        if not u:
            return
        kind = _classify_media(u, mtype, medium)
        if kind:
            out.append(MediaItem(kind, _upgrade_image(u) if kind == "image" else u, caption, "feed"))

    for m in entry.get("media_content", []) or []:
        add(m.get("url"), m.get("type", ""), m.get("medium", ""), m.get("title"))
    for m in entry.get("media_thumbnail", []) or []:
        add(m.get("url"), "image/jpeg", "image")
    for enc in entry.get("enclosures", []) or []:
        add(enc.get("href") or enc.get("url"), enc.get("type", ""))
    for lk in entry.get("links", []) or []:
        if lk.get("rel") == "enclosure":
            add(lk.get("href"), lk.get("type", ""))

    # картинки всередині опису / content:encoded
    html_parts = [entry.get("summary", "")]
    html_parts += [c.get("value", "") for c in entry.get("content", []) or []]
    for part in html_parts:
        if part and "<img" in part:
            for img in BeautifulSoup(part, "lxml").find_all("img"):
                add(img.get("src") or img.get("data-src"), "image/jpeg", "image", img.get("alt"))

    uniq: dict[str, MediaItem] = {}
    for m in out:
        uniq.setdefault(m.url, m)
    return list(uniq.values())


def parse_feed(content: bytes, source: Source, spec: FeedSpec, feed_url: str,
               max_entries: int = 60) -> list[FeedEntry]:
    parsed = feedparser.parse(content)
    if parsed.bozo and not parsed.entries:
        raise ValueError(f"невалідний фід: {getattr(parsed, 'bozo_exception', 'unknown')}")
    now = utcnow()
    entries: list[FeedEntry] = []
    prefer_host = urlsplit(source.home or feed_url).netloc
    for e in parsed.entries[:max_entries]:
        link = sanitize_url(e.get("link") or "", prefer_host=prefer_host)
        title = normalize_ws(html_to_text(e.get("title", "")))
        if not link or not title or not is_http_url(link):
            continue
        is_gn = spec.kind == "google_news" or "news.google.com" in link
        if is_gn:
            src_title = (e.get("source") or {}).get("title") if isinstance(e.get("source"), dict) else None
            for suffix in filter(None, [src_title, source.name]):
                if title.endswith(f" - {suffix}"):
                    title = title[: -len(f" - {suffix}")].strip()
                    break

        summary_html = e.get("summary", "") or e.get("description", "")
        summary = html_to_text(summary_html)
        if is_gn:  # опис Google News = заголовок із посиланням, корисного нічого немає
            summary = ""
        text = ""
        contents = e.get("content") or []
        if contents:
            text = html_to_text(max((c.get("value", "") for c in contents), key=len, default=""))
        published = _struct_to_dt(e.get("published_parsed") or e.get("updated_parsed"))
        if published and published > now:     # дата «з майбутнього» = помилковий часовий пояс
            published = now

        authors = [a.get("name") for a in e.get("authors", []) if a.get("name")]
        if not authors and e.get("author"):
            authors = [e["author"]]
        tags = [t.get("term") for t in e.get("tags", []) if t.get("term")]

        entries.append(FeedEntry(
            source_id=source.id, feed_url=feed_url, url=link, canonical_url=canonical_url(link),
            title=title, summary=summary, text=text, published_at=published,
            authors=authors, tags=tags, media=_entry_media(e, link), google_news=is_gn,
        ))
    return entries


def discover_feed_urls(html_bytes: bytes, base_url: str) -> list[str]:
    """Автовиявлення: <link rel="alternate" type="application/rss+xml">."""
    soup = BeautifulSoup(html_bytes, "lxml")
    urls: list[str] = []
    for ln in soup.find_all("link", attrs={"rel": re.compile("alternate", re.I)}):
        t = (ln.get("type") or "").lower()
        if "rss" in t or "atom" in t:
            u = absolutize(base_url, ln.get("href"))
            if u and u not in urls:
                urls.append(u)
    return urls


_GN_DECODER_WARNED = False


async def resolve_google_news_url(url: str) -> Optional[str]:
    """Google News дає redirect-посилання. Розкодовуємо через опційний `googlenewsdecoder`."""
    global _GN_DECODER_WARNED
    try:
        from googlenewsdecoder import gnewsdecoder  # type: ignore
    except ImportError:
        if not _GN_DECODER_WARNED:
            log.warning("googlenewsdecoder не встановлено: pip install googlenewsdecoder "
                        "(потрібен для Reuters/The Times/інших джерел через Google News)")
            _GN_DECODER_WARNED = True
        return None
    try:
        res = await asyncio.to_thread(gnewsdecoder, url, 1)
        if res and res.get("status"):
            return res.get("decoded_url")
    except Exception as e:  # noqa: BLE001 — зовнішня бібліотека, будь-яка помилка не критична
        log.debug("gnewsdecoder failed for %s: %s", url, e)
    return None
