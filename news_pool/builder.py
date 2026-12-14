"""Збирає Article з FeedEntry: завантажує сторінку, витягує текст/фото/відео, зливає з даними фіду."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from .extract import PageData, extract_page
from .feeds import resolve_google_news_url
from .http import Fetcher
from .models import Article, FeedEntry, MediaItem, make_article_id, utcnow
from .settings import PoolSettings
from .sources import Source
from .text import clean_article_text, detect_language
from .urls import canonical_url, media_key

log = logging.getLogger("news_pool.builder")

_HTML = "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"


@dataclass
class BuildResult:
    article: Article
    page_fetched: bool = False
    transient_failure: bool = False     # сторінка тимчасово недоступна — є сенс повторити


def _merge_media(primary: list[MediaItem], secondary: list[MediaItem], s: PoolSettings) -> list[MediaItem]:
    out: list[MediaItem] = []
    seen: set[str] = set()
    n_img = n_vid = 0
    for m in [*primary, *secondary]:
        k = (m.kind, media_key(m.url) if m.kind == "image" else m.url)
        if k in seen:
            continue
        if m.kind == "image":
            if n_img >= s.max_images:
                continue
            n_img += 1
        else:
            if n_vid >= s.max_videos:
                continue
            n_vid += 1
        seen.add(k)
        out.append(m)
    return out


class ArticleBuilder:
    def __init__(self, fetcher: Fetcher, settings: PoolSettings):
        self.f = fetcher
        self.s = settings

    # ---- без мережі: те, що дав фід ----
    def from_feed(self, e: FeedEntry, source: Source) -> Article:
        text = clean_article_text(e.text, e.title)
        return Article(
            id=make_article_id(e.canonical_url), source_id=source.id, source_name=source.name,
            url=e.url, canonical_url=e.canonical_url, title=e.title, summary=e.summary, text=text,
            language=detect_language(text or e.summary or e.title, source.language),
            published_at=e.published_at, discovered_at=utcnow(), authors=list(e.authors),
            tags=list(e.tags), media=_merge_media(e.media, [], self.s), hydrated=False,
            paywalled=source.paywalled,
        )

    def _wants_page(self, a: Article, source: Source) -> bool:
        if source.page_fetch == "never":
            return False
        if source.page_fetch == "always":
            return True
        return len(a.text) < self.s.min_text_chars or not a.images

    # ---- повна збірка ----
    async def build(self, e: FeedEntry, source: Source) -> BuildResult:
        a = self.from_feed(e, source)
        res = BuildResult(a)
        if e.google_news:
            real = await resolve_google_news_url(e.url)
            if real:
                a.url = real
                a.canonical_url = canonical_url(real)
                a.id = make_article_id(a.canonical_url)
            else:
                # без розкодування Google-редіректу сторінки не дістати → лише заголовок
                self._finalize(a, source)
                a.hydrated = True
                return res
        if self._wants_page(a, source):
            await self._enrich(a, source, res)
        else:
            a.hydrated = True
        self._finalize(a, source)
        return res

    async def hydrate(self, a: Article, source: Source) -> Article:
        """Догрузити сторінку для статті, збереженої лише з даними фіду."""
        if a.hydrated:
            return a
        res = BuildResult(a)
        if source.page_fetch != "never" and "news.google.com" not in a.url:
            await self._enrich(a, source, res)
        a.hydrated = True
        self._finalize(a, source)
        return a

    async def _enrich(self, a: Article, source: Source, res: BuildResult) -> None:
        fr = await self.f.get(a.url, headers=source.headers, accept=_HTML)
        if not fr.ok:
            log.info("page fetch failed %s: %s", a.url, fr.error)
            res.transient_failure = fr.transient
            a.hydrated = not fr.transient
            return
        try:
            pd: PageData = extract_page(
                fr.content, fr.final_url, default_lang=source.language,
                min_image_side=self.s.min_image_side, max_images=self.s.max_images,
                max_videos=self.s.max_videos)
        except Exception:  # noqa: BLE001 — зламана верстка не повинна валити цикл
            log.exception("extract failed %s", a.url)
            a.hydrated = True
            return
        res.page_fetched = True
        a.hydrated = True
        if len(pd.text) > len(a.text):
            a.text = pd.text
        a.summary = a.summary or pd.description
        a.published_at = a.published_at or pd.published_at
        a.authors = a.authors or pd.authors
        a.tags = list(dict.fromkeys([*a.tags, *pd.tags]))[:12]
        a.section = a.section or pd.section
        a.language = pd.language or a.language
        a.paywalled = a.paywalled or pd.paywalled
        # сторінкові (якісніші) фото першими, потім з фіду; відео зі сторінки
        a.media = _merge_media([*pd.images, *pd.videos], a.media, self.s)

    def _finalize(self, a: Article, source: Source) -> None:
        a.summary = a.summary.strip()
        a.is_partial = len(a.text) < self.s.min_text_chars
        a.language = a.language or detect_language(a.body or a.title, source.language)
