"""Точка розширення: ваша обробка новин (фільтр, LLM, переклад, публікація)."""
from datetime import datetime, timedelta, timezone
from typing import Protocol

from .models import Post


class Processor(Protocol):
    async def __call__(self, post: Post) -> Post | None:
        """Повернути пост (можна змінений) або None, щоб відкинути."""


class NewsFilter:
    def __init__(self, *, max_age_hours: float | None = 48, min_length: int = 40,
                 allowed_authors: set[str] | None = None, verified_only: bool = False,
                 require_media_or_link: bool = False, stop_words: tuple[str, ...] = ()):
        self.max_age = timedelta(hours=max_age_hours) if max_age_hours else None
        self.min_length = min_length
        self.allowed = {a.lower() for a in allowed_authors} if allowed_authors else None
        self.verified_only = verified_only
        self.require_media_or_link = require_media_or_link
        self.stop_words = tuple(w.lower() for w in stop_words)

    async def __call__(self, post: Post) -> Post | None:
        text = post.text.lower()
        if post.is_reply or len(post.text) < self.min_length:
            return None
        if (self.max_age and post.published_at
                and datetime.now(timezone.utc) - post.published_at > self.max_age):
            return None
        if self.allowed and post.author.username.lower() not in self.allowed:
            return None
        if self.verified_only and not post.author.is_verified:
            return None
        if self.require_media_or_link and not (post.media or post.link_url):
            return None
        if any(w in text for w in self.stop_words):
            return None
        return post
