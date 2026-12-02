"""Resolve reply_to settings / t.me links → message_id for Bot API."""

from __future__ import annotations

import re
from typing import Any


_TME_MSG = re.compile(
    r"(?:https?://)?t\.me/(?:c/(\d+)|([A-Za-z0-9_]+))/(\d+)",
    re.IGNORECASE,
)


def parse_tme_message_link(link: str) -> tuple[int | None, int | None]:
    """Return (chat_id_hint_or_None, message_id). chat_id for /c/ links is -100{id}."""
    if not link:
        return None, None
    m = _TME_MSG.search(link.strip())
    if not m:
        return None, None
    mid = int(m.group(3))
    if m.group(1):
        return int(f"-100{m.group(1)}"), mid
    return None, mid


def reply_settings_from_extras(extras: dict[str, Any] | None) -> dict | None:
    """Persistable reply_to blob for scheduled post settings."""
    extras = extras or {}
    out: dict[str, Any] = {}
    mid = extras.get("reply_to_message_id")
    chat = extras.get("reply_to_chat_id")
    link = extras.get("reply_to_link")
    if mid is not None:
        try:
            out["message_id"] = int(mid)
        except (TypeError, ValueError):
            pass
    if chat is not None:
        try:
            out["chat_id"] = int(chat)
        except (TypeError, ValueError):
            pass
    if link:
        out["link"] = str(link)
    return out or None


def resolve_reply_to_message_id(
    settings: dict[str, Any] | None,
    *,
    target_chat_id: int | None = None,
    extras: dict[str, Any] | None = None,
) -> int | None:
    """From post settings.reply_to or mirror extras.reply_to_link."""
    settings = settings or {}
    extras = extras or {}

    rt = settings.get("reply_to")
    if isinstance(rt, dict):
        mid = rt.get("message_id")
        chat = rt.get("chat_id")
        if mid is not None:
            try:
                mid_i = int(mid)
            except (TypeError, ValueError):
                mid_i = None
            if mid_i is not None and (
                target_chat_id is None
                or chat is None
                or int(chat) == int(target_chat_id)
            ):
                return mid_i
        link = rt.get("link")
        if link:
            chat_hint, mid = parse_tme_message_link(str(link))
            if mid and (
                target_chat_id is None
                or chat_hint is None
                or int(chat_hint) == int(target_chat_id)
            ):
                return mid

    mid_ex = extras.get("reply_to_message_id")
    chat_ex = extras.get("reply_to_chat_id")
    if mid_ex is not None:
        try:
            mid_i = int(mid_ex)
        except (TypeError, ValueError):
            mid_i = None
        if mid_i is not None and (
            target_chat_id is None
            or chat_ex is None
            or int(chat_ex) == int(target_chat_id)
        ):
            return mid_i

    link = extras.get("reply_to_link")
    if link:
        chat_hint, mid = parse_tme_message_link(str(link))
        if mid and (
            target_chat_id is None
            or chat_hint is None
            or int(chat_hint) == int(target_chat_id)
        ):
            return mid
    return None
