"""Метадані медіа + spoiler helpers (як у ReposterBot)."""

from __future__ import annotations

from typing import Any, Dict, Optional

# Telegram підтримує spoiler для photo / video / animation
SPOILER_MEDIA_TYPES = frozenset({"photo", "video", "animation"})


def coerce_has_spoiler(value: Any) -> bool:
    if value is True or value == 1:
        return True
    if isinstance(value, str) and value.strip().lower() in ("1", "true", "yes"):
        return True
    return False


def spoiler_send_kwargs(
    media_type: Optional[str], has_spoiler: Any = False
) -> Dict[str, bool]:
    """kwargs has_spoiler=True для Bot API send_* / InputMedia*, якщо тип підтримує."""
    if coerce_has_spoiler(has_spoiler) and (media_type or "") in SPOILER_MEDIA_TYPES:
        return {"has_spoiler": True}
    return {}


def message_has_media_spoiler(message: Any) -> bool:
    """
    Чи медіа приховане спойлером.
    aiogram: has_media_spoiler; Telethon Media иногда через spoiler flag.
    """
    if message is None:
        return False
    if bool(getattr(message, "has_media_spoiler", False)):
        return True
    if bool(getattr(message, "has_spoiler", False)):
        return True
    # Telethon: MessageMediaPhoto/Document.spoiler
    media = getattr(message, "media", None)
    if media is not None and bool(getattr(media, "spoiler", False)):
        return True
    return False
