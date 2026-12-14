"""Моделі даних модуля news_pool."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def dt_to_str(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(timezone.utc).isoformat() if dt else None


def str_to_dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def make_article_id(canonical_url: str) -> str:
    return hashlib.sha1(canonical_url.encode("utf-8")).hexdigest()[:20]


@dataclass
class MediaItem:
    kind: str                     # "image" | "video"
    url: str
    caption: Optional[str] = None
    origin: str = ""              # og | feed | body | jsonld | embed

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "url": self.url, "caption": self.caption, "origin": self.origin}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "MediaItem":
        return cls(d["kind"], d["url"], d.get("caption"), d.get("origin", ""))


@dataclass
class FeedEntry:
    """Сирий запис з RSS/Atom до завантаження сторінки."""
    source_id: str
    feed_url: str
    url: str
    canonical_url: str
    title: str
    summary: str = ""
    text: str = ""                           # повний текст з content:encoded (якщо є)
    published_at: Optional[datetime] = None
    authors: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    media: list[MediaItem] = field(default_factory=list)
    google_news: bool = False                # url — редірект Google News


@dataclass
class Article:
    id: str
    source_id: str
    source_name: str
    url: str
    canonical_url: str
    title: str
    summary: str = ""
    text: str = ""
    language: Optional[str] = None
    published_at: Optional[datetime] = None
    discovered_at: datetime = field(default_factory=utcnow)
    authors: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    section: Optional[str] = None
    media: list[MediaItem] = field(default_factory=list)
    is_partial: bool = False                 # повний текст отримати не вдалося (paywall / блокування)
    hydrated: bool = True                    # False — є лише дані з фіду, сторінку ще не завантажували
    status: str = "emitted"                  # emitted | duplicate
    story_id: Optional[str] = None
    parent_story_id: Optional[str] = None    # якщо це «оновлення» вже відомої події
    is_update: bool = False
    paywalled: bool = False

    # ---- зручні властивості для бота ----
    @property
    def images(self) -> list[MediaItem]:
        return [m for m in self.media if m.kind == "image"]

    @property
    def videos(self) -> list[MediaItem]:
        return [m for m in self.media if m.kind == "video"]

    @property
    def main_image(self) -> Optional[str]:
        imgs = self.images
        return imgs[0].url if imgs else None

    @property
    def body(self) -> str:
        """Найкращий доступний текст: повний, інакше анонс."""
        return self.text or self.summary

    def to_ai_payload(self) -> dict[str, Any]:
        """Чистий словник, який зручно передати в AI-модуль SkyPost."""
        return {
            "source": self.source_name,
            "source_id": self.source_id,
            "url": self.url,
            "language": self.language,
            "title": self.title,
            "text": self.body,
            "published_at": dt_to_str(self.published_at),
            "authors": self.authors,
            "tags": self.tags,
            "section": self.section,
            "images": [m.url for m in self.images],
            "videos": [m.url for m in self.videos],
            "is_partial": self.is_partial,
            "is_update": self.is_update,
        }

    # ---- серіалізація ----
    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "source_id": self.source_id, "source_name": self.source_name,
            "url": self.url, "canonical_url": self.canonical_url, "title": self.title,
            "summary": self.summary, "text": self.text, "language": self.language,
            "published_at": dt_to_str(self.published_at),
            "discovered_at": dt_to_str(self.discovered_at),
            "authors": self.authors, "tags": self.tags, "section": self.section,
            "media": [m.to_dict() for m in self.media],
            "is_partial": self.is_partial, "hydrated": self.hydrated, "status": self.status,
            "story_id": self.story_id, "parent_story_id": self.parent_story_id,
            "is_update": self.is_update, "paywalled": self.paywalled,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Article":
        return cls(
            id=d["id"], source_id=d["source_id"], source_name=d["source_name"], url=d["url"],
            canonical_url=d["canonical_url"], title=d["title"], summary=d.get("summary", ""),
            text=d.get("text", ""), language=d.get("language"),
            published_at=str_to_dt(d.get("published_at")),
            discovered_at=str_to_dt(d.get("discovered_at")) or utcnow(),
            authors=d.get("authors", []), tags=d.get("tags", []), section=d.get("section"),
            media=[MediaItem.from_dict(m) for m in d.get("media", [])],
            is_partial=d.get("is_partial", False), hydrated=d.get("hydrated", True),
            status=d.get("status", "emitted"), story_id=d.get("story_id"),
            parent_story_id=d.get("parent_story_id"), is_update=d.get("is_update", False),
            paywalled=d.get("paywalled", False),
        )
