from __future__ import annotations

from utils.ui_emoji import E, Icon
import asyncio
import html as html_lib
import json
import logging
import re
from datetime import datetime, timezone
from typing import Iterable, Union
from zoneinfo import ZoneInfo

from aiogram import Bot, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup

from database_functions.channels_db import (
    channel_title_html_link,
    chat_title_html_link_by_id,
    get_all_channels,
    get_channel_by_id,
    get_mirror_publish_target_channel_ids,
)
from database_functions.client_db import (
    get_user_confirm_publish_status,
    get_user_timezone,
    user_timezone_label,
)
from database_functions.copy_mirror_db import (
    claim_copy_mirror_pending_publish,
    get_copy_mirror_pending_extras,
    get_copy_mirror_pending_publish,
    insert_copy_mirror_ai_image,
    merge_copy_mirror_pending_extras,
    set_copy_mirror_pending_publish_status,
)
from database_functions.posts_db import add_scheduled_post
from keyboards.client_keyboards.copy_mirror_keyboards import get_mirror_pending_ui_keyboard
from utils.telegram_link_preview import LINK_PREVIEW_DISABLED
from keyboards.client_keyboards.post_keyboards import (
    get_post_editing_keyboard,
    get_schedule_calendar_keyboard,
)
from app.runtime import bot
from states.client_states import PostCreation
from utils.post_utils import deserialize_url_buttons, send_post_preview
from utils.copy_utils.copy_mirror_bot_delivery import (
    TELEGRAM_CAPTION_HTML_MAX,
    TELEGRAM_MESSAGE_HTML_MAX,
    caption_html,
    download_bytes,
    fit_telegram_html,
)
from utils.copy_utils.telethon_copy_client import get_telethon_client
from utils.copy_utils.mirror_publish_delivery import (
    build_news_schedule_payload,
    mirror_caption_for_target,
    mirror_file_id_for_photo_bytes,
    mirror_plain_text_from_caption_html,
    mirror_try_watermark_photo_bytes,
    publish_mirror_messages_to_targets,
    publish_news_api_to_targets,
    resolve_news_photo_bytes,
)

logger = logging.getLogger(__name__)

_POST_PREVIEW_IDS_KEY = "post_editing_preview_message_ids"


def folder_id_cell(row: tuple) -> int | None:
    if len(row) > 11 and row[11] is not None:
        return int(row[11])
    return None


def channels_pairs_in_folder(owner_uid: int, folder_id: int) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for r in get_all_channels(user_id=owner_uid, only_active=True):
        fid = folder_id_cell(r)
        if fid is not None and fid == int(folder_id):
            out.append((int(r[1]), r[2] or str(r[1])))
    return out


def user_manages_mirror_scope(
    user_id: int, owner_uid: int, scope_type: str, scope_id: int
) -> bool:
    """Власник копії, власник/редактор папки або редактор каналу."""
    if not user_id:
        return False
    uid = int(user_id)
    if uid == int(owner_uid):
        return True
    st = str(scope_type or "")
    sid = int(scope_id)
    if st == "folder":
        from database_functions.folder_editors_db import is_folder_editor
        from database_functions.folders_db import get_folder_by_id

        folder = get_folder_by_id(sid)
        if folder and int(folder[2]) == uid:
            return True
        return is_folder_editor(sid, uid)
    if st == "channel":
        from database_functions.channels_db import get_user_channel_role

        role = get_user_channel_role(uid, sid)
        return role in ("owner", "admin")
    return False


def user_manages_mirror_destination(user_id: int, dest_group_id: int) -> bool:
    from database_functions.copy_mirror_db import list_copy_destinations_for_group

    for owner_uid, scope_type, scope_id in list_copy_destinations_for_group(
        int(dest_group_id)
    ):
        if user_manages_mirror_scope(user_id, owner_uid, scope_type, scope_id):
            return True
    return False


async def group_admin_guard_user(user_id: int, dest_group_id: int) -> bool:
    """Адмін чату апруву, власник папки/каналу або редактор цієї папки."""
    if not user_id:
        return False
    try:
        cm = await bot.get_chat_member(dest_group_id, user_id)
        if getattr(cm, "status", "") in ("creator", "administrator"):
            return True
    except Exception:
        pass
    return user_manages_mirror_destination(int(user_id), int(dest_group_id))


async def load_tl_messages(donor_chat_id: int, mids: list[int]) -> list | None:
    tl = await get_telethon_client()
    if not tl:
        return None
    msgs = await tl.get_messages(donor_chat_id, ids=mids)
    if msgs is None:
        return None
    if not isinstance(msgs, list):
        msgs = [msgs]
    out = sorted([m for m in msgs if m is not None], key=lambda z: z.id)
    if len(out) != len(set(mids)):
        return None
    return out


def extras_extra_channel_ids(extras: dict) -> list[int]:
    raw = extras.get("extra_channel_ids") or []
    if not isinstance(raw, list):
        return []
    ids: list[int] = []
    for x in raw:
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            continue
    return ids


def merge_mirror_targets(owner_uid: int, scope_type: str, scope_id: int, extras: dict) -> list[int]:
    base = get_mirror_publish_target_channel_ids(owner_uid, scope_type, scope_id)
    extra = extras_extra_channel_ids(extras)
    return list(dict.fromkeys([*base, *extra]))


def donor_original_message_url(donor_chat_id: int, message_id: int | None) -> str | None:
    if message_id is None:
        return None
    try:
        mid = int(message_id)
        chat_id = int(donor_chat_id)
    except (TypeError, ValueError):
        return None
    if mid <= 0:
        return None
    sid = str(chat_id)
    chat_id_for_link = sid[4:] if sid.startswith("-100") else str(abs(chat_id))
    return f"https://t.me/c/{chat_id_for_link}/{mid}"


def _pending_first_message_id(row) -> int | None:
    if not row:
        return None
    try:
        mids = [int(x) for x in json.loads(row[6] or "[]")]
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return min(mids) if mids else None


def mirror_confirmation_html(
    *,
    owner_uid: int,
    donor_title: str | None,
    donor_chat_id: int,
    posted_at,
    scope_type: str,
    scope_id: int,
    is_from_news_api: bool = False,
    source_name: str | None = None,
    source_url: str | None = None,
    news_kind: str | None = None,
    is_partial: bool = False,
    original_message_id: int | None = None,
) -> str:
    donor_label = (donor_title or "").strip()

    tz_name = get_user_timezone(owner_uid)
    zi = ZoneInfo(tz_name)
    dt = posted_at or datetime.now(timezone.utc)
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=timezone.utc)
    local = dt.astimezone(zi)
    time_line = local.strftime("%d.%m.%Y %H:%M")
    tz_hint = html_lib.escape(user_timezone_label(owner_uid), quote=False)

    targets = get_mirror_publish_target_channel_ids(owner_uid, scope_type, scope_id)
    max_lines = 12
    lines: list[str] = []
    for cid in targets[:max_lines]:
        ch_row = get_channel_by_id(cid, owner_uid)
        lines.append(f"• {channel_title_html_link(ch_row, fallback_chat_id=cid)}")
    targets_block = "\n".join(lines) if lines else "• <i>немає цільових каналів</i>"
    if len(targets) > max_lines:
        targets_block += f"\n• <i>… ще {len(targets) - max_lines}</i>"

    if is_from_news_api:
        from utils.copy_utils.external_news_deliver import format_news_source_line_html

        kind = (news_kind or "").strip().lower()
        if not kind:
            low = donor_label.lower()
            if low.startswith("threads"):
                kind = "threads"
            else:
                kind = "rss"
        src = (source_name or "").strip()
        if not src:
            for prefix in ("RSS · ", "Threads · ", "GEO · "):
                if donor_label.startswith(prefix):
                    src = donor_label[len(prefix) :].strip()
                    break
            src = src or donor_label or "Джерело"
        source_line = format_news_source_line_html(
            source_name=src,
            url=source_url,
            kind=kind,
            is_partial=bool(is_partial),
        )
        time_label = "Отримано"
        return (
            "Підтвердіть публікацію у вибрані канали SkyPost або оберіть іншу дію.\n\n"
            f"{source_line}\n"
            f"{E.clock} <b>{time_label}:</b> {time_line} ({tz_hint})\n\n"
            f"<b>Канали призначення ({len(targets)}):</b>\n{targets_block}\n\n"
            "<b>Опублікувати пост у ваших каналах?</b>"
        )

    donor_html = chat_title_html_link_by_id(donor_label or None, int(donor_chat_id))
    original_url = donor_original_message_url(int(donor_chat_id), original_message_id)
    original_line = (
        f'🔗 <a href="{html_lib.escape(original_url, quote=True)}">Оригінальне повідомлення</a>\n'
        if original_url
        else ""
    )
    return (
        f"📝 <b>Новий пост від донора:</b> {donor_html}\n"
        f"{original_line}"
        f"{E.clock} <b>Опубліковано у джерелі:</b> {time_line} ({tz_hint})\n\n"
        f"<b>Канали призначення ({len(targets)}):</b>\n{targets_block}\n\n"
        "<b>Опублікувати пост у ваших каналах?</b>"
    )


def extras_is_news_api(extras: dict | None) -> bool:
    return bool(extras and extras.get("is_from_news_api"))


async def mirror_maybe_auto_ai_rewrite(
    *,
    pk: int,
    owner_uid: int,
    scope_type: str,
    scope_id: int,
    donor_chat_id: int,
    mids: list[int],
    extras: dict,
    replaced_text_html: str | None,
    cached_tl_msgs=None,
) -> tuple[str | None, object]:
    """Якщо у scope увімкнено ai_rewrite і тексту ще немає — one-shot improve.

    Повертає (replaced_text_html, cached_tl_msgs).
    """
    try:
        from database_functions.clone_db import get_copy_scope_settings

        scope_ai = get_copy_scope_settings(scope_type, scope_id).get("ai_rewrite")
    except Exception:
        scope_ai = False
    if not scope_ai or (replaced_text_html and str(replaced_text_html).strip()):
        return replaced_text_html, cached_tl_msgs

    try:
        from utils.chatgpt_service import (
            mirror_improve_result_to_html,
            one_shot_improve,
        )
        from utils.copy_utils.mirror_publish_delivery import (
            mirror_plain_text_from_caption_html,
        )

        source_html = ""
        source_plain = ""
        if extras_is_news_api(extras):
            source_html = str(extras.get("news_text") or "")
            source_plain = mirror_plain_text_from_caption_html(source_html)
        else:
            if cached_tl_msgs is None:
                cached_tl_msgs = await load_tl_messages(donor_chat_id, mids)
            if cached_tl_msgs:
                parts_html = [
                    caption_html(m)
                    for m in cached_tl_msgs
                    if mirror_plain_text_from_caption_html(caption_html(m))
                ]
                source_html = "\n\n".join(parts_html)
                source_plain = "\n\n".join(
                    mirror_plain_text_from_caption_html(caption_html(m))
                    for m in cached_tl_msgs
                    if mirror_plain_text_from_caption_html(caption_html(m))
                )
        if source_plain.strip():
            improved, _err = await one_shot_improve(
                owner_uid,
                source_plain,
                source_html=source_html or None,
            )
            if improved:
                replaced_text_html = mirror_improve_result_to_html(
                    source_html, improved
                )
                merge_copy_mirror_pending_extras(
                    pk, {"replaced_text_html": replaced_text_html}
                )
                if extras_is_news_api(extras):
                    merge_copy_mirror_pending_extras(
                        pk, {"news_text": replaced_text_html}
                    )
    except Exception:
        logger.exception("auto ai_rewrite failed pk=%s", pk)
    return replaced_text_html, cached_tl_msgs


async def mirror_delete_group_preview_messages(bot: Bot, chat_id: int, extras: dict) -> None:
    ids: list[int] = []
    raw = extras.get("preview_message_ids")
    if isinstance(raw, list):
        for x in raw:
            try:
                ids.append(int(x))
            except (TypeError, ValueError):
                pass
    pm = extras.get("preview_photo_message_id")
    if pm is not None:
        try:
            ids.append(int(pm))
        except (TypeError, ValueError):
            pass
    bar_id = extras.get("preview_url_buttons_message_id")
    if bar_id is not None:
        try:
            ids.append(int(bar_id))
        except (TypeError, ValueError):
            pass
    cmid = extras.get("confirmation_message_id")
    for mid in dict.fromkeys(ids):
        if cmid is not None and int(mid) == int(cmid):
            continue
        try:
            await bot.delete_message(chat_id=chat_id, message_id=mid)
        except TelegramBadRequest:
            pass


def _mirror_pending_media_flags(
    extras: dict,
    *,
    tl_msgs_hint: Iterable | None = None,
) -> tuple[bool, bool, bool, int | None]:
    """has_any, has_photo_single, is_media_group, preview_photo_message_id."""
    pm = extras.get("preview_photo_message_id")
    try:
        pm_i = int(pm) if pm is not None else None
    except (TypeError, ValueError):
        pm_i = None

    strip = bool(extras.get("strip_media"))
    generated = (
        not strip
        and bool(extras.get("replaced_photo_file_id") or pm_i)
    )

    if extras_is_news_api(extras):
        has_media = generated
        return has_media, has_media, False, pm_i

    is_grp = bool(extras.get("is_media_group_preview"))
    has_any = False
    has_photo_single = False
    if tl_msgs_hint is not None:
        tl_list = sorted(list(tl_msgs_hint), key=lambda x: getattr(x, "id", 0))
        is_grp = len(tl_list) > 1
        for m in tl_list:
            if getattr(m, "photo", None) or getattr(m, "video", None):
                has_any = True
            if getattr(m, "document", None) or getattr(m, "animation", None):
                has_any = True
        has_photo_single = len(tl_list) == 1 and bool(
            getattr(tl_list[0], "photo", None)
        )

    if generated:
        has_any = True
        if not is_grp:
            has_photo_single = True
    return has_any, has_photo_single, is_grp, pm_i


async def mirror_restore_group_confirmation(bot: Bot, pk: int) -> None:
    """Повертає повну клавіатуру апруву — спочатку edit in-place, без спаму нових повідомлень."""
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        return
    dest_gid = int(row[7])
    extras = get_copy_mirror_pending_extras(pk)
    is_news = extras_is_news_api(extras)
    posted_at = datetime.now(timezone.utc)
    tl_list = None
    if not is_news:
        mids = sorted(int(x) for x in json.loads(row[6] or "[]"))
        try:
            tg_msgs = await load_tl_messages(int(row[4]), mids)
        except Exception:
            logger.exception("restore: load_tl_messages pk=%s", pk)
            tg_msgs = None
        if tg_msgs:
            tl_list = sorted(list(tg_msgs), key=lambda x: getattr(x, "id", 0))
            msg0 = tl_list[0]
            posted_at = getattr(msg0, "date", None) or datetime.now(timezone.utc)
        elif not (
            extras.get("replaced_photo_file_id")
            or extras.get("preview_photo_message_id")
            or extras.get("confirmation_message_id")
        ):
            return

    text = mirror_confirmation_html(
        owner_uid=int(row[1]),
        donor_title=row[5],
        donor_chat_id=int(row[4]),
        posted_at=posted_at,
        scope_type=str(row[2]),
        scope_id=int(row[3]),
        is_from_news_api=is_news,
        source_name=(extras or {}).get("news_source_name"),
        source_url=(extras or {}).get("news_article_url"),
        news_kind=(extras or {}).get("news_source_kind"),
        is_partial=bool((extras or {}).get("news_is_partial")),
        original_message_id=None if is_news else _pending_first_message_id(row),
    )
    has_any, has_photo_single, is_grp, pm = _mirror_pending_media_flags(
        extras, tl_msgs_hint=tl_list
    )
    me = await bot.get_me()
    bot_uname = (me.username or "").strip().lstrip("@") or None
    kb = get_mirror_pending_ui_keyboard(
        pk,
        has_any_media=has_any,
        has_photo_single=has_photo_single,
        photo_message_id=pm,
        is_media_group=is_grp,
        bot_username=bot_uname,
        has_spoiler=bool(extras.get("has_spoiler")),
        is_from_news_api=is_news,
    )

    old_cmid = extras.get("confirmation_message_id")
    # Prefer in-place edit of the sticky confirmation message.
    if old_cmid:
        try:
            await bot.edit_message_text(
                chat_id=dest_gid,
                message_id=int(old_cmid),
                text=text,
                parse_mode="HTML",
                reply_markup=kb,
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
            return
        except TelegramBadRequest as e:
            err = str(e).lower()
            if "message is not modified" in err:
                try:
                    await bot.edit_message_reply_markup(
                        chat_id=dest_gid,
                        message_id=int(old_cmid),
                        reply_markup=kb,
                    )
                    return
                except TelegramBadRequest:
                    pass
            # Message gone / not text — fall through to resend once.
            logger.debug("restore: in-place edit failed pk=%s: %s", pk, e)

    # Fallback: one new confirmation under the preview photo (only if old mid is dead).
    if pm:
        try:
            if old_cmid:
                try:
                    await bot.delete_message(
                        chat_id=dest_gid, message_id=int(old_cmid)
                    )
                except TelegramBadRequest:
                    pass
            ui = await bot.send_message(
                chat_id=dest_gid,
                text=text,
                parse_mode="HTML",
                reply_markup=kb,
                reply_to_message_id=int(pm),
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
            merge_copy_mirror_pending_extras(
                pk, {"confirmation_message_id": int(ui.message_id)}
            )
            return
        except Exception:
            logger.exception("restore: resend under photo pk=%s", pk)

    await mirror_refresh_ui_kb(
        dest_gid,
        pk=pk,
        extras=get_copy_mirror_pending_extras(pk),
        tl_msgs_hint=tl_list,
        text_override=text,
    )


async def mirror_update_approve_preview(
    bot: Bot,
    pk: int,
    html_text: str,
    *,
    restore_keyboard: bool = True,
) -> bool:
    """Update approve-chat preview (caption or text) in place; optionally refresh sticky KB."""
    from utils.copy_utils.copy_mirror_bot_delivery import (
        TELEGRAM_CAPTION_HTML_MAX,
        TELEGRAM_MESSAGE_HTML_MAX,
        fit_telegram_html,
    )
    from utils.copy_utils.external_news_deliver import fit_news_caption

    row = get_copy_mirror_pending_publish(pk)
    if not row:
        return False
    extras = get_copy_mirror_pending_extras(pk) or {}
    dest = int(row[7])
    full = (html_text or "").strip()
    photo_mid = extras.get("preview_photo_message_id")
    preview_ids = extras.get("preview_message_ids") or []
    from utils.rich_message import caption_needs_rich
    from utils.telegram_rich_send import edit_rich_media_post

    rich_refs = extras.get("preview_rich_media") or []
    rich_mid = photo_mid or (preview_ids[0] if preview_ids else None)
    use_rich = bool(extras.get("preview_rich") and rich_refs and rich_mid)
    if use_rich or (
        rich_refs
        and rich_mid
        and caption_needs_rich(full, has_media=True)
    ):
        caption = full
    else:
        caption = fit_news_caption(full) if photo_mid else fit_telegram_html(
            full, TELEGRAM_MESSAGE_HTML_MAX
        )

    updated = False
    try:
        if use_rich or (
            rich_refs and rich_mid and caption_needs_rich(full, has_media=True)
        ):
            updated = await edit_rich_media_post(
                bot,
                dest,
                int(rich_mid),
                text_html=full,
                media_refs=list(rich_refs),
            )
        elif photo_mid:
            try:
                await bot.edit_message_caption(
                    chat_id=dest,
                    message_id=int(photo_mid),
                    caption=caption or None,
                    parse_mode="HTML",
                )
                updated = True
            except TelegramBadRequest:
                plain = re.sub(r"<[^>]+>", "", caption or "")
                plain = fit_telegram_html(html_lib.escape(plain), TELEGRAM_CAPTION_HTML_MAX)
                await bot.edit_message_caption(
                    chat_id=dest,
                    message_id=int(photo_mid),
                    caption=plain or None,
                )
                updated = True
        elif preview_ids:
            await bot.edit_message_text(
                chat_id=dest,
                message_id=int(preview_ids[0]),
                text=caption or "·",
                parse_mode="HTML",
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
            updated = True
    except Exception:
        logger.exception("mirror_update_approve_preview failed pk=%s", pk)
        updated = False

    if restore_keyboard and str(row[8]) == "pending":
        try:
            await mirror_restore_group_confirmation(bot, pk)
        except Exception:
            logger.exception("mirror_update_approve_preview restore pk=%s", pk)
    return updated


async def mirror_apply_approve_url_markup(bot: Bot, pk: int) -> None:
    """Показати URL-кнопки на превʼю в чаті апруву, зі збереженим кольором."""
    row = get_copy_mirror_pending_publish(pk)
    if not row:
        return
    extras = get_copy_mirror_pending_extras(pk) or {}
    dest = int(row[7])
    from utils.post_utils import load_url_buttons_markup

    markup = load_url_buttons_markup(extras.get("url_buttons"))
    preview_ids = [
        int(x) for x in (extras.get("preview_message_ids") or []) if str(x).lstrip("-").isdigit()
    ]
    photo_mid = extras.get("preview_photo_message_id")
    target_mid = int(photo_mid) if photo_mid else (preview_ids[0] if preview_ids else None)
    is_album = bool(extras.get("is_media_group_preview")) or len(preview_ids) > 1
    old_bar = extras.get("preview_url_buttons_message_id")

    async def _drop_bar() -> None:
        if not old_bar:
            return
        try:
            await bot.delete_message(dest, int(old_bar))
        except Exception:
            pass
        merge_copy_mirror_pending_extras(pk, {"preview_url_buttons_message_id": None})

    if not markup:
        if target_mid and not is_album:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=dest, message_id=int(target_mid), reply_markup=None
                )
            except Exception:
                pass
        await _drop_bar()
        return

    if not is_album and target_mid:
        try:
            await bot.edit_message_reply_markup(
                chat_id=dest, message_id=int(target_mid), reply_markup=markup
            )
            await _drop_bar()
            return
        except TelegramBadRequest:
            pass

    if old_bar:
        try:
            await bot.edit_message_reply_markup(
                chat_id=dest, message_id=int(old_bar), reply_markup=markup
            )
            return
        except TelegramBadRequest:
            await _drop_bar()
    try:
        sent = await bot.send_message(
            dest,
            "🔗 Кнопки:",
            reply_markup=markup,
            reply_to_message_id=int(target_mid) if target_mid else None,
        )
        merge_copy_mirror_pending_extras(
            pk, {"preview_url_buttons_message_id": int(sent.message_id)}
        )
    except Exception:
        logger.exception("approve url markup failed pk=%s", pk)


async def mirror_sync_editor_draft_to_approve(
    bot: Bot,
    pk: int,
    post_data: dict,
) -> None:
    """Push editor draft text/media flags into pending extras + approve preview."""
    text = str((post_data or {}).get("text") or "")
    media = list((post_data or {}).get("media_files") or [])
    settings = (post_data or {}).get("settings") or {}
    patch: dict = {"replaced_text_html": text}
    extras = get_copy_mirror_pending_extras(pk) or {}
    if extras_is_news_api(extras):
        patch["news_text"] = text
    if media and media[0].get("type") == "photo" and media[0].get("file_id"):
        patch["replaced_photo_file_id"] = str(media[0]["file_id"])
        patch["strip_media"] = False
    elif not media:
        patch["strip_media"] = True
    if "has_spoiler" in settings:
        patch["has_spoiler"] = bool(settings.get("has_spoiler"))
    from utils.post_utils import (
        serialize_url_buttons,
        styled_url_buttons_from_post_data,
    )

    styled_buttons = styled_url_buttons_from_post_data(post_data)
    patch["url_buttons"] = serialize_url_buttons(styled_buttons) or []
    merge_copy_mirror_pending_extras(pk, patch)
    # Keep status editing — only refresh preview body, not full approve KB.
    row = get_copy_mirror_pending_publish(pk)
    if row and str(row[8]) in ("pending", "editing"):
        await mirror_update_approve_preview(
            bot, pk, text, restore_keyboard=(str(row[8]) == "pending")
        )
        await mirror_apply_approve_url_markup(bot, pk)


async def short_summary_uk_async(plain: str) -> str:
    p = plain.strip()
    if not p:
        return ""
    if len(p) <= 240:
        return p
    try:
        from utils.copy_utils.ai import Ai

        a = Ai()
        return (
            (
                await a.async_get_response(
                    f"Коротко українською до 240 символів: {p[:2800]}",
                    "Лише вижимка без вступних слів.",
                )
                or ""
            ).strip()
        )[:480]
    except Exception:
        logger.exception("mirror AI summary")
        return p[:240]


def search_blob(summary: str) -> str:
    from database_functions.image_library_db import build_search_blob

    return build_search_blob(summary)


async def store_mirror_ai_media(
    *,
    uid: int,
    pk: int,
    tg_msg: types.Message | None = None,
    caption_plain_hint: str,
    source_key: str,
    file_id: str | None = None,
    file_unique_id: str | None = None,
    description: str | None = None,
) -> None:
    """Save photo into shared image library (+ legacy mirror table)."""
    from utils.image_library import photo_ids_from_message, save_photo_file

    fid = file_id
    unique = file_unique_id
    if tg_msg is not None and not fid:
        fid, unique = photo_ids_from_message(tg_msg)
    if not fid:
        return

    hint = (caption_plain_hint or "").strip()
    summary = (description or "").strip()
    if not summary:
        summary = await short_summary_uk_async(hint)
    blob = search_blob(f"{summary} {hint}")

    save_photo_file(
        file_id=fid,
        file_unique_id=unique,
        description=summary or hint[:400],
        user_id=uid,
        source=source_key,
        query_text=hint[:400] or None,
    )
    try:
        insert_copy_mirror_ai_image(
            user_id=uid,
            pending_publish_id=pk,
            telegram_file_id=fid,
            telegram_file_unique_id=unique,
            summary_text=summary or hint[:400],
            search_blob=blob,
            source=source_key,
        )
    except Exception:
        logger.exception("legacy insert_copy_mirror_ai_image")


async def mirror_refresh_ui_kb(
    dest_gid: int,
    *,
    pk: int,
    extras: dict | None,
    tl_msgs_hint: Iterable | None = None,
    text_override: str | None = None,
) -> None:
    extras = extras or get_copy_mirror_pending_extras(pk)
    cmid = extras.get("confirmation_message_id")
    if not cmid:
        return

    tl_list = tl_msgs_hint
    if tl_list is None and not extras_is_news_api(extras):
        row = get_copy_mirror_pending_publish(pk)
        if row:
            mids = [int(x) for x in json.loads(row[6] or "[]")]
            try:
                loaded = await load_tl_messages(int(row[4]), mids)
            except Exception:
                loaded = None
            if loaded:
                tl_list = loaded
            elif not (
                extras.get("replaced_photo_file_id")
                or extras.get("preview_photo_message_id")
            ):
                return

    has_any, has_photo_single, is_grp, pm = _mirror_pending_media_flags(
        extras, tl_msgs_hint=tl_list
    )

    me = await bot.get_me()
    bot_uname = (me.username or "").strip().lstrip("@") or None
    kb = get_mirror_pending_ui_keyboard(
        pk,
        has_any_media=has_any,
        has_photo_single=has_photo_single,
        photo_message_id=pm,
        is_media_group=is_grp,
        bot_username=bot_uname,
        has_spoiler=bool(extras.get("has_spoiler")),
        is_from_news_api=extras_is_news_api(extras),
    )
    try:
        if text_override is not None:
            await bot.edit_message_text(
                chat_id=int(dest_gid),
                message_id=int(cmid),
                text=text_override,
                parse_mode="HTML",
                reply_markup=kb,
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
        else:
            await bot.edit_message_reply_markup(
                chat_id=int(dest_gid), message_id=int(cmid), reply_markup=kb
            )
    except TelegramBadRequest:
        # Старе confirmation могло зникнути — пересоздамо під фото (як Reposter)
        if pm:
            try:
                ui = await bot.send_message(
                    chat_id=int(dest_gid),
                    text=text_override
                    or "Підтвердіть публікацію у вибрані канали SkyPost або оберіть іншу дію.",
                    parse_mode="HTML",
                    reply_markup=kb,
                    reply_to_message_id=int(pm),
                    link_preview_options=LINK_PREVIEW_DISABLED,
                )
                merge_copy_mirror_pending_extras(
                    pk, {"confirmation_message_id": int(ui.message_id)}
                )
            except Exception:
                logger.exception("refresh: resend under photo pk=%s", pk)


def _published_dests_from_extras(extras: dict | None) -> list[dict]:
    raw = (extras or {}).get("published_destinations") or []
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if isinstance(item, dict) and item.get("channel_id") is not None:
            out.append(item)
    return out


def _abort_publish_status(pk: int) -> str:
    """Unlock after mid-flight failure. Never pending if any channel already posted."""
    extras = get_copy_mirror_pending_extras(pk) or {}
    published = _published_dests_from_extras(extras)
    republish_force = bool(extras.get("republish_force"))
    if republish_force:
        merge_copy_mirror_pending_extras(pk, {"republish_force": False})
    if published:
        status = "published" if republish_force else "partial_failed"
        set_copy_mirror_pending_publish_status(pk, status)
        return status
    set_copy_mirror_pending_publish_status(pk, "pending")
    return "pending"


async def _show_published_manage_ui(
    *,
    bot: Bot,
    pk: int,
    dest_group_id: int,
    scope_type: str,
    scope_id: int,
    failed: list[int] | None = None,
    published: list[dict] | None = None,
    aux_message: types.Message | None = None,
) -> None:
    extras = get_copy_mirror_pending_extras(pk) or {}
    if published is None:
        published = _published_dests_from_extras(extras)
    if failed is None:
        raw_failed = extras.get("failed_channel_ids") or []
        failed = []
        for x in raw_failed if isinstance(raw_failed, list) else []:
            try:
                failed.append(int(x))
            except (TypeError, ValueError):
                continue

    from keyboards.client_keyboards.copy_mirror_keyboards import (
        get_mirror_published_manage_keyboard,
    )
    from utils.copy_utils.mirror_published_manage import mirror_published_summary_html

    summary = mirror_published_summary_html(
        failed=failed,
        published=published,
        scope_type=scope_type,
        scope_id=scope_id,
    )
    manage_kb = (
        get_mirror_published_manage_keyboard(
            pk, published, failed_channel_ids=failed
        )
        if published or failed
        else None
    )
    cmid = extras.get("confirmation_message_id")
    if cmid:
        try:
            await bot.edit_message_text(
                chat_id=dest_group_id,
                message_id=int(cmid),
                text=summary,
                parse_mode="HTML",
                reply_markup=manage_kb,
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
        except TelegramBadRequest:
            pass
    if aux_message and cmid and int(aux_message.message_id) != int(cmid):
        try:
            await bot.delete_message(dest_group_id, aux_message.message_id)
        except TelegramBadRequest:
            pass


async def _soft_fail_and_restore(
    *,
    bot: Bot,
    pk: int,
    note: str | None = None,
    scope_type: str | None = None,
    scope_id: int | None = None,
) -> None:
    aborted = _abort_publish_status(pk)
    row = get_copy_mirror_pending_publish(pk)
    if aborted == "partial_failed" and row:
        await _show_published_manage_ui(
            bot=bot,
            pk=pk,
            dest_group_id=int(row[7]),
            scope_type=scope_type or str(row[2]),
            scope_id=int(scope_id if scope_id is not None else row[3]),
        )
        return
    try:
        await mirror_restore_group_confirmation(bot, pk)
    except Exception:
        logger.exception("soft-fail restore pk=%s", pk)
        if note:
            extras = get_copy_mirror_pending_extras(pk) or {}
            cmid = extras.get("confirmation_message_id")
            if row and cmid:
                try:
                    await bot.edit_message_text(
                        chat_id=int(row[7]),
                        message_id=int(cmid),
                        text=note,
                        parse_mode="HTML",
                    )
                except TelegramBadRequest:
                    pass


async def mirror_do_publish(callback: types.CallbackQuery, pk: int) -> None:
    row = get_copy_mirror_pending_publish(pk)
    st0 = str(row[8]) if row else ""
    extras_gate = get_copy_mirror_pending_extras(pk) if row else {}
    republish_ok = st0 in ("published", "partial_failed") and bool(
        (extras_gate or {}).get("republish_force")
    )
    if not row or (st0 not in ("pending", "partial_failed") and not republish_ok):
        await callback.answer("Запис недійсний.", show_alert=True)
        return
    dest_group_id = int(row[7])
    if int(callback.message.chat.id) != dest_group_id:
        await callback.answer("Неправильний чат.", show_alert=True)
        return

    # Kill Telegram spinner before network/billing (feels instant).
    try:
        await callback.answer("Публікую…")
    except Exception:
        pass

    if not await group_admin_guard_user(callback.from_user.id if callback.from_user else 0, dest_group_id):
        try:
            await callback.message.answer("⚠️ Потрібні права адміністратора.")
        except Exception:
            pass
        return

    extras = extras_gate or get_copy_mirror_pending_extras(pk)
    owner_uid = int(row[1])
    from database_functions.billing_db import denial

    deny_reason = denial(owner_uid, "posting")
    if deny_reason:
        if extras.get("republish_force"):
            merge_copy_mirror_pending_extras(pk, {"republish_force": False})
        try:
            await callback.message.answer(f"⚠️ {deny_reason}")
        except Exception:
            pass
        return

    if not claim_copy_mirror_pending_publish(pk, from_status=st0):
        try:
            await callback.message.answer("⚠️ Вже публікується або оброблено.")
        except Exception:
            pass
        return

    scope_type = str(row[2])
    scope_id = int(row[3])
    donor_chat_id = int(row[4])
    cmid_early = extras.get("confirmation_message_id")

    try:
        await _mirror_do_publish_body(
            callback=callback,
            pk=pk,
            row=row,
            extras=extras,
            owner_uid=owner_uid,
            dest_group_id=dest_group_id,
            scope_type=scope_type,
            scope_id=scope_id,
            donor_chat_id=donor_chat_id,
            cmid_early=cmid_early,
        )
    except Exception:
        logger.exception("mirror_do_publish failed pk=%s", pk)
        # Never downgrade published/partial_failed → pending (would allow duplicate posts).
        row_fail = get_copy_mirror_pending_publish(pk)
        st = str(row_fail[8]) if row_fail else ""
        if st == "publishing":
            aborted = _abort_publish_status(pk)
            try:
                if aborted == "partial_failed":
                    await _show_published_manage_ui(
                        bot=bot,
                        pk=pk,
                        dest_group_id=dest_group_id,
                        scope_type=scope_type,
                        scope_id=scope_id,
                        aux_message=callback.message,
                    )
                else:
                    await mirror_restore_group_confirmation(bot, pk)
            except Exception:
                logger.exception("restore after publish fail pk=%s", pk)
                if cmid_early:
                    try:
                        await bot.edit_message_text(
                            chat_id=dest_group_id,
                            message_id=int(cmid_early),
                            text="⚠️ Помилка публікації. Спробуйте ще раз.",
                            parse_mode="HTML",
                        )
                    except TelegramBadRequest:
                        pass
        else:
            logger.warning(
                "mirror_do_publish error after terminal status=%s pk=%s — refresh UI",
                st,
                pk,
            )
            try:
                await _show_published_manage_ui(
                    bot=bot,
                    pk=pk,
                    dest_group_id=dest_group_id,
                    scope_type=scope_type,
                    scope_id=scope_id,
                    aux_message=callback.message,
                )
            except Exception:
                logger.exception("terminal UI recovery pk=%s", pk)
    finally:
        # Stuck "publishing" only (crash mid-flight before terminal status).
        row_after = get_copy_mirror_pending_publish(pk)
        if row_after and str(row_after[8]) == "publishing":
            aborted = _abort_publish_status(pk)
            logger.error(
                "mirror_do_publish left pk=%s in publishing; aborted→%s",
                pk,
                aborted,
            )


async def _mirror_do_publish_body(
    *,
    callback: types.CallbackQuery,
    pk: int,
    row,
    extras: dict,
    owner_uid: int,
    dest_group_id: int,
    scope_type: str,
    scope_id: int,
    donor_chat_id: int,
    cmid_early,
) -> None:
    if cmid_early:
        try:
            await bot.edit_message_text(
                chat_id=dest_group_id,
                message_id=int(cmid_early),
                text="⏳ <b>Публікую…</b>",
                parse_mode="HTML",
                reply_markup=None,
            )
        except TelegramBadRequest:
            pass

    mids = json.loads(row[6] or "[]")
    mids = sorted(int(x) for x in mids)
    targets = merge_mirror_targets(owner_uid, scope_type, scope_id, extras)
    republish_force = bool(extras.get("republish_force"))
    already_ok: set[int] = set()
    if not republish_force:
        for x in extras.get("published_at_targets") or []:
            try:
                already_ok.add(int(x))
            except (TypeError, ValueError):
                continue
    prior_published = _published_dests_from_extras(extras)
    # Retry path: only channels that have not succeeded yet.
    retry_failed_raw = extras.get("failed_channel_ids") or []
    retry_failed: set[int] = set()
    for x in retry_failed_raw if isinstance(retry_failed_raw, list) else []:
        try:
            retry_failed.add(int(x))
        except (TypeError, ValueError):
            continue
    if retry_failed and not republish_force:
        targets = [
            c for c in targets if int(c) in retry_failed and int(c) not in already_ok
        ]
    elif already_ok:
        targets = [c for c in targets if int(c) not in already_ok]

    if not targets:
        if prior_published:
            set_copy_mirror_pending_publish_status(pk, "published")
            await _show_published_manage_ui(
                bot=bot,
                pk=pk,
                dest_group_id=dest_group_id,
                scope_type=scope_type,
                scope_id=scope_id,
                failed=[],
                published=prior_published,
                aux_message=callback.message,
            )
            return
        await _soft_fail_and_restore(
            bot=bot,
            pk=pk,
            note="⚠️ Немає цільових каналів.",
            scope_type=scope_type,
            scope_id=scope_id,
        )
        return

    strip_media = bool(extras.get("strip_media"))
    replaced_photo_file_id = extras.get("replaced_photo_file_id")
    if replaced_photo_file_id is not None:
        replaced_photo_file_id = str(replaced_photo_file_id)

    replaced_text_html = extras.get("replaced_text_html")
    if replaced_text_html is not None:
        replaced_text_html = str(replaced_text_html)
    cached_tl_msgs = None
    replaced_text_html, cached_tl_msgs = await mirror_maybe_auto_ai_rewrite(
        pk=pk,
        owner_uid=owner_uid,
        scope_type=scope_type,
        scope_id=scope_id,
        donor_chat_id=donor_chat_id,
        mids=mids,
        extras=extras,
        replaced_text_html=replaced_text_html,
        cached_tl_msgs=cached_tl_msgs,
    )

    url_markup = None
    raw_url = extras.get("url_buttons")
    if raw_url:
        try:
            from utils.post_utils import load_url_buttons_markup

            url_markup = load_url_buttons_markup(raw_url)
        except Exception:
            logger.exception("url_buttons deserialize pk=%s", pk)

    from utils.reply_utils import resolve_reply_to_message_id

    reply_mid_global = resolve_reply_to_message_id(None, extras=extras)

    template_key = extras.get("template_key")
    if isinstance(template_key, str):
        template_key = template_key.strip().lower() or None
    else:
        template_key = None

    async def _photo_for_channel(channel_id: int) -> str | None:
        if template_key:
            try:
                from database_functions.templates_db import get_template

                tpl = get_template(int(channel_id), template_key)
                if tpl and tpl.get("media_file_id"):
                    return str(tpl["media_file_id"])
            except Exception:
                logger.exception("template lookup ch=%s", channel_id)
        return replaced_photo_file_id

    publish_extras = dict(extras)
    publish_extras["_pending_pk"] = int(pk)
    publish_extras["_blacklist_scope_type"] = scope_type
    publish_extras["_blacklist_scope_id"] = scope_id
    publish_extras["_donor_channel_id"] = int(donor_chat_id)

    # Per-channel photo/reply maps — паралельний prefetch
    target_ids = [int(c) for c in targets]
    photo_list = await asyncio.gather(*[_photo_for_channel(cid) for cid in target_ids])
    photo_by_channel: dict[int, str | None] = {
        cid: fid for cid, fid in zip(target_ids, photo_list)
    }
    reply_by_channel: dict[int, int | None] = {
        cid: (
            resolve_reply_to_message_id(None, target_chat_id=cid, extras=extras)
            or reply_mid_global
        )
        for cid in target_ids
    }

    failed: list[int] = []
    published: list[dict] = list(prior_published)

    if extras_is_news_api(extras):
        photo_bytes, photo_fid = await resolve_news_photo_bytes(bot, extras)
        if replaced_photo_file_id:
            photo_fid = replaced_photo_file_id
        news_html = str(
            replaced_text_html or extras.get("news_text") or ""
        )
        # Якщо канал без template — падаємо назад на спільний photo_fid
        for cid, fid in list(photo_by_channel.items()):
            if not fid:
                photo_by_channel[cid] = photo_fid
        failed, newly = await publish_news_api_to_targets(
            bot,
            owner_user_id=owner_uid,
            target_channel_ids=target_ids,
            news_text_html=news_html,
            strip_media=strip_media,
            photo_file_id=photo_fid,
            photo_bytes=photo_bytes,
            photo_by_channel=photo_by_channel,
            reply_markup=url_markup,
            reply_to_message_id=reply_mid_global,
            reply_to_by_channel=reply_by_channel,
            extras=publish_extras,
        )
        published.extend(newly or [])
    else:
        msgs = cached_tl_msgs or await load_tl_messages(donor_chat_id, mids)
        if not msgs:
            await _soft_fail_and_restore(
                bot=bot,
                pk=pk,
                note="⚠️ Не вдалося прочитати джерело.",
                scope_type=scope_type,
                scope_id=scope_id,
            )
            return

        tl_client = await get_telethon_client()
        if not tl_client:
            await _soft_fail_and_restore(
                bot=bot,
                pk=pk,
                note="⚠️ Сервіс публікації недоступний (Telethon).",
                scope_type=scope_type,
                scope_id=scope_id,
            )
            return

        failed, newly = await publish_mirror_messages_to_targets(
            bot,
            tl_client,
            owner_user_id=owner_uid,
            msgs=msgs,
            target_channel_ids=target_ids,
            strip_media=strip_media,
            upload_chat_id=owner_uid,
            replaced_photo_file_id=replaced_photo_file_id,
            replaced_photo_by_channel=photo_by_channel,
            replaced_text_html=replaced_text_html,
            reply_markup_override=url_markup,
            reply_to_message_id=reply_mid_global,
            reply_to_by_channel=reply_by_channel,
            extras=publish_extras,
        )
        published.extend(newly or [])

    # Deduplicate destinations by channel_id (keep latest), unless republishing
    # another copy — then keep older message ids so delete/edit still reach them.
    if not republish_force:
        by_ch: dict[int, dict] = {}
        for d in published:
            try:
                by_ch[int(d["channel_id"])] = d
            except (KeyError, TypeError, ValueError):
                continue
        published = list(by_ch.values())

    if failed:
        set_copy_mirror_pending_publish_status(pk, "partial_failed")
    else:
        set_copy_mirror_pending_publish_status(pk, "published")

    merge_copy_mirror_pending_extras(
        pk,
        {
            "extra_channel_ids": [],
            "cross_pick_keys": [],
            "strip_media": False,
            "published_destinations": published,
            "published_at_targets": [int(d["channel_id"]) for d in published],
            "failed_channel_ids": [int(x) for x in failed],
            "republish_force": False,
        },
    )
    extras_after = get_copy_mirror_pending_extras(pk)
    await mirror_delete_group_preview_messages(bot, dest_group_id, extras_after)
    await _show_published_manage_ui(
        bot=bot,
        pk=pk,
        dest_group_id=dest_group_id,
        scope_type=scope_type,
        scope_id=scope_id,
        failed=failed,
        published=published,
        aux_message=callback.message,
    )


async def mirror_build_schedule_payload(
    tl,
    msgs: list,
    *,
    strip_media: bool,
    owner_uid: int,
    channel_id: int,
    replaced_photo_file_id: str | None = None,
    replaced_text_html: str | None = None,
    extras: dict | None = None,
    format_channel: bool = True,
) -> dict:
    from utils.copy_utils.mirror_publish_delivery import mirror_strip_merge_captions
    from utils.post_utils import url_buttons_to_storage
    from utils.reply_utils import reply_settings_from_extras

    extras = extras or {}
    settings: dict = {}
    if extras.get("has_spoiler"):
        settings["has_spoiler"] = True
    if isinstance(extras.get("watermark_override"), dict):
        settings["watermark_override"] = extras["watermark_override"]
    reply_cfg = reply_settings_from_extras(extras)
    if reply_cfg:
        settings["reply_to"] = reply_cfg
    url_buttons = url_buttons_to_storage(extras.get("url_buttons"))

    tl_sorted = sorted(msgs or [], key=lambda z: getattr(z, "id", 0))
    if replaced_text_html is not None and str(replaced_text_html).strip():
        base_cap = str(replaced_text_html).strip()
        album_extras: list[str] = []
    else:
        base_cap = caption_html(tl_sorted[0]) if tl_sorted else ""
        album_extras = [
            caption_html(m)
            for m in tl_sorted[1:]
            if (getattr(m, "message", "") or getattr(m, "raw_text", ""))
        ]

    if format_channel:
        # Форматуємо зараз (watermark нижче вже per-channel) —
        # scheduler не повинен форматувати вдруге
        cap0 = mirror_caption_for_target(
            base_cap,
            channel_id,
            owner_uid,
            extra_htmls=album_extras,
            extras=extras,
        )
        settings["skip_channel_format"] = True
    else:
        # Лише strip — емодзі/підпис на publish per-channel (редактор create-post)
        cap0 = mirror_strip_merge_captions(
            base_cap,
            channel_id,
            owner_uid,
            extra_htmls=album_extras,
            extras=extras,
        )
    if strip_media or not tl_sorted:
        return {
            "text": cap0,
            "media_files": [],
            "url_buttons": url_buttons,
            "settings": settings,
        }

    if replaced_photo_file_id:
        return {
            "text": cap0,
            "media_files": [
                {
                    "type": "photo",
                    "file_id": str(replaced_photo_file_id),
                    "caption": cap0,
                }
            ],
            "url_buttons": url_buttons,
            "settings": settings,
        }

    media_files = []
    for i, m in enumerate(tl_sorted):
        if getattr(m, "photo", None):
            raw, _ = await download_bytes(tl, m)
            wb = await mirror_try_watermark_photo_bytes(
                owner_uid, channel_id, raw, extras=extras
            )
            fid = await mirror_file_id_for_photo_bytes(
                bot, owner_uid, wb or raw, filename=f"p{i}.jpg"
            )
            if not fid:
                continue
            media_files.append(
                {
                    "type": "photo",
                    "file_id": fid,
                    "caption": cap0 if i == 0 else "",
                }
            )
        elif getattr(m, "video", None):
            from utils.copy_utils.mirror_publish_delivery import (
                mirror_try_watermark_video_bytes,
            )

            raw, fn = await download_bytes(tl, m)
            if not str(fn).lower().endswith((".mp4", ".mov", ".mkv", ".webm")):
                fn = "clip.mp4"
            wb = await mirror_try_watermark_video_bytes(
                owner_uid, channel_id, raw, extras=extras
            )
            out = wb or raw
            try:
                msg = await bot.send_video(
                    chat_id=owner_uid,
                    video=BufferedInputFile(out, filename=fn[-64:] or "video.mp4"),
                )
                fid = msg.video.file_id if msg.video else None
                try:
                    await bot.delete_message(owner_uid, msg.message_id)
                except Exception:
                    pass
            except Exception:
                fid = None
            if not fid:
                continue
            media_files.append(
                {
                    "type": "video",
                    "file_id": fid,
                    "caption": cap0 if i == 0 else "",
                }
            )
        elif i == 0:
            continue

    return {
        "text": cap0,
        "media_files": media_files,
        "url_buttons": url_buttons,
        "settings": settings,
    }


def mirror_resolve_cross_pick_keys(owner_uid: int, keys: list[str]) -> list[int]:
    ids: list[int] = []
    seen: set[int] = set()
    for k in keys:
        try:
            _fid, cid = k.split("_", 1)
            cid_i = int(cid)
        except ValueError:
            continue
        if cid_i not in seen:
            seen.add(cid_i)
            ids.append(cid_i)
    owned = {int(r[1]) for r in get_all_channels(user_id=owner_uid, only_active=True)}
    return [i for i in ids if i in owned]


async def mirror_merge_cross_pick_into_extras(callback: types.CallbackQuery, pk: int) -> bool:
    row = get_copy_mirror_pending_publish(pk)
    if not row:
        await callback.answer()
        return False
    if int(callback.message.chat.id) != int(row[7]):
        await callback.answer()
        return False
    uid = callback.from_user.id if callback.from_user else 0
    if not await group_admin_guard_user(uid, int(row[7])):
        await callback.answer("Немає прав.", show_alert=True)
        return False
    extras = get_copy_mirror_pending_extras(pk)
    keys = extras.get("cross_pick_keys") or []
    extra_ids = mirror_resolve_cross_pick_keys(int(row[1]), list(keys))
    merge_copy_mirror_pending_extras(pk, {"extra_channel_ids": extra_ids})
    return True


async def mirror_ai_news_context(row: tuple) -> str:
    extras = get_copy_mirror_pending_extras(int(row[0]))
    if extras_is_news_api(extras):
        from utils.copy_utils.external_news_deliver import strip_news_source_footer

        return mirror_plain_text_from_caption_html(
            strip_news_source_footer(str(extras.get("news_text") or ""))
        )
    mids = sorted(int(x) for x in json.loads(row[6] or "[]"))
    tl_msgs = await load_tl_messages(int(row[4]), mids)
    if not tl_msgs:
        return ""
    parts = [
        mirror_plain_text_from_caption_html(caption_html(m))
        for m in sorted(tl_msgs, key=lambda z: getattr(z, "id", 0))
    ]
    return " ".join(p for p in parts if p).strip()


async def mirror_ai_store_generated(
    *,
    owner_uid: int,
    pk: int,
    img_bytes: bytes | None = None,
    caption_plain: str,
    source: str,
    file_id: str | None = None,
    file_unique_id: str | None = None,
    description: str | None = None,
) -> None:
    """Persist generated/searched photo to the library.

    Prefer existing Telegram file_id (no re-upload). Fallback: upload privately once.
    """
    try:
        if file_id:
            await store_mirror_ai_media(
                uid=owner_uid,
                pk=pk,
                caption_plain_hint=caption_plain,
                source_key=source,
                file_id=file_id,
                file_unique_id=file_unique_id,
                description=description,
            )
            return
        if not img_bytes:
            return
        msg_st = await bot.send_photo(
            owner_uid,
            photo=BufferedInputFile(img_bytes, filename="ai_gen.png"),
        )
        await store_mirror_ai_media(
            uid=owner_uid,
            pk=pk,
            tg_msg=msg_st,
            caption_plain_hint=caption_plain,
            source_key=source,
            description=description,
        )
        await bot.delete_message(owner_uid, msg_st.message_id)
    except Exception:
        logger.exception("mirror_ai_store_generated")


async def mirror_try_handle_schedule_time_message(
    message: types.Message,
    state: FSMContext,
    *,
    hours: int,
    minutes: int,
    date_str: str,
) -> bool:
    """Якщо в state є mirror-планування — обробити ввід часу; інакше повернути False."""
    data = await state.get_data()
    mirror_pk = data.get("mirror_schedule_pk")
    owner_uid_mirror = data.get("mirror_schedule_owner_uid")
    if not mirror_pk or not owner_uid_mirror:
        return False

    row = get_copy_mirror_pending_publish(int(mirror_pk))
    if not row or str(row[8]) != "pending":
        await state.clear()
        await message.answer("❌ Запис копії вже недійсний.")
        return True
    if int(message.chat.id) != int(row[7]):
        await message.answer("❌ Планування потрібно завершувати в групі отримувача.")
        return True
    if not await group_admin_guard_user(message.from_user.id, int(row[7])):
        await message.answer("❌ Потрібні права адміністратора.")
        return True

    tz_name = get_user_timezone(int(owner_uid_mirror))
    zi = ZoneInfo(tz_name)
    schedule_local = datetime.strptime(
        f"{date_str} {hours:02d}:{minutes:02d}", "%Y-%m-%d %H:%M"
    ).replace(tzinfo=zi)
    now_local = datetime.now(zi)
    if schedule_local <= now_local:
        await message.answer(
            "❌ <b>Помилка!</b>\n\n"
            "Час публікації має бути в майбутньому "
            f"(за вашим поясом: {user_timezone_label(int(owner_uid_mirror))}).\n"
            "Введіть інший час:",
            parse_mode="HTML",
        )
        return True

    schedule_datetime_naive = schedule_local.replace(tzinfo=None)
    await state.update_data(
        schedule_datetime=schedule_datetime_naive.strftime("%Y-%m-%d %H:%M:%S")
    )

    extras = get_copy_mirror_pending_extras(int(mirror_pk))
    targets = merge_mirror_targets(int(row[1]), str(row[2]), int(row[3]), extras)
    if not targets:
        await message.answer("Немає цільових каналів.")
        return True

    owner_id = int(row[1])
    ch_lines: list[str] = []
    for channel_id in targets[:5]:
        ch_row = get_channel_by_id(channel_id, owner_id)
        ch_lines.append(f"• {channel_title_html_link(ch_row, fallback_chat_id=channel_id)}")
    channels_text = "\n".join(ch_lines) if ch_lines else "• <i>немає каналів</i>"
    if len(targets) > 5:
        channels_text += f"\n• <i>… і ще {len(targets) - 5}</i>"

    time_formatted = schedule_datetime_naive.strftime("%d.%m.%Y о %H:%M")
    tz_note = html_lib.escape(user_timezone_label(int(owner_uid_mirror)), quote=False)

    time_delta = schedule_local - now_local
    hours_until = int(time_delta.total_seconds() // 3600)
    minutes_until = int((time_delta.total_seconds() % 3600) // 60)
    if hours_until > 0:
        time_until_text = f"через {hours_until} год {minutes_until} хв"
    else:
        time_until_text = f"через {minutes_until} хв"

    confirmation_text = f"""{E.calendar} <b>Підтвердження планування</b>

<b>Дата і час публікації:</b>
{time_formatted} ({time_until_text})
{E.clock} <b>Часовий пояс:</b> {tz_note}

<b>Канали для публікації ({len(targets)}):</b>
{channels_text}

<b>Справді запланувати публікацію цього поста?</b>"""

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Так, запланувати", callback_data="confirm_schedule",
                icon_custom_emoji_id=Icon.ok,
            ),
                InlineKeyboardButton(text="Скасувати", callback_data="cancel_schedule", icon_custom_emoji_id=Icon.cancel),
            ]
        ]
    )

    if get_user_confirm_publish_status(int(owner_uid_mirror)):
        pmid = data.get("schedule_prompt_message_id")
        if pmid:
            try:
                await bot.edit_message_text(
                    chat_id=message.chat.id,
                    message_id=int(pmid),
                    text=confirmation_text,
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
            except TelegramBadRequest:
                await message.answer(
                    text=confirmation_text,
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
        else:
            await message.answer(
                text=confirmation_text,
                parse_mode="HTML",
                reply_markup=keyboard,
            )
        try:
            await bot.delete_message(message.chat.id, message.message_id)
        except TelegramBadRequest:
            pass
    else:
        await mirror_finalize_schedule_save(message, state)
    return True


async def mirror_begin_schedule_calendar(
    callback: types.CallbackQuery,
    state: FSMContext,
    *,
    pk: int,
) -> None:
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    if int(callback.message.chat.id) != int(row[7]):
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id if callback.from_user else 0, int(row[7])):
        await callback.answer("Немає прав.", show_alert=True)
        return

    owner_uid = int(row[1])
    await state.clear()
    prompt_mid = int(callback.message.message_id)
    await state.update_data(
        mirror_schedule_pk=pk,
        mirror_schedule_owner_uid=owner_uid,
        schedule_prompt_message_id=prompt_mid,
    )

    tz_hint = user_timezone_label(owner_uid)
    cal_text = (
        f"{E.calendar} <b>Планування публікації</b>\n\n"
        "Оберіть дату публікації.\n\n"
        f"{E.clock} <b>Час у календарі та для поста</b> — за вашим поясом: {tz_hint}\n"
        "<i>Змінити пояс можна в «Налаштування» → «Часовий пояс».</i>"
    )
    try:
        await callback.message.edit_text(
            text=cal_text,
            parse_mode="HTML",
            reply_markup=get_schedule_calendar_keyboard(
                user_id=owner_uid,
                back_callback_data="mirror_schedule_cancel",
            ),
        )
    except TelegramBadRequest:
        m = await callback.message.answer(
            text=cal_text,
            parse_mode="HTML",
            reply_markup=get_schedule_calendar_keyboard(
                user_id=owner_uid,
                back_callback_data="mirror_schedule_cancel",
            ),
        )
        await state.update_data(schedule_prompt_message_id=int(m.message_id))
    await callback.answer()


async def mirror_finalize_schedule_save(
    event: Union[types.CallbackQuery, types.Message], state: FSMContext
) -> None:
    is_cb = isinstance(event, types.CallbackQuery)
    actor_uid = event.from_user.id if event.from_user else 0
    reply_msg = event.message if is_cb else event

    data = await state.get_data()
    pk = data.get("mirror_schedule_pk")
    owner_uid = data.get("mirror_schedule_owner_uid")
    schedule_datetime_str = data.get("schedule_datetime")

    if not pk or not owner_uid or not schedule_datetime_str:
        if is_cb:
            await event.answer("❌ Помилка планування", show_alert=True)
        else:
            await reply_msg.answer("❌ Помилка планування.")
        return

    row = get_copy_mirror_pending_publish(int(pk))
    if not row or str(row[8]) != "pending":
        await state.clear()
        await reply_msg.answer("❌ Запис копії вже недійсний.")
        return

    dest_group_id = int(row[7])
    chat_id = reply_msg.chat.id if reply_msg.chat else 0
    if int(chat_id) != dest_group_id:
        if is_cb:
            await event.answer("❌ Неправильний чат", show_alert=True)
        else:
            await reply_msg.answer("❌ Планування можна завершити лише в групі отримувача.")
        return

    if not await group_admin_guard_user(actor_uid, dest_group_id):
        if is_cb:
            await event.answer("❌ Потрібні права адміністратора", show_alert=True)
        else:
            await reply_msg.answer("❌ Потрібні права адміністратора.")
        return

    # Claim before building payloads — blocks concurrent publish/reject.
    if not claim_copy_mirror_pending_publish(int(pk)):
        await state.clear()
        await reply_msg.answer("❌ Запис копії вже обробляється або недійсний.")
        return

    extras = get_copy_mirror_pending_extras(int(pk))
    targets = merge_mirror_targets(int(row[1]), str(row[2]), int(row[3]), extras)
    if not targets:
        set_copy_mirror_pending_publish_status(int(pk), "pending")
        await reply_msg.answer("Немає цільових каналів.")
        return

    strip_media = bool(extras.get("strip_media"))
    replaced_photo_file_id = extras.get("replaced_photo_file_id")
    if replaced_photo_file_id is not None:
        replaced_photo_file_id = str(replaced_photo_file_id)
    schedule_datetime_naive = datetime.strptime(schedule_datetime_str, "%Y-%m-%d %H:%M:%S")
    db_dt = schedule_datetime_naive.strftime("%Y-%m-%d %H:%M:%S")

    try:
        is_news = extras_is_news_api(extras)
        msgs = None
        tl = None
        news_photo_fid = None
        if is_news:
            photo_bytes, news_photo_fid = await resolve_news_photo_bytes(bot, extras)
            if replaced_photo_file_id:
                news_photo_fid = replaced_photo_file_id
            elif photo_bytes and not news_photo_fid:
                news_photo_fid = await mirror_file_id_for_photo_bytes(
                    bot, int(row[1]), photo_bytes, filename="news_sched.jpg"
                )
        else:
            tl = await get_telethon_client()
            if not tl:
                set_copy_mirror_pending_publish_status(int(pk), "pending")
                await reply_msg.answer("Telethon недоступний.")
                return
            mids = sorted(int(x) for x in json.loads(row[6] or "[]"))
            msgs = await load_tl_messages(int(row[4]), mids)
            if not msgs:
                set_copy_mirror_pending_publish_status(int(pk), "pending")
                await reply_msg.answer("Не вдалося прочитати оригінал.")
                return

        replaced_text_html = extras.get("replaced_text_html")
        if replaced_text_html is not None:
            replaced_text_html = str(replaced_text_html)

        # Auto AI rewrite — як на апруві (якщо toggle увімкнено)
        mids_for_ai = sorted(int(x) for x in json.loads(row[6] or "[]"))
        replaced_text_html, msgs = await mirror_maybe_auto_ai_rewrite(
            pk=int(pk),
            owner_uid=int(row[1]),
            scope_type=str(row[2]),
            scope_id=int(row[3]),
            donor_chat_id=int(row[4]),
            mids=mids_for_ai,
            extras=extras,
            replaced_text_html=replaced_text_html,
            cached_tl_msgs=msgs,
        )
        if replaced_text_html:
            extras = get_copy_mirror_pending_extras(int(pk))

        # Scope чорного списку з pending (як при publish)
        schedule_extras = dict(extras)
        schedule_extras["_blacklist_scope_type"] = str(row[2])
        schedule_extras["_blacklist_scope_id"] = int(row[3])
        schedule_extras["_donor_channel_id"] = int(row[4])

        scheduled_count = 0
        for channel_id in targets:
            if is_news:
                pdata = build_news_schedule_payload(
                    news_text_html=str(
                        replaced_text_html or extras.get("news_text") or ""
                    ),
                    channel_id=int(channel_id),
                    strip_media=strip_media,
                    photo_file_id=news_photo_fid,
                    owner_user_id=int(row[1]),
                    extras=schedule_extras,
                )
            else:
                pdata = await mirror_build_schedule_payload(
                    tl,
                    msgs,
                    strip_media=strip_media,
                    owner_uid=int(row[1]),
                    channel_id=int(channel_id),
                    replaced_photo_file_id=replaced_photo_file_id,
                    replaced_text_html=replaced_text_html,
                    extras=schedule_extras,
                )
            try:
                add_scheduled_post(
                    user_id=int(row[1]),
                    channel_id=int(channel_id),
                    scheduled_time=db_dt,
                    post_text=pdata.get("text", ""),
                    media_files=pdata.get("media_files") or [],
                    url_buttons=pdata.get("url_buttons") or "",
                    settings=pdata.get("settings") or {},
                )
                scheduled_count += 1
            except Exception:
                logger.exception("mirror schedule add channel %s", channel_id)

        if scheduled_count <= 0:
            set_copy_mirror_pending_publish_status(int(pk), "pending")
            fail_text = (
                f"{E.warn} <b>Не вдалося запланувати</b>\n\n"
                f"Жоден канал не прийняв розклад. Спробуйте ще раз."
            )
            if is_cb:
                await reply_msg.edit_text(text=fail_text, parse_mode="HTML")
                await event.answer("Помилка планування", show_alert=True)
            else:
                await reply_msg.answer(fail_text, parse_mode="HTML")
            return

        # Terminal status before UI cleanup — prevents reset→duplicate schedules.
        set_copy_mirror_pending_publish_status(int(pk), "scheduled")

        tz_note = user_timezone_label(int(owner_uid))
        zi = ZoneInfo(get_user_timezone(int(owner_uid)))
        schedule_local = schedule_datetime_naive.replace(tzinfo=zi)
        now_local = datetime.now(zi)
        time_delta = schedule_local - now_local
        hours_until = int(time_delta.total_seconds() // 3600)
        minutes_until = int((time_delta.total_seconds() % 3600) // 60)
        if hours_until > 0:
            time_until_text = f"через {hours_until} год {minutes_until} хв"
        else:
            time_until_text = f"через {minutes_until} хв"
        time_formatted = schedule_datetime_naive.strftime("%d.%m.%Y о %H:%M")

        done_text = f"""✅ <b>Копію заплановано!</b>

{E.calendar} <b>Дата і час:</b> {time_formatted}
{E.clock} <b>Часовий пояс:</b> {tz_note}
⏱ <b>Публікація:</b> {time_until_text}
📢 <b>Каналів:</b> {scheduled_count}

<i>Пост буде автоматично опубліковано в зазначений місцевий час.</i>"""

        await mirror_delete_group_preview_messages(bot, dest_group_id, extras)

        pmid = data.get("schedule_prompt_message_id")
        if is_cb:
            await reply_msg.edit_text(text=done_text, parse_mode="HTML")
        else:
            if pmid:
                try:
                    await bot.edit_message_text(
                        chat_id=int(chat_id),
                        message_id=int(pmid),
                        text=done_text,
                        parse_mode="HTML",
                        reply_markup=None,
                    )
                except TelegramBadRequest:
                    await reply_msg.answer(done_text, parse_mode="HTML")
                try:
                    await bot.delete_message(int(chat_id), reply_msg.message_id)
                except TelegramBadRequest:
                    pass
            else:
                await reply_msg.answer(done_text, parse_mode="HTML")

        await state.clear()
        if is_cb:
            await event.answer("✅ Заплановано!")
    except Exception:
        logger.exception("mirror schedule finalize failed pk=%s", pk)
        row_fail = get_copy_mirror_pending_publish(int(pk))
        # Only unlock if we never reached a terminal status (no posts queued yet).
        if row_fail and str(row_fail[8]) == "publishing":
            set_copy_mirror_pending_publish_status(int(pk), "pending")
        raise


async def mirror_open_editor_from_pending_start(
    message: types.Message, state: FSMContext, pk: int
) -> bool:
    """Після /start cpyed_<pk> — чернетка як у «Створити пост». True = не показувати стандартне /start."""
    user_id = message.from_user.id if message.from_user else 0
    row = get_copy_mirror_pending_publish(int(pk))
    if not row or str(row[8]) != "pending":
        await message.answer(
            "❌ Цей запис уже не в очікуванні (опубліковано, відхилено або застарів).",
            parse_mode="HTML",
        )
        return True
    if not await group_admin_guard_user(user_id, int(row[7])):
        await message.answer(
            "❌ Редагувати може власник, редактор папки або адміністратор чату апруву.",
            parse_mode="HTML",
        )
        return True

    # Consume approve slot so group «Опублікувати» cannot double-post.
    if not claim_copy_mirror_pending_publish(
        int(pk), from_status="pending", to_status="editing"
    ):
        await message.answer(
            "❌ Цей запис уже обробляється (публікація / редагування).",
            parse_mode="HTML",
        )
        return True

    extras = get_copy_mirror_pending_extras(int(pk))
    dest_gid = int(row[7])
    cmid = (extras or {}).get("confirmation_message_id")
    if cmid:
        try:
            await bot.edit_message_text(
                chat_id=dest_gid,
                message_id=int(cmid),
                text="✏️ <b>Редагується в редакторі…</b>\n\n"
                "Апрув у групі призупинено, доки пост не опублікують або не скасують у приватці.",
                parse_mode="HTML",
                reply_markup=None,
            )
        except TelegramBadRequest:
            pass

    targets = merge_mirror_targets(int(row[1]), str(row[2]), int(row[3]), extras)
    if not targets:
        set_copy_mirror_pending_publish_status(int(pk), "pending")
        try:
            await mirror_restore_group_confirmation(bot, int(pk))
        except Exception:
            logger.exception("editor open restore after no targets pk=%s", pk)
        await message.answer("❌ Немає цільових каналів для публікації.")
        return True

    strip_media = bool(extras.get("strip_media"))
    replaced_photo_file_id = extras.get("replaced_photo_file_id")
    if replaced_photo_file_id is not None:
        replaced_photo_file_id = str(replaced_photo_file_id)
    first_ch = int(targets[0])

    replaced_text_html = extras.get("replaced_text_html")
    if replaced_text_html is not None:
        replaced_text_html = str(replaced_text_html)

    # Strip-only: емодзі/підпис на publish per-channel (не пекти first_ch)
    editor_extras = dict(extras)
    editor_extras["_blacklist_scope_type"] = str(row[2])
    editor_extras["_blacklist_scope_id"] = int(row[3])
    editor_extras["_donor_channel_id"] = int(row[4])

    if extras_is_news_api(extras):
        photo_bytes, news_fid = await resolve_news_photo_bytes(bot, extras)
        if replaced_photo_file_id:
            news_fid = replaced_photo_file_id
        elif photo_bytes and not news_fid:
            news_fid = await mirror_file_id_for_photo_bytes(
                bot, int(row[1]), photo_bytes, filename="news_edit.jpg"
            )
        pdata = build_news_schedule_payload(
            news_text_html=str(replaced_text_html or extras.get("news_text") or ""),
            channel_id=first_ch,
            strip_media=strip_media,
            photo_file_id=news_fid,
            owner_user_id=int(row[1]),
            extras=editor_extras,
            format_channel=False,
        )
    else:
        tl = await get_telethon_client()
        if not tl:
            set_copy_mirror_pending_publish_status(int(pk), "pending")
            try:
                await mirror_restore_group_confirmation(bot, int(pk))
            except Exception:
                logger.exception("editor open restore telethon pk=%s", pk)
            await message.answer("❌ Сервіс копій тимчасово недоступний (Telethon).")
            return True

        mids = sorted(int(x) for x in json.loads(row[6] or "[]"))
        msgs = await load_tl_messages(int(row[4]), mids)
        if not msgs:
            set_copy_mirror_pending_publish_status(int(pk), "pending")
            try:
                await mirror_restore_group_confirmation(bot, int(pk))
            except Exception:
                logger.exception("editor open restore load pk=%s", pk)
            await message.answer("❌ Не вдалося завантажити оригінал з каналу-донора.")
            return True

        pdata = await mirror_build_schedule_payload(
            tl,
            msgs,
            strip_media=strip_media,
            owner_uid=int(row[1]),
            channel_id=first_ch,
            replaced_photo_file_id=replaced_photo_file_id,
            replaced_text_html=replaced_text_html,
            extras=editor_extras,
            format_channel=False,
        )

    ub_raw = pdata.get("url_buttons") or extras.get("url_buttons") or ""
    try:
        from utils.post_utils import load_url_buttons_rows

        url_buttons = load_url_buttons_rows(ub_raw)
    except Exception:
        url_buttons = []

    raw_text = str(pdata.get("text") or "")
    media_files = list(pdata.get("media_files") or [])
    # Довгий підпис лишається цілим: send_post_preview шле його rich-повідомленням.
    if media_files:
        from utils.rich_message import TELEGRAM_RICH_TEXT_LIMIT

        fitted_text = fit_telegram_html(raw_text, TELEGRAM_RICH_TEXT_LIMIT)
    else:
        fitted_text = fit_telegram_html(raw_text, TELEGRAM_MESSAGE_HTML_MAX)

    settings = {
        "notification": True,
        "pin_message": False,
        "disable_comments": False,
        **(pdata.get("settings") or {}),
    }
    if extras.get("has_spoiler"):
        settings["has_spoiler"] = True

    post_data: dict = {
        "text": fitted_text,
        "media_files": media_files,
        "url_buttons": url_buttons,
        "url_buttons_raw_text": (
            ""
            if isinstance(ub_raw, str) and ub_raw.strip().startswith("[")
            else (ub_raw if isinstance(ub_raw, str) else "")
        ),
        "url_buttons_entities": [],
        "settings": settings,
    }

    await state.clear()
    preview_ids: list[int] = []
    chat_id = message.chat.id
    try:
        preview_msg = await send_post_preview(
            bot, chat_id, post_data, preview_message_ids=preview_ids
        )
    except Exception:
        logger.exception("mirror_open_editor preview pk=%s", pk)
        set_copy_mirror_pending_publish_status(int(pk), "pending")
        try:
            await mirror_restore_group_confirmation(bot, int(pk))
        except Exception:
            logger.exception("editor open restore preview pk=%s", pk)
        await message.answer("❌ Не вдалося зібрати превʼю поста.")
        return True

    # If send_post_preview swallowed BadRequest and returned an error text bubble,
    # treat as failure (no real media/text draft).
    err_bubble = False
    if preview_msg and getattr(preview_msg, "text", None):
        t = preview_msg.text or ""
        if "Помилка Telegram" in t or "Помилка в URL" in t:
            err_bubble = True
    if err_bubble or not preview_ids:
        set_copy_mirror_pending_publish_status(int(pk), "pending")
        try:
            await mirror_restore_group_confirmation(bot, int(pk))
        except Exception:
            logger.exception("editor open restore bad preview pk=%s", pk)
        await message.answer(
            "❌ Не вдалося показати rich-превʼю (занадто довгий текст або медіа).\n"
            "Спробуйте ще раз або скоротіть текст у джерелі.",
            parse_mode="HTML",
        )
        return True

    # Sticky editor controls under the rich preview (one message, edited in place later).
    control = await message.answer(
        f"{E.sign} <b>Редагування копії</b> · зміни одразу в апруві\n"
        "«Далі» → публікація / планування · Скасувати → назад до апруву",
        parse_mode="HTML",
        reply_markup=get_post_editing_keyboard(post_data),
    )
    preview_ids.append(int(control.message_id))

    await state.update_data(
        selected_channels=list(targets),
        post_data=post_data,
        mirror_source_pending_pk=int(pk),
        mirror_owner_uid=int(row[1]),
        post_editing_control_message_id=int(control.message_id),
        **{_POST_PREVIEW_IDS_KEY: preview_ids},
    )
    await state.set_state(PostCreation.editing_post)
    return True


async def mirror_finish_editor_pending(
    *,
    bot: Bot,
    pk: int,
    status: str,
    note_html: str | None = None,
) -> None:
    """Mark pending after editor publish/schedule and update approve chat."""
    row = get_copy_mirror_pending_publish(int(pk))
    if not row:
        return
    set_copy_mirror_pending_publish_status(int(pk), status)
    extras = get_copy_mirror_pending_extras(int(pk)) or {}
    dest_gid = int(row[7])
    try:
        await mirror_delete_group_preview_messages(bot, dest_gid, extras)
    except Exception:
        logger.exception("editor finish delete preview pk=%s", pk)
    cmid = extras.get("confirmation_message_id")
    text = note_html or (
        "✅ <b>Опубліковано з редактора</b>"
        if status == "published"
        else f"✅ <b>Статус:</b> {html_lib.escape(status)}"
    )
    if cmid:
        try:
            await bot.edit_message_text(
                chat_id=dest_gid,
                message_id=int(cmid),
                text=text,
                parse_mode="HTML",
                reply_markup=None,
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
        except TelegramBadRequest:
            pass


async def mirror_cancel_editor_pending(*, bot: Bot, pk: int) -> None:
    """Return editing pending back to approve."""
    row = get_copy_mirror_pending_publish(int(pk))
    if not row:
        return
    if str(row[8]) != "editing":
        return
    set_copy_mirror_pending_publish_status(int(pk), "pending")
    try:
        await mirror_restore_group_confirmation(bot, int(pk))
    except Exception:
        logger.exception("editor cancel restore pk=%s", pk)
