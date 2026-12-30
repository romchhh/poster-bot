from __future__ import annotations

import html as html_lib
import logging
import re

from aiogram import Router, types, F
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
)

from database_functions.channels_db import get_all_channels
from database_functions.copy_mirror_db import (
    claim_copy_mirror_pending_publish,
    get_copy_mirror_pending_extras,
    get_copy_mirror_pending_publish,
    merge_copy_mirror_pending_extras,
    set_copy_mirror_pending_publish_status,
)
from database_functions.folders_db import get_user_folders
from keyboards.client_keyboards.copy_mirror_keyboards import (
    get_mirror_replace_media_keyboard,
    mirror_cross_folder_keyboard,
    mirror_cross_main_keyboard,
)
from app.runtime import bot
from states.client_states import (
    CopyMirrorCrosspost,
    CopyMirrorReplaceMedia,
    MirrorApproveExtras,
)
from utils.copy_utils.ai import Ai
from utils.copy_utils.mirror_flow import (
    folder_id_cell,
    channels_pairs_in_folder,
    group_admin_guard_user,
    mirror_ai_news_context,
    mirror_ai_store_generated,
    mirror_begin_schedule_calendar,
    mirror_delete_group_preview_messages,
    mirror_do_publish,
    mirror_merge_cross_pick_into_extras,
    mirror_refresh_ui_kb,
    mirror_restore_group_confirmation,
)

logger = logging.getLogger(__name__)

router = Router()

_RE_CROSS_TOG = re.compile(r"^cpxtog_(\d+)_(\d+)_(-?\d+)$")


def _safe_int(v) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _cross_pick_keys(extras: dict) -> set[str]:
    v = extras.get("cross_pick_keys")
    if not isinstance(v, list) or not v:
        return set()
    return {str(x) for x in v}


async def _require_approve_rights(
    event,
    pk: int,
    *,
    pending_only: bool = True,
    alert: str = "Немає прав.",
):
    """Власник, редактор папки або адмін чату апруву. None — відповідь уже надіслана."""
    row = get_copy_mirror_pending_publish(int(pk))
    is_cb = isinstance(event, types.CallbackQuery)
    msg = event.message if is_cb else event
    if not row or (pending_only and str(row[8]) != "pending"):
        if is_cb:
            await event.answer("Недійсно.", show_alert=True)
        elif msg:
            await msg.answer("❌ Запис уже недійсний.")
        return None
    chat_id = msg.chat.id if msg and msg.chat else 0
    if int(chat_id) != int(row[7]):
        if is_cb:
            await event.answer()
        elif msg:
            await msg.answer("❌ Цю дію потрібно робити в чаті апруву.")
        return None
    actor = event.from_user.id if event.from_user else 0
    if not await group_admin_guard_user(actor or 0, int(row[7])):
        if is_cb:
            await event.answer(alert, show_alert=True)
        elif msg:
            await msg.answer("❌ Потрібні права адміністратора.")
        return None
    return row


@router.callback_query(F.data.regexp(r"^cpyma_\d+$"))
async def mirror_cb_approve(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpyma_"))
    await mirror_do_publish(callback, pk)


@router.callback_query(F.data.startswith("cmpp:"))
async def mirror_cb_legacy_cmpp(callback: types.CallbackQuery):
    try:
        pk = int((callback.data or "").split(":", 1)[1])
    except (IndexError, ValueError):
        await callback.answer()
        return
    await mirror_do_publish(callback, pk)


@router.callback_query(F.data.regexp(r"^cpymr_\d+$"))
async def mirror_cb_reject(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpymr_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Вже оброблено.", show_alert=True)
        return
    if int(callback.message.chat.id) != int(row[7]):
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, int(row[7])):
        await callback.answer("Немає прав.", show_alert=True)
        return
    # Atomic claim — avoid racing publish (double-click / two admins).
    if not claim_copy_mirror_pending_publish(
        pk, from_status="pending", to_status="rejected"
    ):
        await callback.answer("Вже оброблено.", show_alert=True)
        return
    extras = get_copy_mirror_pending_extras(pk)
    dest_gid = int(row[7])
    await mirror_delete_group_preview_messages(bot, dest_gid, extras)
    cmid = extras.get("confirmation_message_id")
    if cmid:
        try:
            await bot.edit_message_text(
                chat_id=dest_gid,
                message_id=int(cmid),
                text="❌ <b>Копію відхилено</b>",
                parse_mode="HTML",
                reply_markup=None,
            )
        except TelegramBadRequest:
            pass
    aux = callback.message
    if aux and cmid and int(aux.message_id) != int(cmid):
        try:
            await bot.delete_message(dest_gid, aux.message_id)
        except TelegramBadRequest:
            pass
    await callback.answer("Відхилено.")


@router.callback_query(F.data.regexp(r"^cpyait_\d+$"))
async def mirror_improve_via_ai(callback: types.CallbackQuery, state: FSMContext):
    """§5.4: покращити текст через AI і вставити в pending (або відкрити чат)."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from database_functions.billing_db import denial
    from utils.copy_utils.copy_mirror_bot_delivery import caption_html
    from utils.copy_utils.mirror_flow import extras_is_news_api, load_tl_messages
    from utils.copy_utils.mirror_publish_delivery import mirror_plain_text_from_caption_html
    from utils.ui_emoji import E, Icon

    pk = int(callback.data.removeprefix("cpyait_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    if int(callback.message.chat.id) != int(row[7]):
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, int(row[7])):
        await callback.answer("Немає прав.", show_alert=True)
        return

    reason = denial(int(row[1]), "ai")
    if reason:
        from utils.billing_ux import reject_with_buy

        await reject_with_buy(callback, reason, feature="ai")
        return

    extras = get_copy_mirror_pending_extras(pk)
    source_html = ""
    source = ""
    if extras_is_news_api(extras):
        source_html = str(
            extras.get("replaced_text_html") or extras.get("news_text") or ""
        )
        source = mirror_plain_text_from_caption_html(source_html)
    else:
        if extras.get("replaced_text_html"):
            source_html = str(extras["replaced_text_html"])
            source = mirror_plain_text_from_caption_html(source_html)
        else:
            mids = []
            try:
                import json

                mids = sorted(int(x) for x in json.loads(row[6] or "[]"))
            except Exception:
                mids = []
            msgs = await load_tl_messages(int(row[4]), mids) if mids else None
            if msgs:
                parts = [
                    caption_html(m)
                    for m in msgs
                    if mirror_plain_text_from_caption_html(caption_html(m))
                ]
                source_html = "\n\n".join(parts)
                source = "\n\n".join(
                    mirror_plain_text_from_caption_html(caption_html(m))
                    for m in msgs
                    if mirror_plain_text_from_caption_html(caption_html(m))
                )

    if not source.strip():
        await callback.answer("Немає тексту для покращення.", show_alert=True)
        return

    kb_choice = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Швидко покращити",
                    callback_data=f"cpyaitq_{pk}",
                    icon_custom_emoji_id=Icon.spark,
                )
            ],
            [
                InlineKeyboardButton(
                    text="Відкрити AI-чат",
                    callback_data=f"cpyaitc_{pk}",
                    icon_custom_emoji_id=Icon.chat,
                )
            ],
            [
                InlineKeyboardButton(
                    text="Назад",
                    callback_data=f"cpymrb_{pk}",
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ]
    )
    merge_copy_mirror_pending_extras(
        pk,
        {
            "_ai_improve_source": source[:7000],
            "_ai_improve_source_html": source_html[:7000],
        },
    )
    try:
        await callback.message.edit_text(
            f"{E.spark} <b>Покращити через AI</b>\n\n"
            "• <b>Швидко</b> — одразу рерайт у цей пост (−0.1 ток.)\n"
            "• <b>AI-чат</b> — повний діалог із контекстом, потім «Вставити в апрув»",
            parse_mode="HTML",
            reply_markup=kb_choice,
        )
    except TelegramBadRequest:
        await callback.message.answer(
            f"{E.spark} <b>Покращити через AI</b>",
            parse_mode="HTML",
            reply_markup=kb_choice,
        )
    await callback.answer()


@router.callback_query(F.data.startswith("cpyaitq_"))
async def mirror_improve_quick(callback: types.CallbackQuery):
    import html as html_lib

    from utils.chatgpt_service import mirror_improve_result_to_html, one_shot_improve
    from utils.copy_utils.mirror_flow import extras_is_news_api
    from utils.ui_emoji import E

    pk = int(callback.data.removeprefix("cpyaitq_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    if int(callback.message.chat.id) != int(row[7]):
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, int(row[7])):
        await callback.answer("Немає прав.", show_alert=True)
        return

    extras = get_copy_mirror_pending_extras(pk)
    source = str(extras.get("_ai_improve_source") or "").strip()
    source_html = str(extras.get("_ai_improve_source_html") or "").strip()
    if not source and not source_html:
        await callback.answer("Джерело втрачено — відкрийте знову.", show_alert=True)
        return

    await callback.answer()
    # Soft status on the sticky confirmation (no new spam messages).
    try:
        await callback.message.edit_text(
            f"{E.spark} <b>Покращую текст…</b>",
            parse_mode="HTML",
            reply_markup=None,
        )
    except Exception:
        pass
    improved, err = await one_shot_improve(
        int(row[1]),
        source or source_html,
        source_html=source_html or None,
    )
    if err or not improved:
        await mirror_restore_group_confirmation(bot, pk)
        await callback.message.answer(
            f"❌ {html_lib.escape(err or 'Помилка')}", parse_mode="HTML"
        )
        return

    safe = mirror_improve_result_to_html(source_html, improved)
    patch = {"replaced_text_html": safe}
    if extras_is_news_api(extras):
        patch["news_text"] = safe
    merge_copy_mirror_pending_extras(pk, patch)

    from utils.copy_utils.mirror_flow import mirror_update_approve_preview

    ok = await mirror_update_approve_preview(bot, pk, safe, restore_keyboard=True)
    if not ok:
        await mirror_restore_group_confirmation(bot, pk)


@router.callback_query(F.data.startswith("cpyaitc_"))
async def mirror_improve_open_chat(callback: types.CallbackQuery, state: FSMContext):
    from utils.chatgpt_service import send_chat_turn, start_chat_session
    from utils.ui_emoji import E
    from states.client_states import ChatGPTStates
    from keyboards.client_keyboards.chatgpt_keyboards import get_chat_reply_keyboard
    from keyboards.client_keyboards.client_keyboards import get_start_keyboard
    import html as html_lib

    pk = int(callback.data.removeprefix("cpyaitc_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    extras = get_copy_mirror_pending_extras(pk)
    source = str(extras.get("_ai_improve_source") or "").strip()
    source_html = str(extras.get("_ai_improve_source_html") or "").strip()
    from utils.chatgpt_service import text_looks_like_telegram_html

    turn_text = source_html if text_looks_like_telegram_html(source_html) else source
    owner = int(row[1])
    from database_functions.billing_db import denial

    reason = denial(owner, "ai")
    if reason:
        from utils.billing_ux import reject_with_buy

        await reject_with_buy(callback, reason, feature="ai")
        return

    session, err = await start_chat_session(
        callback.from_user.id,
        scenario_key="improve",
        title="Апрув → AI",
        billing_user_id=owner,
    )
    if err or not session:
        await callback.answer(err or "Помилка", show_alert=True)
        return

    await state.set_state(ChatGPTStates.chatting)
    await state.update_data(
        chatgpt_session_id=int(session["id"]),
        chatgpt_apply_pending_id=int(pk),
        chatgpt_billing_uid=owner,
        chatgpt_last_user=source or None,
        chatgpt_last_assistant=None,
    )
    await callback.answer()
    # DM the user so chat doesn't clutter the approve group
    try:
        await bot.send_message(
            callback.from_user.id,
            f"{E.spark} <b>Чат з апруву</b>\n\n"
            "Контекст поста вже можна надіслати або натисніть сценарій. "
            "Коли будете готові — «📥 Вставити в апрув».",
            parse_mode="HTML",
            reply_markup=get_chat_reply_keyboard(),
        )
        if turn_text:
            status = await bot.send_message(
                callback.from_user.id, f"{E.spark} Обробляю текст з апруву…"
            )
            answer, aerr, meta = await send_chat_turn(
                callback.from_user.id,
                int(session["id"]),
                turn_text,
                billing_user_id=owner,
            )
            try:
                await status.delete()
            except Exception:
                pass
            if aerr:
                await bot.send_message(
                    callback.from_user.id,
                    f"❌ {html_lib.escape(aerr)}",
                    parse_mode="HTML",
                )
            else:
                from keyboards.client_keyboards.chatgpt_keyboards import (
                    get_assistant_actions_keyboard,
                )
                from utils.chatgpt_service import format_assistant_html

                await state.update_data(
                    chatgpt_last_user=turn_text,
                    chatgpt_last_assistant=answer,
                )
                cost = meta.get("cost", 0.1)
                left = meta.get("tokens_left")
                footer = f"\n\n<i>−{cost:g} ток."
                if left is not None:
                    footer += f" · баланс {float(left):g}"
                footer += "</i>"
                await bot.send_message(
                    callback.from_user.id,
                    format_assistant_html(answer or "") + footer,
                    parse_mode="HTML",
                    reply_markup=get_assistant_actions_keyboard(
                        int(session["id"]), show_apply_pending=True
                    ),
                )
        await callback.message.answer(
            f"{E.ok} Відкрив AI-чат у приватці з ботом — перейдіть у діалог зі SkyPost."
        )
    except Exception:
        logger.exception("open chatgpt from approve")
        await callback.message.answer(
            "Не вдалося написати в особисті. Натисніть «AI-асистент» у меню бота "
            "і почніть чат вручну.",
            reply_markup=get_start_keyboard(callback.from_user.id),
        )


@router.callback_query(F.data.regexp(r"^cpymreply_\d+$"))
async def mirror_reply_start(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpymreply_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    owner_uid = int(row[1])
    from database_functions.posts_db import get_recent_published_posts
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    posts = get_recent_published_posts(user_id=owner_uid, limit=15)
    rows_kb: list[list[InlineKeyboardButton]] = []
    for p in posts:
        rows_kb.append(
            [
                InlineKeyboardButton(
                    text=(p.get("preview") or str(p["message_id"]))[:48],
                    callback_data=f"cpymrpick_{pk}_{int(p['id'])}",
                )
            ]
        )
    rows_kb.append(
        [
            InlineKeyboardButton(
                text="🔗 Ввести посилання",
                callback_data=f"cpymrlink_{pk}",
            )
        ]
    )
    await state.update_data(mirror_extras_pk=pk)
    await callback.message.answer(
        "↩️ Оберіть пост для reply або надішліть посилання t.me/…",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_kb),
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpymrlink_\d+$"))
async def mirror_reply_link_mode(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpymrlink_"))
    if not await _require_approve_rights(callback, pk):
        return
    await state.set_state(MirrorApproveExtras.waiting_reply_link)
    await state.update_data(mirror_extras_pk=pk)
    prompt = (
        "↩️ Надішліть посилання <code>t.me/…/123</code> або <code>t.me/c/…/123</code>."
    )
    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✕ Скасувати", callback_data=f"cpymxcan_{pk}")]
        ]
    )
    try:
        await callback.message.edit_text(
            prompt, parse_mode="HTML", reply_markup=cancel_kb
        )
    except Exception:
        await callback.message.answer(prompt, parse_mode="HTML", reply_markup=cancel_kb)
    await callback.answer()


@router.callback_query(F.data.startswith("cpymrpick_"))
async def mirror_reply_pick_post(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.removeprefix("cpymrpick_").split("_", 1)
    if len(parts) != 2:
        await callback.answer("Невірно", show_alert=True)
        return
    pk, post_id = int(parts[0]), int(parts[1])
    if not await _require_approve_rights(callback, pk):
        return
    from database_functions.connection import cursor as _c

    _c.execute(
        "SELECT channel_id, message_id FROM posts WHERE id = ?",
        (post_id,),
    )
    row = _c.fetchone()
    if not row:
        await callback.answer("Пост не знайдено", show_alert=True)
        return
    chat_id, message_id = int(row[0]), int(row[1])
    # Prefer t.me/c link for private channels
    s = str(abs(chat_id))
    if s.startswith("100"):
        s = s[3:]
    link = f"https://t.me/c/{s}/{message_id}"
    merge_copy_mirror_pending_extras(
        pk,
        {
            "reply_to_link": link,
            "reply_to_message_id": message_id,
            "reply_to_chat_id": chat_id,
        },
    )
    await state.clear()
    await mirror_restore_group_confirmation(bot, pk)
    await callback.answer("Reply збережено ✓")


@router.message(MirrorApproveExtras.waiting_reply_link, F.text)
async def mirror_reply_save(message: types.Message, state: FSMContext):
    data = await state.get_data()
    pk = data.get("mirror_extras_pk")
    link = (message.text or "").strip()
    if not pk or "t.me/" not in link:
        await message.answer("Потрібне посилання t.me/…")
        return
    if not await _require_approve_rights(message, int(pk)):
        await state.clear()
        return
    merge_copy_mirror_pending_extras(int(pk), {"reply_to_link": link})
    await state.clear()
    try:
        await message.delete()
    except Exception:
        pass
    await mirror_restore_group_confirmation(bot, int(pk))


@router.callback_query(F.data.regexp(r"^cpymurl_\d+$"))
async def mirror_url_start(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpymurl_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    await state.set_state(MirrorApproveExtras.waiting_url_buttons)
    await state.update_data(mirror_extras_pk=pk)
    prompt = (
        "🔗 Надішліть кнопки у форматі:\n"
        "<code>Текст - https://example.com</code>\n"
        "Колір: <code>Текст - https://example.com - red</code> "
        "або <code>::red</code> / <code>::green</code> / <code>::blue</code>.\n"
        "Кілька в ряд через | , новий ряд — з нового рядка."
    )
    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✕ Скасувати", callback_data=f"cpymxcan_{pk}")]
        ]
    )
    try:
        await callback.message.edit_text(
            prompt, parse_mode="HTML", reply_markup=cancel_kb
        )
    except Exception:
        await callback.message.answer(prompt, parse_mode="HTML", reply_markup=cancel_kb)
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpymxcan_\d+$"))
async def mirror_extras_cancel(callback: types.CallbackQuery, state: FSMContext):
    """Скасування FSM-вводів з апруву (reply / URL / image query)."""
    pk = int(callback.data.removeprefix("cpymxcan_"))
    if not await _require_approve_rights(callback, pk):
        return
    await state.clear()
    row = get_copy_mirror_pending_publish(pk)
    if row and str(row[8]) == "pending":
        await mirror_restore_group_confirmation(bot, pk)
    else:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
    await callback.answer("Скасовано")


@router.callback_query(F.data.regexp(r"^cpymspl_\d+$"))
async def mirror_toggle_spoiler(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpymspl_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    extras = get_copy_mirror_pending_extras(pk)
    new_flag = not bool(extras.get("has_spoiler"))
    merge_copy_mirror_pending_extras(pk, {"has_spoiler": new_flag})

    # Apply spoiler to the approve preview photo immediately when we have a file_id.
    photo_mid = extras.get("preview_photo_message_id")
    file_id = extras.get("replaced_photo_file_id")
    if photo_mid and file_id:
        try:
            from aiogram.types import InputMediaPhoto
            from utils.copy_utils.external_news_deliver import fit_news_caption

            cap = fit_news_caption(
                str(
                    extras.get("replaced_text_html")
                    or extras.get("news_text")
                    or ""
                )
            )
            await bot.edit_message_media(
                chat_id=int(row[7]),
                message_id=int(photo_mid),
                media=InputMediaPhoto(
                    media=str(file_id),
                    caption=cap or None,
                    parse_mode="HTML",
                    has_spoiler=new_flag,
                ),
            )
        except Exception:
            logger.debug("spoiler preview update failed pk=%s", pk, exc_info=True)

    await mirror_refresh_ui_kb(int(row[7]), pk=pk, extras=None)
    await callback.answer("Спойлер увімкнено" if new_flag else "Спойлер вимкнено")


def _mirror_wm_status_text(layout: dict) -> str:
    status = (
        "❌ Вимкнено лише для цієї копії"
        if layout.get("disabled")
        else "✅ Активно для цієї копії"
    )
    return (
        "💧 <b>Водяний знак для цієї копії</b>\n\n"
        f"{status}\n"
        "Налаштування <b>не зберігаються</b> у каналі — лише для публікації цієї копії.\n\n"
        f"Позиція: <code>{layout.get('position')}</code>\n"
        f"Розмір: <code>{layout.get('size_percent')}%</code>\n"
        f"Прозорість: <code>{layout.get('opacity')}%</code>\n"
        f"Відступ: <code>{layout.get('indent')}px</code>\n"
        f"Водянка на відео: <code>{'увімкнено' if layout.get('video_enabled') else 'вимкнено'}</code>"
    )


async def _mirror_render_wm_ui(callback: types.CallbackQuery, pk: int) -> bool:
    """Render per-copy WM UI. Returns False if callback was already answered."""
    from keyboards.client_keyboards.watermark_keyboards import (
        get_mirror_post_watermark_settings_keyboard,
    )
    from utils.post_watermark import (
        get_watermark_override,
        merge_watermark_layout,
        preview_source_for_owner,
    )
    from utils.watermark_utils import create_preview_image

    row = await _require_approve_rights(callback, pk)
    if not row:
        return False
    owner_uid = int(row[1])
    extras = get_copy_mirror_pending_extras(pk)
    channel_ids: list[int] = []
    try:
        from database_functions.channels_db import get_all_channels

        chans = get_all_channels(owner_uid, only_active=True) or []
        channel_ids = [int(c[1]) for c in chans[:20]]
    except Exception:
        channel_ids = []
    base = preview_source_for_owner(owner_uid, channel_ids)
    if not base:
        await callback.answer(
            "Немає водяного знаку на каналах. Додайте в налаштуваннях каналу.",
            show_alert=True,
        )
        return False
    layout = merge_watermark_layout(get_watermark_override(extras))
    indent = layout["indent"] if layout.get("indent") is not None else 0
    preview = create_preview_image(
        base["watermark_data"],
        layout["position"],
        layout["size_percent"],
        layout["opacity"],
        indent,
    )
    kb = get_mirror_post_watermark_settings_keyboard(
        pk,
        layout["position"],
        layout["size_percent"],
        layout["opacity"],
        indent,
        bool(layout.get("disabled")),
        bool(layout.get("video_enabled")),
    )
    text = _mirror_wm_status_text(layout)
    # Prefer editing the sticky approve confirmation in place (no new WM spam).
    if callback.message.photo:
        try:
            await callback.message.edit_caption(
                caption=text, parse_mode="HTML", reply_markup=kb
            )
            return True
        except Exception:
            pass
    try:
        await callback.message.edit_text(
            text, parse_mode="HTML", reply_markup=kb
        )
        return True
    except Exception:
        pass
    if preview:
        await callback.message.answer_photo(
            photo=BufferedInputFile(preview, filename="wm.jpg"),
            caption=text,
            parse_mode="HTML",
            reply_markup=kb,
        )
    else:
        await callback.message.answer(text, parse_mode="HTML", reply_markup=kb)
    return True


async def _mirror_patch_wm_layout(
    callback: types.CallbackQuery, pk: int, patch: dict
) -> None:
    from utils.post_watermark import get_watermark_override, merge_watermark_layout

    if not await _require_approve_rights(callback, pk):
        return
    extras = get_copy_mirror_pending_extras(pk)
    layout = merge_watermark_layout(get_watermark_override(extras))
    layout.update(patch)
    merge_copy_mirror_pending_extras(pk, {"watermark_override": layout})
    ok = await _mirror_render_wm_ui(callback, pk)
    if ok:
        try:
            await callback.answer()
        except Exception:
            pass


@router.callback_query(F.data.regexp(r"^cpymwm_\d+$"))
async def mirror_post_watermark_open(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpymwm_"))
    ok = await _mirror_render_wm_ui(callback, pk)
    if ok:
        try:
            await callback.answer()
        except Exception:
            pass


@router.callback_query(F.data.startswith("cpymwmpos_"))
async def mirror_post_wm_pos(callback: types.CallbackQuery):
    # cpymwmpos_{position}_{pk} — position may contain hyphens
    rest = callback.data.removeprefix("cpymwmpos_")
    pos, _, pk_s = rest.rpartition("_")
    await _mirror_patch_wm_layout(callback, int(pk_s), {"position": pos})


@router.callback_query(F.data.startswith("cpymwmsize_"))
async def mirror_post_wm_size(callback: types.CallbackQuery):
    rest = callback.data.removeprefix("cpymwmsize_")
    size_s, _, pk_s = rest.rpartition("_")
    await _mirror_patch_wm_layout(callback, int(pk_s), {"size_percent": int(size_s)})


@router.callback_query(F.data.startswith("cpymwmop_"))
async def mirror_post_wm_opacity(callback: types.CallbackQuery):
    rest = callback.data.removeprefix("cpymwmop_")
    op_s, _, pk_s = rest.rpartition("_")
    await _mirror_patch_wm_layout(callback, int(pk_s), {"opacity": int(op_s)})


@router.callback_query(F.data.startswith("cpymwmind_"))
async def mirror_post_wm_indent(callback: types.CallbackQuery):
    rest = callback.data.removeprefix("cpymwmind_")
    ind_s, _, pk_s = rest.rpartition("_")
    await _mirror_patch_wm_layout(callback, int(pk_s), {"indent": int(ind_s)})


@router.callback_query(F.data.startswith("cpymwmtog_"))
async def mirror_post_wm_toggle(callback: types.CallbackQuery):
    from utils.post_watermark import get_watermark_override, merge_watermark_layout

    pk = int(callback.data.removeprefix("cpymwmtog_"))
    extras = get_copy_mirror_pending_extras(pk)
    layout = merge_watermark_layout(get_watermark_override(extras))
    await _mirror_patch_wm_layout(
        callback, pk, {"disabled": not bool(layout.get("disabled"))}
    )


@router.callback_query(F.data.startswith("cpymwmvid_"))
async def mirror_post_wm_video(callback: types.CallbackQuery):
    from utils.post_watermark import get_watermark_override, merge_watermark_layout

    pk = int(callback.data.removeprefix("cpymwmvid_"))
    extras = get_copy_mirror_pending_extras(pk)
    layout = merge_watermark_layout(get_watermark_override(extras))
    await _mirror_patch_wm_layout(
        callback, pk, {"video_enabled": not bool(layout.get("video_enabled"))}
    )


@router.callback_query(F.data.startswith("cpymwmreset_"))
async def mirror_post_wm_reset(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpymwmreset_"))
    if not await _require_approve_rights(callback, pk):
        return
    merge_copy_mirror_pending_extras(pk, {"watermark_override": {}})
    ok = await _mirror_render_wm_ui(callback, pk)
    if ok:
        try:
            await callback.answer("Скинуто до стандарту каналу")
        except Exception:
            pass


@router.callback_query(F.data.startswith("cpymwmback_"))
async def mirror_post_wm_back(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpymwmback_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    extras = get_copy_mirror_pending_extras(pk) if row else {}
    cmid = (extras or {}).get("confirmation_message_id")
    # If WM UI is on the sticky confirmation — restore it. If it was a separate
    # photo bubble — delete that bubble and refresh the sticky KB.
    if cmid and callback.message and int(callback.message.message_id) == int(cmid):
        if row and str(row[8]) == "pending":
            await mirror_restore_group_confirmation(bot, pk)
    else:
        try:
            await callback.message.delete()
        except Exception:
            pass
        if row and str(row[8]) == "pending":
            await mirror_restore_group_confirmation(bot, pk)
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpymimg_\d+$"))
async def mirror_image_search_start(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpymimg_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    await state.set_state(MirrorApproveExtras.waiting_image_query)
    await state.update_data(mirror_extras_pk=pk)
    prompt = (
        "🔍 Надішліть пошуковий запит.\n"
        "Спочатку шукаємо у <b>бібліотеці</b> вже згенерованих/знайдених фото, "
        "потім в інтернеті (3–5 варіантів, <b>0.3</b> токена)."
    )
    try:
        await callback.message.edit_text(
            prompt,
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="✕ Скасувати",
                            callback_data=f"cpymxcan_{pk}",
                        )
                    ]
                ]
            ),
        )
        await callback.answer()
        return
    except Exception:
        pass
    await callback.message.answer(
        prompt,
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✕ Скасувати",
                        callback_data=f"cpymxcan_{pk}",
                    )
                ]
            ]
        ),
    )
    await callback.answer()


@router.message(MirrorApproveExtras.waiting_image_query, F.text)
async def mirror_image_search_run(message: types.Message, state: FSMContext):
    from database_functions.billing_db import refund_tokens, spend_tokens
    from utils.image_library import search_images_smart
    from utils.image_search import download_image_bytes
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    data = await state.get_data()
    pk = data.get("mirror_extras_pk")
    query = (message.text or "").strip()
    if not pk or not query:
        await message.answer("Потрібен текстовий запит.")
        return
    row = await _require_approve_rights(message, int(pk))
    if not row:
        await state.clear()
        return
    owner_uid = int(row[1])
    err = spend_tokens(owner_uid, "image_search")
    if err:
        await message.answer(f"❌ {err}")
        await state.clear()
        return
    wait = await message.answer("Шукаю в бібліотеці та в інтернеті…")
    results = await search_images_smart(query, limit=5, user_id=owner_uid)
    if not results:
        refund_tokens(owner_uid, "image_search")
        await wait.edit_text(
            "Нічого не знайдено за цим запитом. "
            "Спробуйте коротший або інший запит. Токени повернено."
        )
        await state.clear()
        return
    await state.update_data(
        mirror_img_results=results,
        mirror_img_query=query,
        mirror_extras_pk=int(pk),
        mirror_img_spent=True,
        mirror_img_applied=False,
    )
    lib_n = sum(1 for r in results if r.get("from_library"))
    lines = [
        f"Знайдено <b>{len(results)}</b> варіантів"
        + (f" (з бібліотеки: {lib_n})" if lib_n else "")
        + ". Оберіть:"
    ]
    rows_kb: list[list[InlineKeyboardButton]] = []
    for i, item in enumerate(results):
        prefix = "📚 " if item.get("from_library") else ""
        title = (item.get("title") or f"Варіант {i + 1}")[:36]
        rows_kb.append(
            [
                InlineKeyboardButton(
                    text=f"{prefix}{i + 1}. {title}",
                    callback_data=f"cpymimgsel_{pk}_{i}",
                )
            ]
        )
    rows_kb.append(
        [InlineKeyboardButton(text="✕ Скасувати", callback_data=f"cpymimgx_{pk}")]
    )
    first = results[0]
    preview_photo = None
    if first.get("file_id"):
        preview_photo = first["file_id"]
    elif first.get("url"):
        preview_photo = await download_image_bytes(first["url"])
        if preview_photo:
            preview_photo = BufferedInputFile(preview_photo, filename="search.jpg")
    try:
        await wait.delete()
    except Exception:
        pass
    if preview_photo:
        await message.answer_photo(
            photo=preview_photo,
            caption="\n".join(lines),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_kb),
        )
    else:
        await message.answer(
            "\n".join(lines),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_kb),
        )


@router.callback_query(F.data.startswith("cpymimgx_"))
async def mirror_image_search_cancel(callback: types.CallbackQuery, state: FSMContext):
    from database_functions.billing_db import refund_tokens

    pk = int(callback.data.removeprefix("cpymimgx_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    data = await state.get_data()
    # Refund only if tokens were spent and result was not applied yet
    if (
        row
        and data.get("mirror_img_spent")
        and not data.get("mirror_img_applied")
    ):
        refund_tokens(int(row[1]), "image_search")
        msg = "Пошук скасовано, токени повернено."
    else:
        msg = "Пошук скасовано."
    await state.clear()
    try:
        await callback.message.delete()
    except Exception:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
    await mirror_restore_group_confirmation(bot, pk)
    await callback.answer(msg)


@router.callback_query(F.data.startswith("cpymimgsel_"))
async def mirror_image_search_select(callback: types.CallbackQuery, state: FSMContext):
    from utils.image_search import download_image_bytes

    rest = callback.data.removeprefix("cpymimgsel_")
    parts = rest.rsplit("_", 1)
    if len(parts) != 2:
        await callback.answer("Невірно", show_alert=True)
        return
    pk, idx = int(parts[0]), int(parts[1])
    if not await _require_approve_rights(callback, pk):
        return
    data = await state.get_data()
    if data.get("mirror_img_applied"):
        await callback.answer("Вже застосовано", show_alert=True)
        return
    results = data.get("mirror_img_results") or []
    if idx < 0 or idx >= len(results):
        await callback.answer("Варіант недоступний", show_alert=True)
        return
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    item = results[idx]
    query = (data.get("mirror_img_query") or "").strip()
    owner_uid = int(row[1])
    news = await mirror_ai_news_context(row)
    await callback.answer("Застосовую…")

    img_bytes = None
    file_id = item.get("file_id")
    description = (
        item.get("description")
        or item.get("title")
        or query
        or (news or "")[:400]
    )
    if not file_id:
        url = item.get("url")
        if not url:
            await callback.message.answer("❌ Немає посилання на зображення.")
            return
        img_bytes = await download_image_bytes(url)
        if not img_bytes:
            await callback.message.answer("❌ Не вдалося завантажити зображення.")
            return

    await state.update_data(mirror_img_applied=True)
    # description/query go into the shared library via _apply → mirror_ai_store_generated
    desc_for_lib = description
    if query and query.lower() not in (description or "").lower():
        desc_for_lib = f"{description}. {query}".strip(". ")
    await _apply_mirror_replaced_photo(
        pk=pk,
        chat_id=int(row[7]),
        img_bytes=img_bytes,
        owner_uid=owner_uid,
        news=news or query or "",
        source="image_search" if not item.get("from_library") else "library",
        photo_mid=_safe_int(
            (get_copy_mirror_pending_extras(pk) or {}).get("preview_photo_message_id")
        ),
        file_id=file_id,
        description=desc_for_lib,
    )
    try:
        await callback.message.delete()
    except Exception:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
    await state.clear()

@router.message(MirrorApproveExtras.waiting_url_buttons, F.text)
async def mirror_url_save(message: types.Message, state: FSMContext):
    from utils.post_utils import parse_url_buttons_with_entities, serialize_url_buttons

    data = await state.get_data()
    pk = data.get("mirror_extras_pk")
    if not pk:
        await state.clear()
        return
    if not await _require_approve_rights(message, int(pk)):
        await state.clear()
        return
    buttons = parse_url_buttons_with_entities(message.text, message.entities)
    if not buttons:
        await message.answer("Не вдалося розпізнати кнопки. Спробуйте ще.")
        return
    serialized = serialize_url_buttons(buttons)
    merge_copy_mirror_pending_extras(int(pk), {"url_buttons": serialized})
    await state.clear()
    try:
        await message.delete()
    except Exception:
        pass
    await mirror_restore_group_confirmation(bot, int(pk))
    from utils.copy_utils.mirror_flow import mirror_apply_approve_url_markup

    await mirror_apply_approve_url_markup(bot, int(pk))


@router.callback_query(F.data.regexp(r"^cpymtpl_\d+$"))
async def mirror_template_pick(callback: types.CallbackQuery, state: FSMContext):
    from database_functions.templates_db import list_template_keys_for_user
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from database_functions.billing_db import denial

    pk = int(callback.data.removeprefix("cpymtpl_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    if denial(int(row[1]), "editors"):
        await callback.answer("Template Media — ULTRA.", show_alert=True)
        return
    keys = list_template_keys_for_user(int(row[1]))
    if not keys:
        await callback.answer("Немає шаблонів. Додайте в налаштуваннях каналу.", show_alert=True)
        return
    rows = [
        [
            InlineKeyboardButton(
                text=k, callback_data=f"cpymtplk_{pk}_{k}"[:64]
            )
        ]
        for k in keys[:20]
    ]
    rows.append(
        [InlineKeyboardButton(text="Назад", callback_data=f"cpymrb_{pk}")]
    )
    await callback.message.edit_text(
        "🎭 Оберіть ключ Template Media (медіа підставляється по каналах):",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cpymtplk_"))
async def mirror_template_apply_key(callback: types.CallbackQuery):
    rest = callback.data.removeprefix("cpymtplk_")
    try:
        pk_s, key = rest.split("_", 1)
        pk = int(pk_s)
    except ValueError:
        await callback.answer()
        return
    if not await _require_approve_rights(callback, pk):
        return
    merge_copy_mirror_pending_extras(pk, {"template_key": key})
    await callback.answer(f"Ключ «{key}» обрано")
    await mirror_restore_group_confirmation(bot, pk)


@router.callback_query(F.data.regexp(r"^cpymz_\d+$"))
async def mirror_cb_no_media(callback: types.CallbackQuery):
    """Як у Reposter: «Без медіа» одразу публікує лише текст."""
    pk = int(callback.data.removeprefix("cpymz_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    if int(callback.message.chat.id) != int(row[7]):
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, int(row[7])):
        await callback.answer("Немає прав.", show_alert=True)
        return

    merge_copy_mirror_pending_extras(pk, {"strip_media": True})
    await mirror_do_publish(callback, pk)


@router.callback_query(F.data.regexp(r"^cpymt_\d+$"))
async def mirror_schedule_begin(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpymt_"))
    await mirror_begin_schedule_calendar(callback, state, pk=pk)


@router.callback_query(F.data == "mirror_schedule_cancel")
async def mirror_schedule_cancel_callback(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    pk = data.get("mirror_schedule_pk")
    if not pk:
        await callback.answer()
        return
    if not await _require_approve_rights(callback, int(pk)):
        return
    await state.update_data(
        mirror_schedule_pk=None,
        mirror_schedule_owner_uid=None,
        scheduled_date=None,
        schedule_datetime=None,
        schedule_prompt_message_id=None,
    )
    await state.set_state(None)
    await mirror_restore_group_confirmation(bot, int(pk))
    await callback.answer("Скасовано.")


@router.callback_query(F.data.startswith("cpxst_"))
async def mirror_cross_start(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpxst_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    if int(callback.message.chat.id) != int(row[7]):
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, int(row[7])):
        await callback.answer("Немає прав.", show_alert=True)
        return
    extras = get_copy_mirror_pending_extras(pk)
    if not extras.get("cross_pick_keys"):
        merge_copy_mirror_pending_extras(pk, {"cross_pick_keys": []})

    folders = get_user_folders(int(row[1]))
    await state.set_state(CopyMirrorCrosspost.picking_channels)
    await state.update_data(mirror_cross_pk=pk)
    kb = mirror_cross_main_keyboard(pk, folders)
    await callback.message.answer(
        "📤 Оберіть додаткові канали SkyPost (підсумок додається до області копіювання).",
        reply_markup=kb,
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cpxcan_"))
async def mirror_cross_cancel(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpxcan_"))
    if not await _require_approve_rights(callback, pk):
        return
    await state.clear()
    merge_copy_mirror_pending_extras(pk, {"cross_pick_keys": []})
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await callback.answer("Скасовано.")


@router.callback_query(F.data.startswith("cpxmall_"))
async def mirror_cross_all(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpxmall_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    uid = int(row[1])
    keys = []
    for r in get_all_channels(user_id=uid, only_active=True):
        ch_id = int(r[1])
        fid = folder_id_cell(r)
        keys.append(f"{fid}_{ch_id}" if fid is not None else f"0_{ch_id}")
    merge_copy_mirror_pending_extras(pk, {"cross_pick_keys": keys})
    await callback.answer("Усі канали позначено в списку — відкрийте папку для підтвердження.")


@router.callback_query(F.data.startswith("cpxfld_"))
async def mirror_cross_folder(callback: types.CallbackQuery, state: FSMContext):
    rest = callback.data.removeprefix("cpxfld_")
    pk_str, fid_str = rest.rsplit("_", 1)
    pk, fid = int(pk_str), int(fid_str)
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    uid = int(row[1])
    chans = channels_pairs_in_folder(uid, fid)
    extras = get_copy_mirror_pending_extras(pk)
    sel = _cross_pick_keys(extras)
    kb = mirror_cross_folder_keyboard(pk, fid, chans, sel)
    try:
        await callback.message.edit_text(
            text=f"Папка {fid}: відмітьте канали", reply_markup=kb
        )
    except TelegramBadRequest:
        await callback.message.answer("Канали папки:", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.startswith("cpxtog_"))
async def mirror_cross_toggle(callback: types.CallbackQuery, state: FSMContext):
    m = _RE_CROSS_TOG.match(callback.data or "")
    if not m:
        await callback.answer()
        return
    pk, fid, chid = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not await _require_approve_rights(callback, pk):
        return
    key = f"{fid}_{chid}"
    extras = get_copy_mirror_pending_extras(pk)
    sel = _cross_pick_keys(extras)
    if key in sel:
        sel.discard(key)
    else:
        sel.add(key)
    merge_copy_mirror_pending_extras(pk, {"cross_pick_keys": list(sel)})
    row = get_copy_mirror_pending_publish(pk)
    uid = int(row[1])
    chans = channels_pairs_in_folder(uid, fid)
    kb = mirror_cross_folder_keyboard(pk, fid, chans, sel)
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except TelegramBadRequest:
        pass
    await callback.answer(f"Вибрано каналів: {len(sel)}")


@router.callback_query(F.data.startswith("cpxtbk_"))
async def mirror_cross_back(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpxtbk_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    folders = get_user_folders(int(row[1]))
    kb = mirror_cross_main_keyboard(pk, folders)
    try:
        await callback.message.edit_text(
            text="📤 Оберіть канали або підтвердьте публікацію.",
            reply_markup=kb,
        )
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith("cpxtok_"))
async def mirror_cross_ok(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpxtok_"))
    if not await mirror_merge_cross_pick_into_extras(callback, pk):
        return
    await state.clear()
    await mirror_do_publish(callback, pk)


@router.callback_query(F.data.startswith("cpxtsc_"))
async def mirror_cross_schedule(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpxtsc_"))
    if not await mirror_merge_cross_pick_into_extras(callback, pk):
        return
    await mirror_begin_schedule_calendar(callback, state, pk=pk)


async def _apply_mirror_replaced_photo(
    *,
    pk: int,
    chat_id: int,
    img_bytes: bytes | None,
    owner_uid: int,
    news: str,
    source: str,
    photo_mid: int | None,
    file_id: str | None = None,
    description: str | None = None,
) -> int | None:
    """Оновлює превʼю в групі і зберігає file_id для публікації. Повертає message_id фото."""
    from utils.copy_utils.external_news_deliver import fit_news_caption

    extras = get_copy_mirror_pending_extras(pk)
    target_mid = photo_mid or extras.get("preview_photo_message_id")
    new_mid: int | None = None
    resolved_file_id: str | None = file_id
    file_unique_id: str | None = None
    caption_html = fit_news_caption(
        str(extras.get("replaced_text_html") or extras.get("news_text") or news or "")
    )
    media_ref = resolved_file_id or (
        BufferedInputFile(img_bytes, filename="ai.png") if img_bytes else None
    )
    if media_ref is None:
        logger.error("mirror replace: no media pk=%s", pk)
        return None

    if target_mid:
        try:
            edited = await bot.edit_message_media(
                chat_id=chat_id,
                message_id=int(target_mid),
                media=InputMediaPhoto(
                    media=media_ref,
                    caption=caption_html or None,
                    parse_mode="HTML" if caption_html else None,
                ),
            )
            new_mid = int(target_mid)
            if getattr(edited, "photo", None):
                resolved_file_id = edited.photo[-1].file_id
                file_unique_id = getattr(edited.photo[-1], "file_unique_id", None)
        except TelegramBadRequest:
            target_mid = None

    if new_mid is None:
        cmid = extras.get("confirmation_message_id")
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo=media_ref,
            caption=caption_html or None,
            parse_mode="HTML" if caption_html else None,
            reply_to_message_id=int(cmid) if cmid else None,
        )
        new_mid = int(sent.message_id)
        if sent.photo:
            resolved_file_id = sent.photo[-1].file_id
            file_unique_id = getattr(sent.photo[-1], "file_unique_id", None)
        prev = extras.get("preview_message_ids")
        prev_list = list(prev) if isinstance(prev, list) else []
        prev_list.append(new_mid)
        merge_copy_mirror_pending_extras(pk, {"preview_message_ids": prev_list})

    if not resolved_file_id and img_bytes:
        # Fallback: upload privately to get file_id
        try:
            tmp = await bot.send_photo(
                owner_uid,
                photo=BufferedInputFile(img_bytes, filename="ai.png"),
            )
            if tmp.photo:
                resolved_file_id = tmp.photo[-1].file_id
                file_unique_id = getattr(tmp.photo[-1], "file_unique_id", None)
            await bot.delete_message(owner_uid, tmp.message_id)
        except Exception:
            logger.exception("mirror replace: private upload for file_id")

    if not resolved_file_id:
        # Do not leave preview updated without a publishable file_id.
        logger.error("mirror replace: no file_id after upload pk=%s", pk)
        await mirror_restore_group_confirmation(bot, pk)
        return None

    patch = {
        "preview_photo_message_id": new_mid,
        "strip_media": False,
        "replaced_photo_file_id": resolved_file_id,
    }
    merge_copy_mirror_pending_extras(pk, patch)
    await mirror_ai_store_generated(
        owner_uid=owner_uid,
        pk=pk,
        img_bytes=None,
        caption_plain=news,
        source=source,
        file_id=resolved_file_id,
        file_unique_id=file_unique_id,
        description=description,
    )
    # Як у Reposter: повна клавіатура апруву під новим фото
    await mirror_restore_group_confirmation(bot, pk)
    return new_mid


@router.callback_query(F.data.regexp(r"^cpymrep_\d+$"))
async def mirror_replace_media_menu(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpymrep_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    chat_id = int(row[7])
    if int(callback.message.chat.id) != chat_id:
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, chat_id):
        await callback.answer("Немає прав.", show_alert=True)
        return

    extras = get_copy_mirror_pending_extras(pk)
    photo_mid = extras.get("preview_photo_message_id")
    try:
        photo_mid = int(photo_mid) if photo_mid is not None else None
    except (TypeError, ValueError):
        photo_mid = None

    text = (
        "🔄 <b>Замінити медіа</b>\n\n"
        "Оберіть спосіб:\n"
        "• <b>Згенерувати нове (AI)</b> — через OpenAI\n"
        "• <b>Надіслати своє фото</b> — завантажити файл у цю групу"
    )
    kb = get_mirror_replace_media_keyboard(pk, photo_message_id=photo_mid)
    try:
        await callback.message.edit_text(text=text, parse_mode="HTML", reply_markup=kb)
    except TelegramBadRequest:
        await callback.message.answer(text=text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpymrb_\d+$"))
async def mirror_replace_media_back(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpymrb_"))
    row = await _require_approve_rights(callback, pk)
    if not row:
        return
    await state.clear()
    await mirror_restore_group_confirmation(bot, pk)
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpymup_\d+$"))
async def mirror_replace_upload_start(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpymup_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    chat_id = int(row[7])
    if int(callback.message.chat.id) != chat_id:
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, chat_id):
        await callback.answer("Немає прав.", show_alert=True)
        return

    await state.set_state(CopyMirrorReplaceMedia.waiting_for_photo)
    await state.update_data(mirror_replace_pk=pk)
    try:
        await callback.message.edit_text(
            text=(
                "📎 <b>Надішліть фото</b> у цю групу — воно замінить медіа для публікації.\n\n"
                "Скасувати: кнопка нижче."
            ),
            parse_mode="HTML",
            reply_markup=get_mirror_replace_media_keyboard(
                pk,
                photo_message_id=_safe_int(
                    (get_copy_mirror_pending_extras(pk) or {}).get(
                        "preview_photo_message_id"
                    )
                ),
            ),
        )
    except TelegramBadRequest:
        pass
    await callback.answer("Чекаю на фото…")


@router.message(StateFilter(CopyMirrorReplaceMedia.waiting_for_photo), F.photo)
async def mirror_replace_upload_photo(message: types.Message, state: FSMContext):
    data = await state.get_data()
    pk = data.get("mirror_replace_pk")
    if not pk:
        await state.clear()
        return
    row = get_copy_mirror_pending_publish(int(pk))
    if not row or str(row[8]) != "pending":
        await state.clear()
        await message.answer("❌ Запис уже недійсний.")
        return
    chat_id = int(row[7])
    if int(message.chat.id) != chat_id:
        await message.answer("❌ Надішліть фото в групу-отримувач копії.")
        return
    if not await group_admin_guard_user(message.from_user.id if message.from_user else 0, chat_id):
        await message.answer("❌ Потрібні права адміністратора.")
        return

    photo = message.photo[-1]
    file_id = photo.file_id
    try:
        tg_file = await bot.get_file(file_id)
        buf = await bot.download_file(tg_file.file_path)
        img_bytes = buf.read() if hasattr(buf, "read") else bytes(buf or b"")
    except Exception:
        logger.exception("mirror replace upload download")
        await message.answer("❌ Не вдалося завантажити фото.")
        return
    if not img_bytes:
        await message.answer("❌ Порожній файл.")
        return

    extras = get_copy_mirror_pending_extras(int(pk))
    photo_mid = extras.get("preview_photo_message_id")
    try:
        photo_mid = int(photo_mid) if photo_mid is not None else None
    except (TypeError, ValueError):
        photo_mid = None

    news = await mirror_ai_news_context(row)
    await _apply_mirror_replaced_photo(
        pk=int(pk),
        chat_id=chat_id,
        img_bytes=img_bytes,
        owner_uid=int(row[1]),
        news=news or "",
        source="user_upload",
        photo_mid=photo_mid,
        file_id=file_id,
        description=(news or "")[:400] or "user upload",
    )
    # Persist exact uploaded file_id (more reliable than re-upload)
    merge_copy_mirror_pending_extras(
        int(pk),
        {"replaced_photo_file_id": file_id, "strip_media": False},
    )
    await state.clear()
    try:
        await message.delete()
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.regexp(r"^cpyair_\d+(?:_\d+)?$"))
async def mirror_ai_regenerate(callback: types.CallbackQuery, state: FSMContext):
    rest = (callback.data or "").removeprefix("cpyair_")
    photo_mid: int | None = None
    try:
        if "_" in rest:
            pk_str, photo_mid_str = rest.rsplit("_", 1)
            pk, photo_mid = int(pk_str), int(photo_mid_str)
        else:
            pk = int(rest)
    except ValueError:
        await callback.answer()
        return
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    chat_id = int(row[7])
    if int(callback.message.chat.id) != chat_id:
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, chat_id):
        await callback.answer()
        return

    news = await mirror_ai_news_context(row)
    if not news:
        await callback.answer("Немає тексту для зображення.", show_alert=True)
        return

    from database_functions.billing_db import refund_tokens, spend_tokens

    owner_id = int(row[1])
    token_error = spend_tokens(owner_id, "image")
    if token_error:
        await callback.answer(token_error, show_alert=True)
        return
    await callback.answer("⏳ OpenAI…")
    try:
        generated = await Ai().generate_image_from_news(news)
    except Exception as e:
        refund_tokens(owner_id, "image")
        logger.exception("mirror AI regen")
        err = html_lib.escape(str(e))[:180]
        await callback.message.answer(f"❌ Помилка генерації зображення OpenAI.\n<code>{err}</code>", parse_mode="HTML")
        return

    await _apply_mirror_replaced_photo(
        pk=pk,
        chat_id=chat_id,
        img_bytes=generated.bytes,
        owner_uid=int(row[1]),
        news=news,
        source="ai_regenerate",
        photo_mid=photo_mid,
        description=generated.description,
    )
    await state.clear()


@router.callback_query(F.data.regexp(r"^cpyaig_\d+$"))
async def mirror_ai_generate(callback: types.CallbackQuery, state: FSMContext):
    pk = int((callback.data or "").removeprefix("cpyaig_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row or str(row[8]) != "pending":
        await callback.answer("Недійсно.", show_alert=True)
        return
    chat_id = int(row[7])
    if int(callback.message.chat.id) != chat_id:
        await callback.answer()
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, chat_id):
        await callback.answer()
        return

    news = await mirror_ai_news_context(row)
    if not news:
        await callback.answer("Немає тексту для генерації.", show_alert=True)
        return

    from database_functions.billing_db import refund_tokens, spend_tokens

    owner_id = int(row[1])
    token_error = spend_tokens(owner_id, "image")
    if token_error:
        await callback.answer(token_error, show_alert=True)
        return
    await callback.answer("⏳ OpenAI…")
    try:
        generated = await Ai().generate_image_from_news(news)
    except Exception as e:
        refund_tokens(owner_id, "image")
        logger.exception("mirror AI gen")
        err = html_lib.escape(str(e))[:180]
        await callback.message.answer(f"❌ Помилка генерації зображення OpenAI.\n<code>{err}</code>", parse_mode="HTML")
        return

    await _apply_mirror_replaced_photo(
        pk=pk,
        chat_id=chat_id,
        img_bytes=generated.bytes,
        owner_uid=int(row[1]),
        news=news,
        source="ai_generate",
        photo_mid=None,
        description=generated.description,
    )
    await state.clear()

# ---------------------------------------------------------------------------
# Post-publish manage menu (delete / edit text / media)
# ---------------------------------------------------------------------------

from keyboards.client_keyboards.copy_mirror_keyboards import (
    get_mirror_published_cancel_keyboard,
    get_mirror_published_delete_confirm_keyboard,
    get_mirror_published_manage_keyboard,
    get_mirror_published_republish_confirm_keyboard,
)
from states.client_states import CopyMirrorPublishedManage
from utils.copy_utils.mirror_published_manage import (
    apply_media_to_batch,
    apply_text_to_batch,
    delete_published_batch,
    guard_published_manage,
    load_published_destinations,
    mirror_published_summary_html,
    persist_destinations,
)
from utils.entity_parser import convert_entities_to_html
from utils.ui_emoji import E


async def _refresh_published_manage_message(
    callback: types.CallbackQuery,
    pk: int,
    *,
    note: str | None = None,
) -> None:
    row = get_copy_mirror_pending_publish(pk)
    if not row:
        return
    destinations = load_published_destinations(pk)
    scope_type = str(row[2])
    scope_id = int(row[3])
    extras = get_copy_mirror_pending_extras(pk) or {}
    failed_ids: list[int] = []
    for x in extras.get("failed_channel_ids") or []:
        try:
            failed_ids.append(int(x))
        except (TypeError, ValueError):
            continue
    text = mirror_published_summary_html(
        failed=failed_ids,
        published=destinations,
        scope_type=scope_type,
        scope_id=scope_id,
    )
    if note:
        text = f"{text}\n\n{note}"
    kb = (
        get_mirror_published_manage_keyboard(
            pk, destinations, failed_channel_ids=failed_ids
        )
        if destinations or failed_ids
        else None
    )
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.regexp(r"^cpyprep_\d+$"))
async def mirror_published_republish_ask(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpyprep_"))
    row, destinations = await guard_published_manage(callback, pk)
    if not row:
        return
    await state.clear()
    await callback.message.edit_text(
        f"{E.warn} <b>Переопублікувати пост?</b>\n\n"
        f"Пост буде надіслано ще раз у <b>{len(destinations)}</b> канал(ів). "
        "Попередні копії залишаться, доки ви їх не видалите.",
        parse_mode="HTML",
        reply_markup=get_mirror_published_republish_confirm_keyboard(pk),
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpypreok_\d+$"))
async def mirror_published_republish_ok(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpypreok_"))
    row, destinations = await guard_published_manage(callback, pk)
    if not row:
        return
    merge_copy_mirror_pending_extras(pk, {"republish_force": True})
    await mirror_do_publish(callback, pk)


@router.callback_query(F.data.regexp(r"^cpyretry_\d+$"))
async def mirror_retry_failed(callback: types.CallbackQuery):
    pk = int(callback.data.removeprefix("cpyretry_"))
    row = get_copy_mirror_pending_publish(pk)
    if row and not await group_admin_guard_user(
        callback.from_user.id or 0, int(row[7])
    ):
        await callback.answer("Немає прав.", show_alert=True)
        return
    if not row or str(row[8]) != "partial_failed":
        await callback.answer("Немає невдалих каналів для повтору.", show_alert=True)
        return
    extras = get_copy_mirror_pending_extras(pk) or {}
    if not (extras.get("failed_channel_ids") or []):
        await callback.answer("Список помилок порожній.", show_alert=True)
        return
    if extras.get("republish_force"):
        merge_copy_mirror_pending_extras(pk, {"republish_force": False})
    await mirror_do_publish(callback, pk)


@router.callback_query(F.data.regexp(r"^cpypdel_\d+$"))
async def mirror_published_delete_ask(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpypdel_"))
    row, destinations = await guard_published_manage(callback, pk)
    if not row:
        return
    await state.clear()
    n = len(destinations)
    await callback.message.edit_text(
        f"{E.warn} <b>Видалити опубліковану копію?</b>\n\n"
        f"Буде видалено з <b>{n}</b> канал(ів). Дію не можна скасувати.",
        parse_mode="HTML",
        reply_markup=get_mirror_published_delete_confirm_keyboard(pk),
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpypdok_\d+$"))
async def mirror_published_delete_ok(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpypdok_"))
    row, destinations = await guard_published_manage(callback, pk)
    if not row:
        return
    await state.clear()
    await callback.answer("Видаляю…")
    deleted, gone, errors = await delete_published_batch(
        bot, pk=pk, user_id=callback.from_user.id
    )
    await callback.message.edit_text(
        f"{E.ok if errors == 0 else E.warn} <b>Готово</b>\n\n"
        f"Видалено: <b>{deleted}</b>\n"
        f"Уже відсутні: <b>{gone}</b>\n"
        f"Помилки: <b>{errors}</b>",
        parse_mode="HTML",
        reply_markup=None,
    )


@router.callback_query(F.data.regexp(r"^cpypback_\d+$"))
async def mirror_published_back(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpypback_"))
    row, destinations = await guard_published_manage(callback, pk)
    if not row:
        return
    await state.clear()
    await _refresh_published_manage_message(callback, pk)
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpyphide_\d+$"))
async def mirror_published_hide(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpyphide_"))
    row = get_copy_mirror_pending_publish(pk)
    if not row:
        await callback.answer()
        return
    dest_group_id = int(row[7])
    if int(callback.message.chat.id) != dest_group_id:
        await callback.answer("Неправильний чат.", show_alert=True)
        return
    if not await group_admin_guard_user(callback.from_user.id or 0, dest_group_id):
        await callback.answer("Потрібні права адміністратора.", show_alert=True)
        return
    await state.clear()
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await callback.answer("Меню сховано")


@router.callback_query(F.data.regexp(r"^cpyptxt_\d+$"))
async def mirror_published_edit_text_start(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpyptxt_"))
    row, destinations = await guard_published_manage(callback, pk)
    if not row:
        return
    await state.set_state(CopyMirrorPublishedManage.waiting_for_text)
    await state.update_data(mirror_manage_pk=pk)
    await callback.message.answer(
        f"{E.sign} <b>Змінити текст</b>\n\n"
        f"Надішліть новий текст — оновлю в <b>{len(destinations)}</b> канал(ах).\n"
        "HTML з Telegram-форматуванням збережеться.",
        parse_mode="HTML",
        reply_markup=get_mirror_published_cancel_keyboard(pk),
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpypmed_\d+$"))
async def mirror_published_edit_media_start(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpypmed_"))
    row, destinations = await guard_published_manage(callback, pk)
    if not row:
        return
    await state.set_state(CopyMirrorPublishedManage.waiting_for_media)
    await state.update_data(mirror_manage_pk=pk)
    await callback.message.answer(
        f"{E.photo} <b>Змінити медіа</b>\n\n"
        f"Надішліть нове фото / відео / документ — заміню в <b>{len(destinations)}</b> канал(ах).\n"
        "Для альбомів змінюється лише перший кадр.",
        parse_mode="HTML",
        reply_markup=get_mirror_published_cancel_keyboard(pk),
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cpypcan_\d+$"))
async def mirror_published_edit_cancel(callback: types.CallbackQuery, state: FSMContext):
    pk = int(callback.data.removeprefix("cpypcan_"))
    row, _destinations = await guard_published_manage(callback, pk)
    if not row:
        return
    await state.clear()
    try:
        await callback.message.edit_text("Скасовано.", reply_markup=None)
    except TelegramBadRequest:
        await callback.message.answer("Скасовано.")
    await callback.answer()


@router.message(CopyMirrorPublishedManage.waiting_for_text, F.text | F.caption)
async def mirror_published_text_received(message: types.Message, state: FSMContext):
    data = await state.get_data()
    pk = data.get("mirror_manage_pk")
    if not pk:
        await state.clear()
        await message.answer("Сесію втрачено.")
        return
    if not await _require_approve_rights(message, int(pk), pending_only=False):
        await state.clear()
        return
    destinations = load_published_destinations(int(pk))
    if not destinations:
        await state.clear()
        await message.answer("Немає каналів для оновлення.")
        return

    raw = message.text or message.caption or ""
    ents = message.entities or message.caption_entities
    if ents:
        text_html = convert_entities_to_html(raw, ents)
    else:
        text_html = html_lib.escape(raw)

    status = await message.answer(f"{E.spark} Оновлюю текст…")
    ok, err = await apply_text_to_batch(bot, destinations, text_html)
    await state.clear()
    try:
        await status.edit_text(
            f"{E.ok if err == 0 else E.warn} Текст оновлено: <b>{ok}</b>"
            + (f", помилок: <b>{err}</b>" if err else ""),
            parse_mode="HTML",
        )
    except TelegramBadRequest:
        await message.answer(
            f"Текст оновлено: {ok}" + (f", помилок: {err}" if err else "")
        )


@router.message(CopyMirrorPublishedManage.waiting_for_media, F.photo | F.video | F.document | F.animation)
async def mirror_published_media_received(message: types.Message, state: FSMContext):
    data = await state.get_data()
    pk = data.get("mirror_manage_pk")
    if not pk:
        await state.clear()
        await message.answer("Сесію втрачено.")
        return
    if not await _require_approve_rights(message, int(pk), pending_only=False):
        await state.clear()
        return
    destinations = load_published_destinations(int(pk))
    if not destinations:
        await state.clear()
        await message.answer("Немає каналів для оновлення.")
        return

    status = await message.answer(f"{E.spark} Оновлюю медіа…")
    ok, err = await apply_media_to_batch(bot, destinations, message)
    if ok:
        # refresh media_type in stored destinations
        updated = load_published_destinations(int(pk))
        # apply_media_to_batch mutates dest dicts in the list we passed
        persist_destinations(int(pk), destinations)
        _ = updated
    await state.clear()
    try:
        await status.edit_text(
            f"{E.ok if err == 0 else E.warn} Медіа оновлено: <b>{ok}</b>"
            + (f", помилок: <b>{err}</b>" if err else ""),
            parse_mode="HTML",
        )
    except TelegramBadRequest:
        await message.answer(
            f"Медіа оновлено: {ok}" + (f", помилок: {err}" if err else "")
        )
