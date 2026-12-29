"""Post-publish management for mirror/copy batches (delete / edit text / media)."""

from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    InputMediaAnimation,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)

from database_functions.channels_db import get_channel_by_id
from utils.telegram_link_preview import LINK_PREVIEW_DISABLED
from database_functions.copy_mirror_db import (
    get_copy_mirror_pending_extras,
    get_copy_mirror_pending_publish,
    merge_copy_mirror_pending_extras,
)
from database_functions.folders_db import get_folder_by_id
from database_functions.posts_db import mark_published_post_deleted
from utils.ui_emoji import E

logger = logging.getLogger(__name__)


def load_published_destinations(pk: int) -> list[dict[str, Any]]:
    extras = get_copy_mirror_pending_extras(pk)
    raw = extras.get("published_destinations") or []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            cid = int(item["channel_id"])
            mid = int(item["message_id"])
        except (KeyError, TypeError, ValueError):
            continue
        mids_raw = item.get("message_ids") or [mid]
        mids: list[int] = []
        for x in mids_raw:
            try:
                ix = int(x)
            except (TypeError, ValueError):
                continue
            if ix not in mids:
                mids.append(ix)
        if mid not in mids:
            mids.insert(0, mid)
        out.append(
            {
                "channel_id": cid,
                "message_id": mid,
                "message_ids": mids,
                "post_id": item.get("post_id"),
                "media_type": item.get("media_type"),
                "rich_media": item.get("rich_media") or [],
            }
        )
    return out


def mirror_published_summary_html(
    *,
    failed: list[int],
    published: list[dict],
    scope_type: str,
    scope_id: int,
) -> str:
    n = len(published)
    if failed:
        head = (
            f"{E.warn} <b>Копію частково опубліковано</b>\n\n"
            f"Успішно: <b>{n}</b> · помилок: <b>{len(failed)}</b>"
        )
    else:
        head = f"✅ <b>Копію опубліковано</b>\n\nКаналів: <b>{n}</b>"

    scope_line = ""
    if scope_type == "folder":
        folder = get_folder_by_id(int(scope_id))
        name = html.escape(folder[1]) if folder else str(scope_id)
        scope_line = f"\nПапка: <b>{name}</b>"
    elif scope_type == "channel":
        ch = get_channel_by_id(int(scope_id))
        name = html.escape(ch[2] if ch else str(scope_id))
        scope_line = f"\nКанал: <b>{name}</b>"

    return (
        f"{head}{scope_line}\n\n"
        f"{E.tools} <b>Меню керування постом</b>\n"
        "Можна видалити з усіх каналів, змінити текст або медіа."
    )


def destinations_have_media(destinations: list[dict]) -> bool:
    for d in destinations:
        mt = (d.get("media_type") or "").lower()
        if mt in {"photo", "video", "document", "animation"}:
            return True
        if len(d.get("message_ids") or []) > 1:
            return True
    return False


async def delete_published_batch(
    bot: Bot,
    *,
    pk: int,
    user_id: int,
) -> tuple[int, int, int]:
    """Returns (deleted, already_gone, errors)."""
    from database_functions.posts_db import add_post_deletion_log

    destinations = load_published_destinations(pk)
    deleted = gone = errors = 0
    for dest in destinations:
        channel_id = int(dest["channel_id"])
        mids = list(dest.get("message_ids") or [dest["message_id"]])
        local_gone = 0
        local_error = False
        detail = ""
        for mid in mids:
            try:
                await bot.delete_message(channel_id, int(mid))
            except TelegramBadRequest as exc:
                err = str(exc).lower()
                if "not found" in err or "message to delete not found" in err:
                    local_gone += 1
                    continue
                local_error = True
                detail = str(exc)[:160]
                break
            except Exception as exc:
                local_error = True
                detail = str(exc)[:160]
                break
        if local_error:
            status = "error"
            errors += 1
        elif local_gone == len(mids) and mids:
            status = "already_gone"
            gone += 1
        else:
            status = "deleted"
            deleted += 1
        post_id = dest.get("post_id")
        if post_id and status in {"deleted", "already_gone"}:
            try:
                mark_published_post_deleted(int(post_id))
            except Exception:
                logger.debug("mark deleted failed post_id=%s", post_id, exc_info=True)
        try:
            add_post_deletion_log(
                user_id=user_id,
                channel_id=channel_id,
                message_id=int(dest["message_id"]),
                post_row_id=int(post_id) if post_id else None,
                published_date="",
                status=status,
                detail=detail,
            )
        except Exception:
            logger.debug("deletion log failed", exc_info=True)

    merge_copy_mirror_pending_extras(
        pk,
        {
            "published_destinations": [],
            "published_deleted": True,
        },
    )
    return deleted, gone, errors


async def apply_text_to_batch(
    bot: Bot,
    destinations: list[dict],
    text_html: str,
) -> tuple[int, int]:
    """Edit caption/text on primary message of each destination. Returns (ok, errors)."""
    from utils.rich_message import caption_needs_rich
    from utils.telegram_rich_send import edit_rich_media_post

    ok = err = 0
    body = (text_html or "").strip()
    for dest in destinations:
        channel_id = int(dest["channel_id"])
        mid = int(dest["message_id"])
        mt = (dest.get("media_type") or "").lower()
        rich_refs = dest.get("rich_media") or []
        try:
            if rich_refs:
                if await edit_rich_media_post(
                    bot,
                    channel_id,
                    mid,
                    text_html=body,
                    media_refs=list(rich_refs),
                ):
                    ok += 1
                else:
                    err += 1
                continue
            if mt in {"photo", "video", "document", "animation"} or len(
                dest.get("message_ids") or []
            ) > 1:
                if caption_needs_rich(body, has_media=True):
                    logger.info(
                        "edit text skipped long caption without rich refs ch=%s mid=%s",
                        channel_id,
                        mid,
                    )
                    err += 1
                    continue
                await bot.edit_message_caption(
                    chat_id=channel_id,
                    message_id=mid,
                    caption=body or None,
                    parse_mode="HTML" if body else None,
                )
            else:
                await bot.edit_message_text(
                    chat_id=channel_id,
                    message_id=mid,
                    text=body or "‎",
                    parse_mode="HTML" if body else None,
                    link_preview_options=LINK_PREVIEW_DISABLED,
                )
            ok += 1
        except TelegramBadRequest as exc:
            logger.info("edit text failed ch=%s mid=%s: %s", channel_id, mid, exc)
            err += 1
        except Exception:
            logger.exception("edit text failed ch=%s mid=%s", channel_id, mid)
            err += 1
    return ok, err


def _media_class_for_message(message: Message):
    if message.photo:
        return InputMediaPhoto, message.photo[-1].file_id, "photo"
    if message.video:
        return InputMediaVideo, message.video.file_id, "video"
    if message.animation:
        return InputMediaAnimation, message.animation.file_id, "animation"
    if message.document:
        return InputMediaDocument, message.document.file_id, "document"
    return None, None, None


async def apply_media_to_batch(
    bot: Bot,
    destinations: list[dict],
    media_message: Message,
) -> tuple[int, int]:
    """Replace media on primary message where possible. Returns (ok, errors)."""
    ctor, file_id, new_type = _media_class_for_message(media_message)
    if not ctor or not file_id:
        return 0, len(destinations)

    ok = err = 0
    caption = (media_message.caption or "").strip() or None
    for dest in destinations:
        channel_id = int(dest["channel_id"])
        mid = int(dest["message_id"])
        # Albums: edit first frame only
        try:
            media = ctor(
                media=file_id,
                caption=caption,
                parse_mode="HTML" if caption else None,
            )
            await bot.edit_message_media(
                chat_id=channel_id,
                message_id=mid,
                media=media,
            )
            dest["media_type"] = new_type
            ok += 1
        except TelegramBadRequest as exc:
            logger.info("edit media failed ch=%s mid=%s: %s", channel_id, mid, exc)
            err += 1
        except Exception:
            logger.exception("edit media failed ch=%s mid=%s", channel_id, mid)
            err += 1
    return ok, err


def persist_destinations(pk: int, destinations: list[dict]) -> None:
    merge_copy_mirror_pending_extras(pk, {"published_destinations": destinations})


async def guard_published_manage(
    callback,
    pk: int,
) -> tuple[Any, list[dict]] | tuple[None, None]:
    """Validate pending + group admin. Returns (row, destinations) or (None, None)."""
    from utils.copy_utils.mirror_flow import group_admin_guard_user

    row = get_copy_mirror_pending_publish(pk)
    if not row:
        await callback.answer("Запис не знайдено.", show_alert=True)
        return None, None
    status = str(row[8] or "")
    if status not in {"published", "partial_failed"}:
        await callback.answer("Пост ще не опубліковано.", show_alert=True)
        return None, None
    dest_group_id = int(row[7])
    if int(callback.message.chat.id) != dest_group_id:
        await callback.answer("Неправильний чат.", show_alert=True)
        return None, None
    if not await group_admin_guard_user(
        callback.from_user.id if callback.from_user else 0, dest_group_id
    ):
        await callback.answer("Потрібні права адміністратора.", show_alert=True)
        return None, None
    destinations = load_published_destinations(pk)
    if not destinations:
        extras = get_copy_mirror_pending_extras(pk)
        if extras.get("published_deleted"):
            await callback.answer("Пост уже видалено.", show_alert=True)
        else:
            await callback.answer("Немає збережених повідомлень для керування.", show_alert=True)
        return None, None
    return row, destinations
