"""Допоміжні функції для контент-плану."""
import html
import re
from typing import Any, Optional, Tuple

from utils.album import media_item_from_message
from utils.message_html import message_to_html
from utils.post_utils import deserialize_url_buttons, send_post_preview


def channel_post_link(channel_row, message_id: int) -> str:
    """Публічне або приватне посилання на пост у каналі."""
    if channel_row and len(channel_row) > 3 and channel_row[3]:
        return f"https://t.me/{channel_row[3]}/{message_id}"
    channel_id = int(channel_row[1]) if channel_row and len(channel_row) > 1 else 0
    chat_id_str = str(channel_id)
    chat_id_for_link = (
        chat_id_str[4:] if chat_id_str.startswith("-100") else str(abs(channel_id))
    )
    return f"https://t.me/c/{chat_id_for_link}/{message_id}"


def edit_post_data_from_published(
    row: tuple,
    channel_row,
    *,
    hydrated_media: list | None = None,
) -> dict:
    """Готує edit_post_data для PostEditing з рядка posts (+ опційно з copy)."""
    from database_functions.content_plan_db import published_post_content_data

    content = published_post_content_data(row)
    channel_id = int(row[2])
    message_id = int(row[3])
    settings = dict(content.get("settings") or {})
    source_ids = settings.get("message_ids") or [message_id]
    source_ids = [int(x) for x in source_ids if x]
    if message_id not in source_ids:
        source_ids.insert(0, message_id)

    media_files = hydrated_media if hydrated_media is not None else list(
        content.get("media_files") or []
    )
    if not media_files and content.get("media_file_id"):
        media_files = [
            {
                "type": content.get("media_type") or "photo",
                "file_id": content["media_file_id"],
                "caption": "",
            }
        ]

    url_buttons = content.get("url_buttons") or []
    if url_buttons and isinstance(url_buttons, list) and url_buttons:
        sample = url_buttons[0][0] if url_buttons[0] else None
        if isinstance(sample, dict):
            url_buttons = deserialize_url_buttons(url_buttons)

    channel_title = channel_row[2] if channel_row else "Канал"
    channel_link = ""
    if channel_row and len(channel_row) > 4 and channel_row[4]:
        channel_link = channel_row[4]

    source_types = [
        (item.get("type") or content.get("media_type") or "text")
        for item in media_files
    ]
    if not source_types:
        source_types = ["text"]

    return {
        "channel_id": channel_id,
        "original_message_id": message_id,
        "source_message_ids": source_ids,
        "source_media_types": source_types,
        "channel_title": channel_title,
        "channel_link": channel_link,
        "text": content.get("text") or "",
        "media_files": media_files,
        "url_buttons": url_buttons,
        "settings": {
            "notification": True,
            "pin_message": bool(settings.get("pin_message")),
            "disable_comments": bool(settings.get("disable_comments")),
        },
        "published_post_id": int(row[0]),
    }


async def hydrate_media_from_channel(
    bot,
    channel_id: int,
    message_ids: list[int],
    *,
    stash_chat_id: int,
) -> tuple[str, list[dict[str, Any]]]:
    """Копіює пости з каналу в особисті, щоб отримати file_id, потім прибирає копії."""
    text = ""
    files: list[dict[str, Any]] = []
    copied_ids: list[int] = []
    for mid in message_ids[:10]:
        try:
            copied = await bot.copy_message(
                chat_id=stash_chat_id,
                from_chat_id=int(channel_id),
                message_id=int(mid),
            )
        except Exception:
            continue
        copied_ids.append(copied.message_id)
        html_body = message_to_html(copied)
        if html_body and not text:
            text = html_body
        item = media_item_from_message(copied)
        if item:
            if html_body:
                item["caption"] = html_body
            files.append(item)
    for cid in copied_ids:
        try:
            await bot.delete_message(stash_chat_id, cid)
        except Exception:
            pass
    return text, files


async def send_post_preview_to_user(bot, user_id: int, content_data: dict) -> Any:
    """Превʼю поста користувачу в особисті (як у батьківському контент-плані)."""
    data = dict(content_data)
    ub = data.get("url_buttons")
    if ub and isinstance(ub, list) and len(ub) > 0:
        sample = ub[0][0] if ub[0] else None
        if isinstance(sample, dict):
            data["url_buttons"] = deserialize_url_buttons(ub)
    return await send_post_preview(bot, user_id, data)


async def send_published_post_preview_to_user(
    bot,
    user_id: int,
    *,
    channel_id: int,
    message_id: int,
    content_data: dict,
) -> Any:
    """Превʼю опублікованого поста: copy з каналу (медіа/HTML/кнопки), інакше з БД."""
    settings = content_data.get("settings") or {}
    msg_ids = settings.get("message_ids")
    if not isinstance(msg_ids, list) or not msg_ids:
        msg_ids = [int(message_id)]

    try:
        if len(msg_ids) > 1:
            copied = await bot.copy_messages(
                chat_id=user_id,
                from_chat_id=int(channel_id),
                message_ids=[int(x) for x in msg_ids[:10]],
            )
            if copied:
                return copied[0]
        return await bot.copy_message(
            chat_id=user_id,
            from_chat_id=int(channel_id),
            message_id=int(message_id),
        )
    except Exception:
        return await send_post_preview_to_user(bot, user_id, content_data)


def format_post_preview(content_data: dict) -> str:
    """Короткий HTML-текст для картки поста в контент-плані."""
    parts = []
    text = (content_data.get("text") or "").strip()
    if text:
        snippet = text[:400] + ("…" if len(text) > 400 else "")
        parts.append(html.escape(snippet))
    media_files = content_data.get("media_files") or []
    if len(media_files) > 1:
        parts.append(f"📎 Медіагрупа: {len(media_files)} файлів")
    elif content_data.get("has_media") or (len(media_files) == 1):
        mtype = content_data.get("media_type") or (
            media_files[0].get("type") if media_files else ""
        )
        parts.append(f"📎 Медіа: {html.escape(str(mtype or 'файл'))}")
    return "\n".join(parts) if parts else "—"


def parse_time_input_content_plan(text: str) -> Optional[Tuple[int, int]]:
    """Парсинг часу для зміни плану: HH:MM, HH MM, HHMM, H."""
    if not text:
        return None
    raw = text.strip()
    m = re.match(r"^(\d{1,2})[:h](\d{1,2})$", raw, re.I)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return h, mi
        return None
    m = re.match(r"^(\d{1,2})\s+(\d{1,2})$", raw)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return h, mi
        return None
    m = re.match(r"^(\d{3,4})$", raw)
    if m:
        digits = m.group(1)
        if len(digits) == 3:
            h, mi = int(digits[0]), int(digits[1:3])
        else:
            h, mi = int(digits[:2]), int(digits[2:4])
        if 0 <= h <= 23 and 0 <= mi <= 59:
            return h, mi
        return None
    m = re.match(r"^(\d{1,2})$", raw)
    if m:
        h = int(m.group(1))
        if 0 <= h <= 23:
            return h, 0
    return None


def post_data_from_scheduled_sqlite_row(row: tuple) -> dict:
    """post_data для PostCreation з сирого рядка scheduled_posts."""
    import json

    post_text = row[3] or ""
    media_type = row[4]
    media_file_id = row[5]
    media_files_json = row[6]
    url_buttons_val = row[7]
    settings_json = row[11]
    media_files = []
    if media_files_json:
        try:
            media_files = json.loads(media_files_json)
        except (json.JSONDecodeError, TypeError):
            media_files = []
    if not media_files and media_file_id:
        media_files = [
            {
                "type": media_type or "photo",
                "file_id": media_file_id,
                "caption": "",
            }
        ]
    settings = {}
    if settings_json:
        try:
            settings = json.loads(settings_json)
        except (json.JSONDecodeError, TypeError):
            settings = {}
    base = {"notification": True, "pin_message": False, "disable_comments": False}
    base.update(settings)
    ub_raw = url_buttons_val if isinstance(url_buttons_val, str) else ""
    from utils.post_utils import load_url_buttons_rows

    stored_json = isinstance(ub_raw, str) and ub_raw.strip().startswith("[")
    return {
        "text": post_text,
        "media_files": media_files,
        "url_buttons": load_url_buttons_rows(ub_raw) if ub_raw else [],
        "url_buttons_raw_text": "" if stored_json else ub_raw,
        "url_buttons_entities": [],
        "settings": base,
    }
