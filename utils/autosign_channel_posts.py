"""Автопідпис на пости, опубліковані в канал не через бота."""

from __future__ import annotations

import logging
import re

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Message

from database_functions.auto_signatures_db import (
    get_auto_signature,
    is_manual_autosign_enabled,
)
from utils.channel_post_utils import channel_post_media_type, channel_post_text
from utils.telegram_link_preview import LINK_PREVIEW_DISABLED

logger = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_CAPTION_LIMIT = 1024
_TEXT_LIMIT = 4096


def _plain(html: str) -> str:
    return _TAG_RE.sub("", html or "").replace("\xa0", " ").strip()


def signature_already_present(body_html: str, sig_html: str) -> bool:
    """True якщо підпис уже є в тексті (HTML або plain)."""
    sig = (sig_html or "").strip()
    if not sig:
        return True
    body = body_html or ""
    if sig in body:
        return True
    plain_sig = _plain(sig)
    if not plain_sig:
        return True
    plain_body = _plain(body)
    if not plain_body:
        return False
    if plain_body.endswith(plain_sig):
        return True
    # підпис уже всередині (напр. користувач вставив вручну)
    return plain_sig in plain_body


def append_signature_html(body_html: str, sig_html: str) -> str:
    from utils.channel_caption_format import trim_before_signature

    from utils.premium_emoji_html import premium_emoji_canonical_to_html

    body = trim_before_signature(body_html or "")
    sig = premium_emoji_canonical_to_html((sig_html or "").strip())
    if not sig:
        return body
    if signature_already_present(body, sig):
        return body
    sep = "\n\n" if body else ""
    return f"{body}{sep}{sig}"


async def maybe_autosign_external_channel_post(bot: Bot, message: Message) -> bool:
    """
    Якщо ввімкнено «на ручні пости» і в пості немає автопідпису —
    дописує підпис через edit_message_*.
    Повертає True, якщо повідомлення відредаговано.
    """
    if message.chat.type != "channel":
        return False

    # Пости самого бота (коли from_user доступний)
    if message.from_user and message.from_user.id == bot.id:
        return False

    channel_id = int(message.chat.id)
    if not is_manual_autosign_enabled(channel_id):
        return False

    sig_row = get_auto_signature(channel_id)
    if not sig_row:
        return False
    sig_html = (sig_row[3] or "").strip()
    if not sig_html:
        return False

    body = channel_post_text(message)
    media_t = channel_post_media_type(message)
    if not body.strip() and not media_t:
        return False

    if signature_already_present(body, sig_html):
        return False

    new_html = append_signature_html(body, sig_html)
    if new_html == body:
        return False

    has_media = bool(media_t) or bool(message.photo or message.video or message.document or message.animation)
    limit = _CAPTION_LIMIT if has_media else _TEXT_LIMIT
    if len(new_html) > limit:
        logger.info(
            "autosign skip ch=%s mid=%s: text too long (%s > %s)",
            channel_id,
            message.message_id,
            len(new_html),
            limit,
        )
        return False

    try:
        if has_media:
            await bot.edit_message_caption(
                chat_id=channel_id,
                message_id=message.message_id,
                caption=new_html,
                parse_mode="HTML",
            )
        else:
            await bot.edit_message_text(
                chat_id=channel_id,
                message_id=message.message_id,
                text=new_html,
                parse_mode="HTML",
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
        logger.info(
            "autosign applied ch=%s mid=%s",
            channel_id,
            message.message_id,
        )
        return True
    except TelegramBadRequest as exc:
        logger.info(
            "autosign edit failed ch=%s mid=%s: %s",
            channel_id,
            message.message_id,
            exc,
        )
        return False
    except Exception:
        logger.exception(
            "autosign edit failed ch=%s mid=%s",
            channel_id,
            message.message_id,
        )
        return False
