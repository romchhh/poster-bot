"""Витягування тексту та типу медіа з повідомлень у каналі."""

from __future__ import annotations

from typing import Any

from aiogram import types

from utils.album import media_item_from_message
from utils.message_html import message_to_html


def channel_post_text(message: types.Message) -> str:
    return message_to_html(message)


def channel_post_media_type(message: types.Message) -> str | None:
    if message.photo:
        return "photo"
    if message.video:
        return "video"
    if message.document:
        return "document"
    if message.animation:
        return "animation"
    if message.audio:
        return "audio"
    if message.voice:
        return "voice"
    if message.video_note:
        return "video_note"
    return None


def channel_post_media_files(message: types.Message) -> list[dict[str, Any]]:
    """Список медіа для збереження в posts (file_id для превʼю/редагування)."""
    item = media_item_from_message(message)
    if not item:
        return []
    html = message_to_html(message)
    if html:
        item = {**item, "caption": html}
    return [item]