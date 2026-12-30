"""Copy/mirror: база новин GEO + чат для новин (як у ReposterBot)."""

from __future__ import annotations

import html

from aiogram import F, Router, types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import ChatShared

from database_functions.channels_db import get_all_channels
from database_functions.copy_mirror_db import SCOPE_CHANNEL, SCOPE_FOLDER
from database_functions.folders_db import get_user_folders
from database_functions.copy_mirror_news_db import (
    activate_scope_news_api,
    deactivate_scope_news_api,
    get_scope_news_api,
    news_chat_conflicts_with_donor_approve,
    set_scope_news_chat,
    upsert_scope_news_api,
)
from keyboards.client_keyboards.client_keyboards import get_start_keyboard
from keyboards.client_keyboards.copy_mirror_keyboards import (
    COPY_NEWS_CHAT_REQUEST_ID,
    get_copy_manage_keyboard,
    get_copy_news_chat_reply_keyboard,
    get_news_api_geos_keyboard,
)
from states.client_states import CopySetup
from texts import Settings
from utils.copy_utils.copy_mirror_format import format_manage_html
from utils.news_api import AVAILABLE_GEOS, get_geo_name, normalize_selected_geos
from utils.ui_emoji import E

router = Router()


def _owns_scope(user_id: int, scope_type: str, scope_id: int) -> bool:
    from utils.folder_access import scope_data_user_id

    return scope_data_user_id(user_id, scope_type, int(scope_id)) is not None


def _news_uid(actor_id: int, scope_type: str, scope_id: int) -> int:
    from utils.folder_access import scope_data_user_id

    return int(scope_data_user_id(actor_id, scope_type, int(scope_id)) or actor_id)


def _parse_st_sid(data: str, prefix: str) -> tuple[str, int] | None:
    raw = data.removeprefix(prefix)
    parts = raw.split("_", 1)
    if len(parts) != 2:
        return None
    st, sid = parts[0], parts[1]
    if st not in ("f", "c") or not sid.isdigit():
        return None
    return (SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL), int(sid)


def _news_screen_text(
    user_id: int, scope_type: str, scope_id: int, selected: list[str]
) -> str:
    info = get_scope_news_api(user_id, scope_type, scope_id)
    geos = normalize_selected_geos(selected)
    if geos:
        if len(geos) == len(AVAILABLE_GEOS):
            geo_line = f"\n\n✅ <b>Обрані всі регіони ({len(geos)})</b>"
        else:
            names = [get_geo_name(g) for g in geos]
            geo_line = f"\n\n✅ <b>Регіони ({len(geos)}):</b> {', '.join(names)}"
    else:
        geo_line = "\n\n❌ <b>Регіони не обрані</b>"

    if info and info.get("news_chat_id"):
        raw_title = (info.get("news_chat_title") or "").strip()
        if not raw_title or raw_title == str(info["news_chat_id"]):
            title = html.escape(f"окремий чат {info['news_chat_id']}")
        else:
            title = html.escape(raw_title)
        chat_line = (
            f"\n{E.chat} <b>Чат для новин:</b> {title}\n"
            f"<code>{info['news_chat_id']}</code>"
        )
    else:
        chat_line = (
            f"\n{E.chat} <b>Чат для новин:</b> не заданий — новини не надсилаються "
            f"(чат апруву донорів для цього не використовується)"
        )

    status = (
        "увімкнено"
        if info and info.get("active")
        else "вимкнено"
    )
    return (
        f"{E.news} <b>База новин GEO</b>\n\n"
        f"Статус: <b>{status}</b>{geo_line}{chat_line}\n\n"
        "Оберіть регіони, задайте окремий чат для новин і увімкніть базу."
    )


async def _show_news_screen(
    callback: types.CallbackQuery,
    state: FSMContext,
    scope_type: str,
    scope_id: int,
    selected: list[str] | None = None,
) -> None:
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    info = get_scope_news_api(uid, scope_type, scope_id)
    if info and info.get("news_chat_id"):
        raw_title = (info.get("news_chat_title") or "").strip()
        if not raw_title or raw_title == str(info["news_chat_id"]):
            try:
                chat = await callback.bot.get_chat(int(info["news_chat_id"]))
                title = getattr(chat, "title", None)
                if title:
                    set_scope_news_chat(
                        uid,
                        scope_type,
                        scope_id,
                        int(info["news_chat_id"]),
                        title,
                    )
                    info = get_scope_news_api(uid, scope_type, scope_id)
            except Exception:
                pass
    geos = (
        normalize_selected_geos(selected)
        if selected is not None
        else (info["selected_geos"] if info else [])
    )
    await state.set_state(CopySetup.news_geos)
    await state.update_data(
        news_scope_type=scope_type,
        news_scope_id=scope_id,
        selected_geos=geos,
    )
    await callback.message.edit_text(
        _news_screen_text(uid, scope_type, scope_id, geos),
        parse_mode="HTML",
        reply_markup=get_news_api_geos_keyboard(
            scope_type,
            scope_id,
            geos,
            news_active=bool(info and info.get("active")),
        ),
    )


@router.callback_query(F.data.regexp(r"^cpy_news_[fc]_\d+$"))
async def open_news_settings(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_news_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if not _owns_scope(callback.from_user.id, scope_type, scope_id):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    await _show_news_screen(callback, state, scope_type, scope_id)
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_news_all_"))
async def news_toggle_all(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_news_all_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if not _owns_scope(callback.from_user.id, scope_type, scope_id):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    data = await state.get_data()
    selected = normalize_selected_geos(data.get("selected_geos") or [])
    if len(selected) == len(AVAILABLE_GEOS):
        selected = []
    else:
        selected = list(AVAILABLE_GEOS)
    await _show_news_screen(callback, state, scope_type, scope_id, selected)
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_news_geo_"))
async def news_toggle_geo(callback: types.CallbackQuery, state: FSMContext):
    # cpy_news_geo_{f|c}_{sid}_{geo}
    raw = callback.data.removeprefix("cpy_news_geo_")
    parts = raw.split("_", 2)
    if len(parts) != 3 or parts[0] not in ("f", "c") or not parts[1].isdigit():
        await callback.answer()
        return
    scope_type = SCOPE_FOLDER if parts[0] == "f" else SCOPE_CHANNEL
    scope_id = int(parts[1])
    if not _owns_scope(callback.from_user.id, scope_type, scope_id):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    geo = parts[2].strip().lower()
    data = await state.get_data()
    selected = set(normalize_selected_geos(data.get("selected_geos") or []))
    if geo in selected:
        selected.discard(geo)
    else:
        selected.add(geo)
    geos = normalize_selected_geos(list(selected))
    await _show_news_screen(callback, state, scope_type, scope_id, geos)
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_news_save_"))
async def news_save_geos(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_news_save_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if not _owns_scope(callback.from_user.id, scope_type, scope_id):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    data = await state.get_data()
    geos = normalize_selected_geos(data.get("selected_geos") or [])
    info = get_scope_news_api(uid, scope_type, scope_id)
    status = "active" if info and info.get("active") and geos else (info["status"] if info else "inactive")
    if status == "active" and not geos:
        status = "inactive"
    if status == "active" and news_chat_conflicts_with_donor_approve(
        uid,
        scope_type,
        scope_id,
        info.get("news_chat_id") if info else None,
    ):
        status = "inactive"
    upsert_scope_news_api(
        uid,
        scope_type,
        scope_id,
        selected_geos=geos,
        status=status,
    )
    await _show_news_screen(callback, state, scope_type, scope_id, geos)
    await callback.answer("Регіони збережено")


@router.callback_query(F.data.startswith("cpy_news_on_"))
async def news_enable(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_news_on_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if not _owns_scope(callback.from_user.id, scope_type, scope_id):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    data = await state.get_data()
    geos = normalize_selected_geos(data.get("selected_geos") or [])
    err = activate_scope_news_api(uid, scope_type, scope_id, geos)
    if err:
        await callback.answer(err, show_alert=True)
        return
    await _show_news_screen(callback, state, scope_type, scope_id, geos)
    await callback.answer("Базу новин увімкнено")


@router.callback_query(F.data.startswith("cpy_news_off_"))
async def news_disable(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_news_off_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if not _owns_scope(callback.from_user.id, scope_type, scope_id):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    deactivate_scope_news_api(uid, scope_type, scope_id)
    data = await state.get_data()
    geos = normalize_selected_geos(data.get("selected_geos") or [])
    await _show_news_screen(callback, state, scope_type, scope_id, geos)
    await callback.answer("Базу новин вимкнено")


@router.callback_query(F.data.startswith("cpy_news_chat_"))
async def news_set_chat_start(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_news_chat_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if not _owns_scope(callback.from_user.id, scope_type, scope_id):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    await state.set_state(CopySetup.waiting_for_news_chat)
    await state.update_data(news_scope_type=scope_type, news_scope_id=scope_id)
    await callback.message.answer(
        f"{E.news} <b>Чат для новин</b>\n\n"
        "Натисніть «Оберіть чат для новин» і виберіть групу.\n"
        "Сюди будуть падати новини з GEO-бази на апрув (окремо від чату донорів).",
        parse_mode="HTML",
        reply_markup=get_copy_news_chat_reply_keyboard(),
    )
    await callback.answer()


@router.message(CopySetup.waiting_for_news_chat, F.chat_shared)
async def news_chat_shared(message: types.Message, state: FSMContext):
    shared: ChatShared | None = message.chat_shared
    if not shared or int(shared.request_id) != COPY_NEWS_CHAT_REQUEST_ID:
        return
    data = await state.get_data()
    scope_type = data.get("news_scope_type")
    scope_id = data.get("news_scope_id")
    if not scope_type or scope_id is None:
        await message.answer("Сесію втрачено. Відкрийте «Копіювання» знову.")
        await state.clear()
        return
    if not _owns_scope(message.from_user.id, str(scope_type), int(scope_id)):
        await message.answer("❌ Немає доступу.")
        await state.clear()
        return
    uid = _news_uid(message.from_user.id, str(scope_type), int(scope_id))

    chat_id = int(shared.chat_id)
    title = None
    try:
        chat = await message.bot.get_chat(chat_id)
        title = getattr(chat, "title", None) or str(chat_id)
        member = await message.bot.get_chat_member(chat_id, message.bot.id)
        if getattr(member, "status", None) not in ("administrator", "creator"):
            await message.answer(
                "❌ Додайте бота <b>адміністратором</b> у цю групу.",
                parse_mode="HTML",
                reply_markup=get_copy_news_chat_reply_keyboard(),
            )
            return
    except Exception:
        await message.answer(
            "❌ Не вдалося перевірити чат. Переконайтесь, що бот у групі.",
            reply_markup=get_copy_news_chat_reply_keyboard(),
        )
        return

    if news_chat_conflicts_with_donor_approve(
        uid, str(scope_type), int(scope_id), chat_id
    ):
        await message.answer(
            "❌ Для папки з донором оберіть окремий чат для новин, не чат апруву.",
            reply_markup=get_copy_news_chat_reply_keyboard(),
        )
        return

    set_scope_news_chat(
        uid, scope_type, int(scope_id), chat_id, title
    )
    await state.set_state(CopySetup.managing)
    await state.update_data(selected_geos=data.get("selected_geos") or [])
    info = get_scope_news_api(uid, scope_type, int(scope_id))
    geos = info["selected_geos"] if info else []
    await message.answer(
        _news_screen_text(uid, scope_type, int(scope_id), geos),
        parse_mode="HTML",
        reply_markup=get_news_api_geos_keyboard(
            scope_type,
            int(scope_id),
            geos,
            news_active=bool(info and info.get("active")),
        ),
    )
    await message.answer(
        "Головне меню:",
        reply_markup=get_start_keyboard(message.from_user.id),
    )


@router.callback_query(F.data.startswith("cpy_news_back_"))
async def news_back_to_manage(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_news_back_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if not _owns_scope(callback.from_user.id, scope_type, scope_id):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    uid = _news_uid(callback.from_user.id, scope_type, scope_id)
    user_id = uid
    data = await state.get_data()
    back_callback = data.get("copy_manage_back") or "cpy_back_scopes"
    if not isinstance(back_callback, str) or not back_callback.strip():
        back_callback = "cpy_back_scopes"
    await state.update_data(
        copy_scope_type=scope_type,
        copy_scope_id=scope_id,
        copy_manage_back=back_callback,
    )
    await state.set_state(CopySetup.managing)
    await callback.message.edit_text(
        format_manage_html(user_id, scope_type, scope_id),
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=get_copy_manage_keyboard(
            scope_type,
            scope_id,
            user_id=user_id,
            back_callback=back_callback,
        ),
    )
    await callback.answer()


@router.message(
    CopySetup.waiting_for_news_chat,
    F.text.in_([Settings.to_main, "У головне меню", "Головне меню"]),
)
async def news_chat_cancel_to_main(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Скасовано.",
        reply_markup=get_start_keyboard(message.from_user.id),
    )
