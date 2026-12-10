"""Telethon monitor: @povitryanatrivogaaa → channel posts by region (no approve)."""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

from aiogram import Bot
from telethon import events

from database_functions.alerts_db import list_direction_copy_channels
from utils.alerts_direction_parse import (
    DIRECTION_DONOR_CHAT_IDS,
    DIRECTION_DONOR_USERNAME,
    filter_slices_for_channel,
    split_direction_by_regions,
)
from utils.copy_utils.mirror_publish_delivery import mirror_format_caption_html
from utils.copy_utils.telethon_copy_client import get_telethon_client

logger = logging.getLogger(__name__)

# Dedup: (channel_id, donor_msg_id, oblast_key)
_RECENT: set[tuple[str, int, str]] = set()
_RECENT_ORDER: list[tuple[str, int, str]] = []
_RECENT_MAX = 2000


def _remember(key: tuple[str, int, str]) -> bool:
    """True якщо вже бачили."""
    if key in _RECENT:
        return True
    _RECENT.add(key)
    _RECENT_ORDER.append(key)
    while len(_RECENT_ORDER) > _RECENT_MAX:
        old = _RECENT_ORDER.pop(0)
        _RECENT.discard(old)
    return False


def _build_post_html(source_text: str, settings: dict, channel_id: int) -> str:
    """Шаблон напрямку з {source_text} або просто текст донора + автопідпис."""
    from utils.alerts_service import _entities_to_html

    template = (settings.get("direction_alert_text") or "").strip()
    safe_source = html.escape(source_text)
    if template:
        # Entities → HTML, потім підставляємо source (щоб не зламати offsets)
        body = _entities_to_html(template, settings.get("direction_alert_entities"))
        body = body.replace("{source_text}", safe_source)
        for ph in (
            "{region_name}",
            "{oblast_name}",
            "{region_type}",
            "{alert_types}",
            "{danger_level}",
        ):
            body = body.replace(ph, "")
        body = body.strip()
    else:
        body = safe_source
    return mirror_format_caption_html(body, int(channel_id))


async def _send_direction_to_channel(
    bot: Bot,
    *,
    channel_id: str,
    settings: dict,
    text: str,
    photo_file_id: str | None = None,
) -> bool:
    html_body = _build_post_html(text, settings, int(channel_id))
    try:
        cid = int(channel_id)
    except (TypeError, ValueError):
        return False
    try:
        # Власне медіа шаблону напрямку — опційно поверх тексту донора
        media_id = photo_file_id or settings.get("direction_photo_file_id")
        media_type = settings.get("direction_media_type") or "photo"
        if media_id and not photo_file_id:
            # Шаблонне фото каналу + caption = напрямок
            caption = html_body if len(html_body) <= 1024 else None
            if media_type == "video":
                await bot.send_video(
                    cid, media_id, caption=caption, parse_mode="HTML" if caption else None
                )
            elif media_type == "animation":
                await bot.send_animation(
                    cid, media_id, caption=caption, parse_mode="HTML" if caption else None
                )
            else:
                await bot.send_photo(
                    cid, media_id, caption=caption, parse_mode="HTML" if caption else None
                )
            if html_body and caption is None:
                await bot.send_message(
                    cid, html_body, parse_mode="HTML", disable_web_page_preview=True
                )
            return True
        await bot.send_message(
            cid, html_body, parse_mode="HTML", disable_web_page_preview=True
        )
        return True
    except Exception:
        logger.exception("direction send failed channel=%s", channel_id)
        return False


class AlertsDirectionMonitor:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._started = False

    async def start(self, bot: Bot) -> None:
        async with self._lock:
            if self._started:
                return
            client = await get_telethon_client()
            if not client:
                logger.warning("Direction monitor: Telethon inactive")
                return

            async def on_new(ev: events.NewMessage.Event):
                try:
                    msg = ev.message
                    if getattr(msg, "grouped_id", None):
                        return
                    if not getattr(msg, "post", False):
                        return
                    if getattr(msg, "action", None) is not None:
                        return
                    await self._handle(bot, msg)
                except Exception:
                    logger.exception("direction monitor newmessage")

            # Підписка на конкретний канал + username (надійніше за chats=None фільтр)
            try:
                entity = await client.get_entity(DIRECTION_DONOR_USERNAME)
                client.add_event_handler(
                    on_new, events.NewMessage(chats=entity)
                )
                logger.info(
                    "Direction monitor: listening @%s id=%s",
                    DIRECTION_DONOR_USERNAME,
                    getattr(entity, "id", None),
                )
            except Exception:
                logger.exception(
                    "Direction monitor: cannot resolve @%s — fallback chats=None filter",
                    DIRECTION_DONOR_USERNAME,
                )

                async def on_any(ev: events.NewMessage.Event):
                    try:
                        msg = ev.message
                        if getattr(msg, "grouped_id", None):
                            return
                        if not getattr(msg, "post", False):
                            return
                        chat_id = getattr(ev, "chat_id", None) or getattr(
                            getattr(msg, "peer_id", None), "channel_id", None
                        )
                        if chat_id not in DIRECTION_DONOR_CHAT_IDS and abs(
                            int(chat_id or 0)
                        ) not in {1547049625}:
                            return
                        await self._handle(bot, msg)
                    except Exception:
                        logger.exception("direction monitor fallback")

                client.add_event_handler(on_any, events.NewMessage(chats=None))

            self._started = True

    async def stop(self) -> None:
        async with self._lock:
            self._started = False

    async def _handle(self, bot: Bot, msg: Any) -> None:
        text = (getattr(msg, "message", None) or getattr(msg, "raw_text", None) or "").strip()
        if not text:
            return
        slices = split_direction_by_regions(text)
        if not slices:
            return

        channels = list_direction_copy_channels()
        if not channels:
            return

        donor_msg_id = int(getattr(msg, "id", 0) or 0)
        for ch in channels:
            channel_id = str(ch["channel_id"])
            matched = filter_slices_for_channel(
                slices,
                regions=ch.get("regions") or [],
                parse_all=bool(ch.get("parse_all")),
            )
            if not matched:
                continue
            # Один пост на канал: обʼєднати релевантні блоки
            combined = "\n\n".join(s.text for s in matched).strip()
            if not combined:
                continue
            # Dedup по першому ключу + msg
            dedupe_key = (
                channel_id,
                donor_msg_id,
                ",".join(sorted({s.oblast_key for s in matched})),
            )
            if _remember(dedupe_key):
                continue
            await _send_direction_to_channel(
                bot,
                channel_id=channel_id,
                settings=ch,
                text=combined,
            )


alerts_direction_monitor = AlertsDirectionMonitor()


async def start_alerts_direction_monitor(bot: Bot) -> None:
    await alerts_direction_monitor.start(bot)


async def stop_alerts_direction_monitor() -> None:
    await alerts_direction_monitor.stop()
