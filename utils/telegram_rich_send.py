"""sendRichMessage: медіа і довгий текст одним повідомленням, як у Reposter."""

from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp
from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, Message

from utils.rich_message import build_rich_album_html, build_rich_post_html, caption_needs_rich

logger = logging.getLogger(__name__)

_RICH_REFS_ATTR = "_skypost_rich_refs"


def _media_kind(media_type: str) -> str:
    return {
        "photo": "photo",
        "video": "video",
        "animation": "animation",
        "document": "document",
    }.get(media_type, "photo")


def buffered_item(
    media_type: str, raw: bytes, filename: str, *, has_spoiler: bool = False
) -> dict[str, Any]:
    return {
        "media_type": media_type,
        "data": raw,
        "filename": filename,
        "has_spoiler": has_spoiler,
    }


def file_id_item(
    media_type: str, file_id: str, *, has_spoiler: bool = False
) -> dict[str, Any]:
    return {
        "media_type": media_type,
        "file_id": file_id,
        "has_spoiler": has_spoiler,
    }


def _input_media(media_type: str, media_ref: str, *, has_spoiler: bool) -> dict[str, Any]:
    kind = _media_kind(media_type)
    payload: dict[str, Any] = {"type": kind, "media": media_ref}
    if has_spoiler and kind in ("photo", "video", "animation"):
        payload["has_spoiler"] = True
    return payload


def _file_id_from_sizes(value) -> str | None:
    if isinstance(value, list) and value:
        last = value[-1]
        if isinstance(last, dict):
            return last.get("file_id")
        return getattr(last, "file_id", None)
    return None


def rich_refs_from_api_result(result: dict | None) -> list[dict[str, str]]:
    if not isinstance(result, dict):
        return []
    refs: list[dict[str, str]] = []
    photo_id = _file_id_from_sizes(result.get("photo"))
    if photo_id:
        refs.append({"type": "photo", "file_id": str(photo_id)})
    elif isinstance(result.get("video"), dict) and result["video"].get("file_id"):
        refs.append({"type": "video", "file_id": str(result["video"]["file_id"])})
    elif isinstance(result.get("animation"), dict) and result["animation"].get("file_id"):
        refs.append({"type": "animation", "file_id": str(result["animation"]["file_id"])})
    elif isinstance(result.get("document"), dict) and result["document"].get("file_id"):
        refs.append({"type": "document", "file_id": str(result["document"]["file_id"])})
    rich = result.get("rich_message") if isinstance(result.get("rich_message"), dict) else {}
    blocks = rich.get("blocks") if isinstance(rich, dict) else None
    if blocks and not refs:
        refs.extend(_refs_from_api_blocks(blocks))
    return refs


def _refs_from_api_blocks(blocks) -> list[dict[str, str]]:
    refs: list[dict[str, str]] = []
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        kind = str(block.get("type") or "")
        if kind in {"collage", "slideshow"}:
            refs.extend(_refs_from_api_blocks(block.get("blocks") or []))
            continue
        if kind == "photo":
            file_id = _file_id_from_sizes(block.get("photo"))
            if file_id:
                refs.append({"type": "photo", "file_id": str(file_id)})
        elif kind == "video" and isinstance(block.get("video"), dict):
            file_id = block["video"].get("file_id")
            if file_id:
                refs.append({"type": "video", "file_id": str(file_id)})
        elif kind == "animation" and isinstance(block.get("animation"), dict):
            file_id = block["animation"].get("file_id")
            if file_id:
                refs.append({"type": "animation", "file_id": str(file_id)})
        elif kind == "document" and isinstance(block.get("document"), dict):
            file_id = block["document"].get("file_id")
            if file_id:
                refs.append({"type": "document", "file_id": str(file_id)})
    return refs


def rich_refs_from_message(message: Message | None) -> list[dict[str, str]]:
    if message is None:
        return []
    stored = getattr(message, _RICH_REFS_ATTR, None)
    if isinstance(stored, list) and stored:
        return [item for item in stored if item.get("file_id") and item.get("type")]
    refs: list[dict[str, str]] = []
    if getattr(message, "photo", None):
        refs.append({"type": "photo", "file_id": message.photo[-1].file_id})
    elif getattr(message, "video", None):
        refs.append({"type": "video", "file_id": message.video.file_id})
    elif getattr(message, "animation", None):
        refs.append({"type": "animation", "file_id": message.animation.file_id})
    elif getattr(message, "document", None):
        refs.append({"type": "document", "file_id": message.document.file_id})
    rich = getattr(message, "rich_message", None)
    blocks = getattr(rich, "blocks", None) if rich is not None else None
    if blocks and not refs:
        refs.extend(_refs_from_model_blocks(blocks))
    return refs


def _refs_from_model_blocks(blocks) -> list[dict[str, str]]:
    refs: list[dict[str, str]] = []
    for block in blocks or []:
        kind = str(getattr(block, "type", "") or "")
        if kind in {"collage", "slideshow"}:
            refs.extend(_refs_from_model_blocks(getattr(block, "blocks", None) or []))
            continue
        if kind == "photo" and getattr(block, "photo", None):
            refs.append({"type": "photo", "file_id": block.photo[-1].file_id})
        elif kind == "video" and getattr(block, "video", None):
            refs.append({"type": "video", "file_id": block.video.file_id})
        elif kind == "animation" and getattr(block, "animation", None):
            refs.append({"type": "animation", "file_id": block.animation.file_id})
        elif kind == "document" and getattr(block, "document", None):
            refs.append({"type": "document", "file_id": block.document.file_id})
    return refs


def rich_refs_from_messages(messages: list | None) -> list[dict[str, str]]:
    refs: list[dict[str, str]] = []
    for message in messages or []:
        for item in rich_refs_from_message(message):
            if item not in refs:
                refs.append(item)
    return refs


def message_was_sent_rich(message: Message | None) -> bool:
    if message is None:
        return False
    if getattr(message, _RICH_REFS_ATTR, None):
        return True
    return bool(getattr(message, "rich_message", None))


def _attach_refs(message: Message, refs: list[dict[str, str]]) -> Message:
    if not refs:
        return message
    try:
        object.__setattr__(message, _RICH_REFS_ATTR, refs)
    except Exception:
        try:
            setattr(message, _RICH_REFS_ATTR, refs)
        except Exception:
            pass
    return message


def _message_from_api_result(result: dict, chat_id: int) -> Message | None:
    refs = rich_refs_from_api_result(result)
    try:
        message = Message.model_validate(result)
        return _attach_refs(message, refs)
    except Exception:
        pass
    mid = result.get("message_id")
    if not mid:
        return None
    chat = result.get("chat") if isinstance(result.get("chat"), dict) else {
        "id": chat_id,
        "type": "supergroup",
    }
    try:
        message = Message.model_validate(
            {
                "message_id": int(mid),
                "date": int(result.get("date") or 0),
                "chat": chat,
            }
        )
        return _attach_refs(message, refs)
    except Exception:
        logger.exception("sendRichMessage result parse failed chat=%s", chat_id)
        return None


async def send_rich_media_post(
    bot: Bot,
    chat_id: int,
    *,
    text_html: str,
    items: list[dict[str, Any]],
    reply_markup: InlineKeyboardMarkup | None = None,
    disable_notification: bool | None = None,
    reply_to_message_id: int | None = None,
    protect_content: bool | None = None,
) -> Message | None:
    """Одне rich-повідомлення: один файл або колаж плюс повний текст."""
    usable = [
        item
        for item in items
        if item.get("media_type") and (item.get("data") or item.get("file_id"))
    ]
    if not usable or not (text_html or "").strip():
        return None

    media = []
    files: dict[str, tuple[str, bytes]] = {}
    for index, item in enumerate(usable, start=1):
        media_type = str(item.get("media_type") or "photo")
        spoiler = bool(item.get("has_spoiler")) and index == 1
        if item.get("file_id") and not item.get("data"):
            media_ref = str(item["file_id"])
        else:
            attach = f"media{index}"
            media_ref = f"attach://{attach}"
            raw = item.get("data") or b""
            filename = str(item.get("filename") or f"media{index}.bin")
            files[attach] = (filename, raw)
        media.append(
            {
                "id": f"m{index}",
                "media": _input_media(media_type, media_ref, has_spoiler=spoiler),
            }
        )

    if len(usable) == 1:
        html = build_rich_post_html(
            str(usable[0].get("media_type") or "photo"),
            text_html,
            has_spoiler=bool(usable[0].get("has_spoiler")),
        )
    else:
        html = build_rich_album_html(
            [str(item.get("media_type") or "photo") for item in usable],
            text_html,
            has_spoiler=any(item.get("has_spoiler") for item in usable),
        )

    rich_message = {
        "html": html,
        "skip_entity_detection": True,
        "media": media,
    }
    url = f"https://api.telegram.org/bot{bot.token}/sendRichMessage"
    timeout = aiohttp.ClientTimeout(total=180)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            if files:
                form = aiohttp.FormData()
                form.add_field("chat_id", str(chat_id))
                form.add_field(
                    "rich_message", json.dumps(rich_message, ensure_ascii=False)
                )
                if reply_markup is not None:
                    form.add_field(
                        "reply_markup",
                        json.dumps(
                            reply_markup.model_dump(exclude_none=True),
                            ensure_ascii=False,
                        ),
                    )
                if disable_notification:
                    form.add_field("disable_notification", "true")
                if protect_content:
                    form.add_field("protect_content", "true")
                if reply_to_message_id is not None:
                    form.add_field(
                        "reply_parameters",
                        json.dumps({"message_id": int(reply_to_message_id)}),
                    )
                for attach, (filename, raw) in files.items():
                    form.add_field(
                        attach,
                        raw,
                        filename=filename,
                        content_type="application/octet-stream",
                    )
                async with session.post(url, data=form) as response:
                    data = await response.json(content_type=None)
            else:
                payload: dict[str, Any] = {
                    "chat_id": chat_id,
                    "rich_message": rich_message,
                }
                if reply_markup is not None:
                    payload["reply_markup"] = reply_markup.model_dump(exclude_none=True)
                if disable_notification:
                    payload["disable_notification"] = True
                if protect_content:
                    payload["protect_content"] = True
                if reply_to_message_id is not None:
                    payload["reply_parameters"] = {
                        "message_id": int(reply_to_message_id)
                    }
                async with session.post(url, json=payload) as response:
                    data = await response.json(content_type=None)
    except Exception:
        logger.exception("sendRichMessage request failed chat=%s", chat_id)
        return None

    if not isinstance(data, dict) or not data.get("ok"):
        logger.warning(
            "sendRichMessage failed chat=%s: %s",
            chat_id,
            (data or {}).get("description") if isinstance(data, dict) else data,
        )
        return None
    message = _message_from_api_result(data.get("result") or {}, int(chat_id))
    if message is None:
        logger.warning("sendRichMessage ok without message_id chat=%s", chat_id)
    return message


async def send_rich_if_caption_long(
    bot: Bot,
    chat_id: int,
    *,
    text_html: str,
    items: list[dict[str, Any]],
    reply_markup: InlineKeyboardMarkup | None = None,
    disable_notification: bool | None = None,
    reply_to_message_id: int | None = None,
    protect_content: bool | None = None,
) -> Message | None:
    if not caption_needs_rich(text_html, has_media=bool(items)):
        return None
    return await send_rich_media_post(
        bot,
        chat_id,
        text_html=text_html,
        items=items,
        reply_markup=reply_markup,
        disable_notification=disable_notification,
        reply_to_message_id=reply_to_message_id,
        protect_content=protect_content,
    )


async def edit_rich_media_post(
    bot: Bot,
    chat_id: int,
    message_id: int,
    *,
    text_html: str,
    media_refs: list[dict[str, str]],
    reply_markup: InlineKeyboardMarkup | None = None,
) -> bool:
    """Править уже надіслане rich-повідомлення, лишаючи ті самі файли."""
    usable = [item for item in media_refs if item.get("file_id") and item.get("type")]
    if not usable:
        return False
    media = []
    for index, item in enumerate(usable, start=1):
        media.append(
            {
                "id": f"m{index}",
                "media": _input_media(
                    str(item["type"]), str(item["file_id"]), has_spoiler=False
                ),
            }
        )
    if len(usable) == 1:
        html = build_rich_post_html(str(usable[0]["type"]), text_html)
    else:
        html = build_rich_album_html([str(item["type"]) for item in usable], text_html)
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "message_id": int(message_id),
        "rich_message": {
            "html": html,
            "skip_entity_detection": True,
            "media": media,
        },
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup.model_dump(exclude_none=True)
    url = f"https://api.telegram.org/bot{bot.token}/editMessageText"
    try:
        timeout = aiohttp.ClientTimeout(total=60)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=payload) as response:
                data = await response.json(content_type=None)
    except Exception:
        logger.exception(
            "edit rich message failed chat=%s mid=%s", chat_id, message_id
        )
        return False
    if not isinstance(data, dict) or not data.get("ok"):
        logger.warning(
            "edit rich message failed chat=%s mid=%s: %s",
            chat_id,
            message_id,
            (data or {}).get("description") if isinstance(data, dict) else data,
        )
        return False
    return True
