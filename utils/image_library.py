"""Helpers to save / search the shared Telegram photo library."""

from __future__ import annotations

import logging
import re
from typing import Any

from aiogram import types

from database_functions.image_library_db import (
    build_search_blob,
    save_image,
    search_images as search_library,
)

logger = logging.getLogger(__name__)


def _plain(text: str, *, limit: int = 800) -> str:
    import html as html_lib

    t = re.sub(r"<[^>]+>", " ", text or "")
    t = html_lib.unescape(t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit]


def photo_ids_from_message(message: types.Message) -> tuple[str | None, str | None]:
    photos = getattr(message, "photo", None) or []
    if not photos:
        return None, None
    best = photos[-1]
    return getattr(best, "file_id", None), getattr(best, "file_unique_id", None)


def save_photo_message(
    message: types.Message,
    *,
    description: str = "",
    user_id: int | None = None,
    source: str = "unknown",
    source_url: str | None = None,
    query_text: str | None = None,
) -> int | None:
    file_id, unique = photo_ids_from_message(message)
    if not file_id:
        return None
    return save_image(
        file_id=file_id,
        file_unique_id=unique,
        description=_plain(description),
        user_id=user_id
        if user_id is not None
        else (message.from_user.id if message.from_user else None),
        source=source,
        source_url=source_url,
        query_text=_plain(query_text or "", limit=400) or None,
    )


def save_photo_file(
    *,
    file_id: str,
    file_unique_id: str | None = None,
    description: str = "",
    user_id: int | None = None,
    source: str = "unknown",
    source_url: str | None = None,
    query_text: str | None = None,
) -> int | None:
    try:
        return save_image(
            file_id=file_id,
            file_unique_id=file_unique_id,
            description=_plain(description),
            user_id=user_id,
            source=source,
            source_url=source_url,
            query_text=_plain(query_text or "", limit=400) or None,
        )
    except Exception:
        logger.exception("save_photo_file")
        return None


async def search_images_smart(
    query: str,
    *,
    limit: int | None = None,
    user_id: int | None = None,
    include_external: bool = True,
) -> list[dict[str, Any]]:
    """Local library first (file_id), then external URL providers."""
    from utils.image_search import IMAGE_SEARCH_COUNT, search_images as search_external

    n = max(3, min(int(limit or IMAGE_SEARCH_COUNT), 5))
    q = (query or "").strip()
    if not q:
        return []

    local = search_library(q, limit=n, user_id=user_id)
    out: list[dict[str, Any]] = []
    for item in local:
        out.append(
            {
                "file_id": item["file_id"],
                "title": item.get("title") or item.get("description") or "З бібліотеки",
                "source": "library",
                "description": item.get("description") or "",
                "from_library": True,
                "library_id": item.get("id"),
                "url": None,
            }
        )
        if len(out) >= n:
            return out

    if not include_external:
        return out

    need = n - len(out)
    try:
        external = await search_external(q, limit=max(need, 3))
    except Exception:
        logger.exception("external image search")
        external = []

    for item in external:
        out.append(
            {
                "url": item.get("url"),
                "title": item.get("title") or "З інтернету",
                "source": item.get("source") or "web",
                "description": item.get("title") or "",
                "from_library": False,
                "file_id": None,
            }
        )
        if len(out) >= n:
            break
    return out


# re-export for convenience
__all__ = [
    "build_search_blob",
    "photo_ids_from_message",
    "save_photo_file",
    "save_photo_message",
    "search_images_smart",
]
