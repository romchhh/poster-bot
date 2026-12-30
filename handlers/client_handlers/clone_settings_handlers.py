"""Єдині «Налаштування каналу» для scope копіювання (канал / папка) та екранів з налаштувань."""
from __future__ import annotations

from utils.ui_emoji import E, Icon
import html

from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext

from database_functions.auto_signatures_db import get_auto_signature
from database_functions.channels_db import (
    get_all_channels,
    get_channel_by_id,
    get_mirror_publish_target_channel_ids,
    get_user_channel_role,
    telegram_tme_chat_url,
)
from database_functions.channel_start_emoji_db import get_channel_start_emoji
from database_functions.clone_db import (
    add_copy_blacklist_word,
    add_copy_donor_blacklist_word,
    clear_copy_blacklist,
    clear_copy_donor_blacklist,
    get_copy_blacklist,
    get_copy_blacklist_word_by_id,
    get_copy_donor_blacklist,
    get_copy_donor_blacklist_word_by_id,
    get_copy_scope_settings,
    remove_copy_blacklist_word,
    remove_copy_donor_blacklist_word,
    toggle_copy_ai,
    toggle_copy_bell,
    toggle_copy_pause,
)
from database_functions.copy_mirror_db import (
    SCOPE_CHANNEL,
    SCOPE_FOLDER,
    list_copy_donors,
    remove_copy_donor,
    scope_has_copy_mirror_config,
    toggle_copy_donor_active,
)
from database_functions.folders_db import get_folder_by_id, get_user_folders
from database_functions.watermark_db import has_watermark
from keyboards.client_keyboards.copy_mirror_keyboards import get_copy_manage_keyboard
from keyboards.client_keyboards.copy_settings_keyboards import (
    get_channel_scope_settings_keyboard,
    get_copy_blacklist_add_keyboard,
    get_copy_blacklist_keyboard,
    get_copy_donor_blacklist_add_keyboard,
    get_copy_donor_blacklist_keyboard,
)
from states.client_states import CopyChannelSettings, CopySetup
from utils.copy_utils.copy_mirror_format import format_manage_html
from utils.copy_utils.mirror_flow import folder_id_cell

router = Router()


def _channel_folder_id_from_row(channel_info: tuple) -> int | None:
    if not channel_info or len(channel_info) < 12:
        return None
    fid = channel_info[11]
    return int(fid) if fid is not None else None


def _parse_st_sid_back(data: str, prefix: str) -> tuple[str, str, str] | None:
    rest = data.removeprefix(prefix)
    parts = rest.split(":", 2)
    if len(parts) < 3:
        return None
    return parts[0], parts[1], parts[2]


def _scope_type_from_st(st: str) -> str:
    return SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL


def _user_owns_scope(user_id: int, st: str, sid: str) -> bool:
    from utils.folder_access import scope_data_user_id

    return scope_data_user_id(user_id, st, int(sid)) is not None


def _panel_uid(actor_id: int, st: str, sid: str | int) -> int:
    from utils.folder_access import scope_data_user_id

    return int(scope_data_user_id(actor_id, st, int(sid)) or actor_id)


def _copy_settings_scope(user_id: int, st: str, sid: str) -> tuple[str, str]:
    """Канал у папці копіюється через папку — звук/пауза/ШІ/ЧС живуть на папці."""
    if st != "c":
        return st, str(sid)
    row = get_channel_by_id(int(sid), user_id=user_id)
    fid = _channel_folder_id_from_row(row) if row else None
    from utils.folder_access import user_can_operate_folder

    if fid and user_can_operate_folder(user_id, int(fid)):
        return "f", str(int(fid))
    return st, str(sid)


def _summary_html(user_id: int, st: str, sid: str) -> str:
    copy_st, copy_sid = _copy_settings_scope(user_id, st, sid)
    settings = get_copy_scope_settings(_scope_type_from_st(copy_st), copy_sid)
    bell = settings.get("bell", True)
    paused = settings.get("paused", False)
    ai = settings.get("ai_rewrite", False)

    bell_line = f"🔔 Звук: {'увімкнений' if bell else 'вимкнений'}"

    if st == "c":
        ch_id = int(sid)
        channel_info = get_channel_by_id(ch_id, user_id=user_id)
        if not channel_info:
            return "⚠️ Канал не знайдено."
        channel_title = channel_info[2]
        channel_link = channel_info[4] if len(channel_info) > 4 and channel_info[4] else "#"
        chat_type = (
            channel_info[5]
            if channel_info and len(channel_info) > 5 and channel_info[5]
            else "channel"
        )
        is_channel = chat_type == "channel"
        role = get_user_channel_role(user_id, ch_id) or "admin"
        role_label = "Власник" if role == "owner" else "Редактор"
        from database_functions.auto_signatures_db import (
            get_auto_signatures,
            get_channel_auto_sig_settings,
        )

        auto_signatures = get_auto_signatures(ch_id)
        if auto_signatures:
            manual_on = bool(
                get_channel_auto_sig_settings(ch_id).get("manual_posting")
            )
            n = len(auto_signatures)
            auto_sig_status = (
                f"✅ {n} · ручні пости" if manual_on else f"✅ {n}"
            )
        else:
            auto_sig_status = "❌ Не налаштовано"
        emoji_id, emoji_text = get_channel_start_emoji(ch_id)
        if emoji_id and emoji_text:
            emoji_disp = f"<tg-emoji emoji-id=\"{emoji_id}\">{emoji_text}</tg-emoji>"
            emoji_status = f"✅ {emoji_disp}"
        else:
            emoji_status = "❌ Не налаштовано"
        head = f'{E.settings} <b>НАЛАШТУВАННЯ КАНАЛУ</b>'
        subtitle = f'{E.settings} <b>Стан опцій нижче</b>'
        block = (
            f"{head}\n\n"
            f'{E.channel} {"Канал" if is_channel else "Група"}:'
            f' <a href="{channel_link}">{html.escape(channel_title)}</a>\n\n'
            f"{subtitle}\n\n"
            f"{E.user} <b>Ваша роль:</b> {role_label}\n\n"
            f"{E.art} <b>Емодзі на початку:</b> {emoji_status}\n\n"
            f"{E.sign} <b>Автопідпис:</b> {auto_sig_status}\n\n"
            f"{bell_line}\n"
            f"{'⏸' if not paused else '▶️'} <b>Копіювання:</b> {'активне' if not paused else 'призупинено'}\n\n"
            f"{'✅' if ai else '❌'} <b>ШІ переробка тексту</b>"
        )
        folder_id = _channel_folder_id_from_row(channel_info)
        if folder_id:
            finfo = get_folder_by_id(folder_id)
            fname = html.escape(finfo[1]) if finfo else "—"
            block += (
                f'\n{E.folder} <b>Папка:</b> {fname}'
            )
        else:
            block += (
                f'\n{E.folder} <b>Папка:</b> <i>не в папці</i>'
            )
        return block

    # Папка
    folder_name = None
    from utils.folder_access import accessible_folders

    for f in accessible_folders(user_id):
        if f[0] == int(sid):
            folder_name = f[1] or str(sid)
            break
    fn = html.escape(folder_name or str(sid))
    return (
        f'{E.settings} <b>НАЛАШТУВАННЯ КАНАЛУ</b>'
        f" (папка)\n\n"
        f"{E.folder} Папка: <b>{fn}</b>\n\n"
        f"{bell_line}\n"
        f"{'⏸' if not paused else '▶️'} <b>Копіювання:</b> {'активне' if not paused else 'призупинено'}\n\n"
        f"{'✅' if ai else '❌'} <b>ШІ переробка тексту</b>\n\n"
        "<i>Емодзі й автопідпис — для каналів папки. "
        "Водяний знак і чорний список кожного донора — у картці донора.</i>"
    )


async def _show_settings(message: types.Message, user_id: int, st: str, sid: str, back: str) -> None:
    user_id = _panel_uid(user_id, st, sid)
    copy_st, copy_sid = _copy_settings_scope(user_id, st, sid)
    scope_t = _scope_type_from_st(copy_st)
    sid_i = int(copy_sid)
    settings = get_copy_scope_settings(scope_t, copy_sid)

    show_pause = scope_has_copy_mirror_config(user_id, scope_t, sid_i)

    emoji_ok = autop_ok = False
    watermark_ok = False
    folder_channels: list[tuple[str, str, bool, bool]] = []
    if st == "c":
        emoji_ok = bool(get_channel_start_emoji(int(sid))[0])
        autop_ok = bool(get_auto_signature(int(sid)))
        watermark_ok = has_watermark(user_id, sid, "manual")
    elif st == "f":
        for cid in get_mirror_publish_target_channel_ids(user_id, SCOPE_FOLDER, int(sid)):
            ch = get_channel_by_id(int(cid), user_id=user_id)
            title = (ch[2] if ch else str(cid)) or str(cid)
            folder_channels.append(
                (
                    str(cid),
                    str(title),
                    bool(get_channel_start_emoji(int(cid))[0]),
                    bool(get_auto_signature(int(cid))),
                )
            )

    text = _summary_html(user_id, st, sid)
    kb = get_channel_scope_settings_keyboard(
        st,
        sid,
        back,
        settings,
        user_id=user_id,
        show_pause_row=show_pause,
        emoji_configured=emoji_ok,
        autopodpis_configured=autop_ok,
        watermark_configured=watermark_ok,
        folder_channels=folder_channels,
    )
    try:
        await message.edit_text(
            text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True
        )
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("cpy_stg:"))
async def show_channel_scope_settings_cb(
    callback: types.CallbackQuery, state: FSMContext
) -> None:
    parsed = _parse_st_sid_back(callback.data, "cpy_stg:")
    if not parsed:
        await callback.answer()
        return
    st, sid, back = parsed
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)
    await state.update_data(cpy_stg_st=st, cpy_stg_sid=sid, cpy_stg_back=back)
    await _show_settings(callback.message, user_id, st, sid, back)
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_stbell:"))
async def toggle_bell_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_st_sid_back(callback.data, "cpy_stbell:")
    if not parsed:
        await callback.answer()
        return
    st, sid, back = parsed
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)
    copy_st, copy_sid = _copy_settings_scope(user_id, st, sid)
    toggle_copy_bell(_scope_type_from_st(copy_st), copy_sid)
    await _show_settings(callback.message, user_id, st, sid, back)
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_stpause:"))
async def toggle_pause_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_st_sid_back(callback.data, "cpy_stpause:")
    if not parsed:
        await callback.answer()
        return
    st, sid, back = parsed
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)
    copy_st, copy_sid = _copy_settings_scope(user_id, st, sid)
    if not scope_has_copy_mirror_config(user_id, _scope_type_from_st(copy_st), int(copy_sid)):
        await callback.answer("⚠️ Копіювання ще не налаштовано", show_alert=True)
        return
    toggle_copy_pause(_scope_type_from_st(copy_st), copy_sid)
    await _show_settings(callback.message, user_id, st, sid, back)
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_stai:"))
async def toggle_ai_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_st_sid_back(callback.data, "cpy_stai:")
    if not parsed:
        await callback.answer()
        return
    st, sid, back = parsed
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)
    copy_st, copy_sid = _copy_settings_scope(user_id, st, sid)
    toggle_copy_ai(_scope_type_from_st(copy_st), copy_sid)
    await _show_settings(callback.message, user_id, st, sid, back)
    await callback.answer()


async def _show_blacklist(
    message: types.Message, user_id: int, st: str, sid: str, back: str
) -> None:
    user_id = _panel_uid(user_id, st, sid)
    copy_st, copy_sid = _copy_settings_scope(user_id, st, sid)
    words = get_copy_blacklist(user_id, _scope_type_from_st(copy_st), copy_sid)
    kb = get_copy_blacklist_keyboard(st, sid, back, words)
    text = (
        "🚫 <b>Чорний список слів/фраз</b>\n\n"
        "Слова та фрази, які видаляються з текстів скопійованих постів.\n\n"
        f"Зараз у списку: <b>{len(words)}</b>"
    )
    try:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("cpy_stbl:"))
async def open_blacklist_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_st_sid_back(callback.data, "cpy_stbl:")
    if not parsed:
        await callback.answer()
        return
    st, sid, back = parsed
    if not _user_owns_scope(callback.from_user.id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    await _show_blacklist(callback.message, callback.from_user.id, st, sid, back)
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_stbladd:"))
async def blacklist_add_start_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_st_sid_back(callback.data, "cpy_stbladd:")
    if not parsed:
        await callback.answer()
        return
    st, sid, back = parsed
    if not _user_owns_scope(callback.from_user.id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    await state.set_state(CopyChannelSettings.waiting_for_blacklist_word)
    await state.update_data(cpy_stg_st=st, cpy_stg_sid=sid, cpy_stg_back=back)
    kb = get_copy_blacklist_add_keyboard(st, sid, back)
    await callback.message.edit_text(
        "➕ <b>Додавання слова/фрази в чорний список</b>\n\n"
        "Введіть слово або фразу:",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(StateFilter(CopyChannelSettings.waiting_for_blacklist_word))
async def blacklist_add_word_msg(message: types.Message, state: FSMContext) -> None:
    data = await state.get_data()
    st = data.get("cpy_stg_st", "c")
    sid = data.get("cpy_stg_sid", "")
    back = data.get("cpy_stg_back", "cpy")
    word = (message.text or "").strip()
    user_id = message.from_user.id
    await state.clear()
    if not _user_owns_scope(user_id, st, sid):
        await message.answer("❌ Немає доступу.")
        return
    user_id = _panel_uid(user_id, st, sid)
    if not word:
        await message.answer("❌ Слово не може бути порожнім.")
        return
    copy_st, copy_sid = _copy_settings_scope(user_id, st, sid)
    ok = add_copy_blacklist_word(user_id, _scope_type_from_st(copy_st), copy_sid, word)
    if ok:
        await message.answer(
            f"✅ Слово <b>{html.escape(word)}</b> додано.", parse_mode="HTML"
        )
    else:
        await message.answer("ℹ️ Це слово вже є у списку.")
    words = get_copy_blacklist(user_id, _scope_type_from_st(copy_st), copy_sid)
    kb = get_copy_blacklist_keyboard(st, sid, back, words)
    await message.answer(
        f"🚫 <b>Чорний список слів/фраз</b>\n\nЗараз у списку: <b>{len(words)}</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("cpy_stblrm:"))
async def blacklist_remove_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    parts = callback.data.removeprefix("cpy_stblrm:").split(":", 3)
    if len(parts) < 4:
        await callback.answer()
        return
    word_id, st, sid, back = int(parts[0]), parts[1], parts[2], parts[3]
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)
    word = get_copy_blacklist_word_by_id(word_id, user_id=user_id)
    remove_copy_blacklist_word(word_id, user_id=user_id)
    if word:
        await callback.answer(f"✅ «{word}» видалено")
    else:
        await callback.answer()
    await _show_blacklist(callback.message, user_id, st, sid, back)


@router.callback_query(F.data.startswith("cpy_stblclr:"))
async def blacklist_clear_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_st_sid_back(callback.data, "cpy_stblclr:")
    if not parsed:
        await callback.answer()
        return
    st, sid, back = parsed
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)
    copy_st, copy_sid = _copy_settings_scope(user_id, st, sid)
    clear_copy_blacklist(user_id, _scope_type_from_st(copy_st), copy_sid)
    await callback.answer("✅ Список очищено")
    await _show_blacklist(callback.message, user_id, st, sid, back)


def _parse_copy_donor_callback(data: str) -> tuple[str, int, int] | None:
    if data.startswith("cpy_df:"):
        rest, scope_type = data.removeprefix("cpy_df:"), SCOPE_FOLDER
    elif data.startswith("cpy_dc:"):
        rest, scope_type = data.removeprefix("cpy_dc:"), SCOPE_CHANNEL
    else:
        return None
    try:
        sid_s, did_s = rest.rsplit(":", 1)
        return scope_type, int(sid_s), int(did_s)
    except ValueError:
        return None


def _donor_target_channels(user_id: int, st: str, scope_id: int) -> list[int]:
    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    return get_mirror_publish_target_channel_ids(user_id, scope_type, int(scope_id))


def _donor_watermark_status(user_id: int, donor_id: int, channel_ids: list[int]) -> str:
    if not channel_ids:
        return "немає каналу призначення"
    own = [
        cid
        for cid in channel_ids
        if has_watermark(user_id, str(cid), str(donor_id))
    ]
    if own and len(own) == len(channel_ids):
        return "свій знак"
    if own:
        return f"свій знак на {len(own)} з {len(channel_ids)} каналів"
    if any(has_watermark(user_id, str(cid), "manual") for cid in channel_ids):
        return "знак каналу"
    return "немає"


async def _show_donor_card(
    message: types.Message,
    user_id: int,
    st: str,
    scope_id: int,
    donor_channel_id: int,
    row_d,
) -> None:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from texts import Copy

    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    sid = str(scope_id)
    donor_title = html.escape((row_d[1] or str(donor_channel_id)).strip())
    donor_url = telegram_tme_chat_url(donor_channel_id)
    is_active = bool(row_d[3]) if len(row_d) > 3 else True
    status = (row_d[4] if len(row_d) > 4 else "active") or "active"
    status_ua = {
        "active": "Активний",
        "disabled": "Вимкнений",
        "error": "Помилка",
    }.get(str(status), str(status))
    donor_words = get_copy_donor_blacklist(
        user_id, scope_type, scope_id, donor_channel_id
    )
    targets = _donor_target_channels(user_id, st, scope_id)
    wm_status = _donor_watermark_status(user_id, donor_channel_id, targets)
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text="Відкрити в Telegram",
                url=donor_url,
                icon_custom_emoji_id=Icon.link,
            )
        ],
        [
            InlineKeyboardButton(
                text=Copy.donor_disable if is_active else Copy.donor_enable,
                callback_data=f"cpy_dtog:{st}:{scope_id}:{donor_channel_id}",
                icon_custom_emoji_id=Icon.ok if not is_active else Icon.cancel,
            )
        ],
        [
            InlineKeyboardButton(
                text=f"Чорний список донора ({len(donor_words)})",
                callback_data=f"cpy_dbl:{st}:{scope_id}:{donor_channel_id}",
                icon_custom_emoji_id=Icon.notes,
            )
        ],
        [
            InlineKeyboardButton(
                text=Copy.watermark,
                callback_data=f"cpy_dwm:{st}:{scope_id}:{donor_channel_id}",
                icon_custom_emoji_id=Icon.ok if wm_status.startswith("свій") else Icon.frame,
            )
        ],
    ]
    if len(targets) == 1:
        cid = str(targets[0])
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.emoji_prefix,
                    callback_data=f"cse|m|{cid}|cpy",
                    icon_custom_emoji_id=Icon.spark,
                ),
                InlineKeyboardButton(
                    text=Copy.autosign,
                    callback_data=f"auto_signature_settings_{cid}|cpy",
                    icon_custom_emoji_id=Icon.sign,
                ),
            ]
        )
    elif targets:
        for cid in targets:
            ch = get_channel_by_id(int(cid), user_id=user_id)
            title = ((ch[2] if ch else str(cid)) or str(cid))[:40]
            rows.append(
                [
                    InlineKeyboardButton(
                        text=title,
                        callback_data=f"channel_settings_{cid}",
                        icon_custom_emoji_id=Icon.channel,
                    )
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(
                text="Параметри копіювання",
                callback_data=f"cpy_stg:{st}:{sid}:cpy",
                icon_custom_emoji_id=Icon.settings,
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.donor_remove,
                callback_data=f"cpy_drm:{st}:{scope_id}:{donor_channel_id}",
                icon_custom_emoji_id=Icon.trash,
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="Назад",
                callback_data=f"cpy_mg:{st}:{scope_id}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    kb = InlineKeyboardMarkup(inline_keyboard=rows)
    target_lines = []
    for cid in targets:
        ch = get_channel_by_id(int(cid), user_id=user_id)
        target_lines.append(html.escape((ch[2] if ch else str(cid)) or str(cid)))
    targets_html = ", ".join(target_lines) if target_lines else "немає"
    text = (
        f"{E.channel} <b>Донор:</b> <a href=\"{html.escape(donor_url, quote=True)}\">{donor_title}</a>\n"
        f"<code>id {donor_channel_id}</code>\n\n"
        f"Статус: <b>{status_ua}</b> ({'увімкнено' if is_active else 'вимкнено'} у парсері)\n"
        f"Чорний список цього донора: <b>{len(donor_words)}</b>\n"
        f"Водяний знак: <b>{html.escape(wm_status)}</b>\n"
        f"Канали призначення: <b>{targets_html}</b>\n\n"
        "<i>ШІ, звук і пауза — спільні для папки або каналу. "
        "Емодзі й автопідпис застосовуються до каналу призначення.</i>"
    )
    try:
        await message.edit_text(
            text,
            reply_markup=kb,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except TelegramBadRequest:
        await message.answer(
            text,
            reply_markup=kb,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )


@router.callback_query((F.data.startswith("cpy_df:")) | (F.data.startswith("cpy_dc:")))
async def copy_donor_click_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_copy_donor_callback(callback.data or "")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id, donor_channel_id = parsed
    user_id = callback.from_user.id
    st = "f" if scope_type == SCOPE_FOLDER else "c"
    sid = str(scope_id)

    if not _user_owns_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)

    donors = list_copy_donors(user_id, scope_type, scope_id)
    row_d = next((d for d in donors if int(d[0]) == int(donor_channel_id)), None)
    if not row_d:
        await callback.answer("Донор не знайдено", show_alert=True)
        return

    await _show_donor_card(
        callback.message, user_id, st, scope_id, donor_channel_id, row_d
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_dtog:"))
async def copy_donor_toggle_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    raw = (callback.data or "").removeprefix("cpy_dtog:")
    try:
        st, sid_s, did_s = raw.split(":", 2)
        scope_id, donor_id = int(sid_s), int(did_s)
    except ValueError:
        await callback.answer()
        return
    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, str(scope_id)):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, scope_id)
    new_state = toggle_copy_donor_active(user_id, scope_type, scope_id, donor_id)
    if new_state is None:
        await callback.answer("Не знайдено", show_alert=True)
        return
    await callback.answer("Увімкнено" if new_state else "Вимкнено")
    # Re-open manage list (stable); user can tap donor again for details
    callback_data_backup = callback.data
    try:
        # aiogram CallbackQuery.data is typically assignable on the instance
        callback.data = f"cpy_mg:{st}:{scope_id}"
        await copy_manage_back_cb(callback, state)
    finally:
        callback.data = callback_data_backup


@router.callback_query(F.data.startswith("cpy_drm:"))
async def copy_donor_remove_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    raw = (callback.data or "").removeprefix("cpy_drm:")
    try:
        st, sid_s, did_s = raw.split(":", 2)
        scope_id, donor_id = int(sid_s), int(did_s)
    except ValueError:
        await callback.answer()
        return
    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, str(scope_id)):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, scope_id)
    ok = remove_copy_donor(user_id, scope_type, scope_id, donor_id)
    await callback.answer("Видалено" if ok else "Не знайдено", show_alert=not ok)
    if ok:
        callback.data = f"cpy_mg:{st}:{scope_id}"
        await copy_manage_back_cb(callback, state)


@router.callback_query(F.data.startswith("cpy_mg:"))
async def copy_manage_back_cb(callback: types.CallbackQuery, state: FSMContext) -> None:
    raw = (callback.data or "").removeprefix("cpy_mg:")
    try:
        st, sid_s = raw.split(":", 1)
        scope_id = int(sid_s)
    except ValueError:
        await callback.answer()
        return
    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    user_id = callback.from_user.id
    if not _user_owns_scope(user_id, st, str(scope_id)):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, scope_id)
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
    txt = format_manage_html(user_id, scope_type, scope_id)
    try:
        await callback.message.edit_text(
            text=txt,
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=get_copy_manage_keyboard(
                scope_type,
                scope_id,
                user_id=user_id,
                back_callback=back_callback,
            ),
        )
    except TelegramBadRequest:
        pass
    await callback.answer()


async def navigate_copy_unified_for_channel(
    message: types.Message, user_id: int, channel_id: int
) -> None:
    """Із підменю (емодзі, автопідпис…) повернути єдиний екран налаштувань, відкритий із «Копіювання»."""
    cid = str(channel_id)
    if not _user_owns_scope(user_id, "c", cid):
        return
    await _show_settings(message, user_id, "c", cid, "cpy")


def _parse_donor_bl(data: str, prefix: str) -> tuple[str, int, int] | None:
    raw = (data or "").removeprefix(prefix)
    parts = raw.split(":")
    if len(parts) != 3:
        return None
    st, sid, did = parts
    if st not in ("f", "c"):
        return None
    try:
        return st, int(sid), int(did)
    except ValueError:
        return None


def _owns_donor_scope(user_id: int, st: str, scope_id: int) -> bool:
    return _user_owns_scope(user_id, st, str(scope_id))


async def _show_donor_blacklist(message, user_id: int, st: str, sid: int, donor_id: int) -> None:
    user_id = _panel_uid(user_id, st, sid)
    scope_type = _scope_type_from_st(st)
    words = get_copy_donor_blacklist(user_id, scope_type, sid, donor_id)
    kb = get_copy_donor_blacklist_keyboard(st, str(sid), str(donor_id), words)
    text = (
        "🚫 <b>Чорний список донора</b>\n\n"
        "Ці фрази вирізаються лише з постів цього донора.\n\n"
        f"Зараз у списку: <b>{len(words)}</b>"
    )
    try:
        await message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    except TelegramBadRequest:
        await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.startswith("cpy_dbl:"))
async def donor_blacklist_open(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_donor_bl(callback.data or "", "cpy_dbl:")
    if not parsed:
        await callback.answer()
        return
    st, sid, donor_id = parsed
    if not _owns_donor_scope(callback.from_user.id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    await state.clear()
    await _show_donor_blacklist(callback.message, callback.from_user.id, st, sid, donor_id)
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_dbladd:"))
async def donor_blacklist_add(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_donor_bl(callback.data or "", "cpy_dbladd:")
    if not parsed:
        await callback.answer()
        return
    st, sid, donor_id = parsed
    if not _owns_donor_scope(callback.from_user.id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    await state.set_state(CopyChannelSettings.waiting_for_donor_blacklist_word)
    await state.update_data(cpy_dbl_st=st, cpy_dbl_sid=sid, cpy_dbl_donor=donor_id)
    await callback.message.edit_text(
        "➕ <b>Фраза для чорного списку донора</b>\n\nВведіть слово або фразу:",
        reply_markup=get_copy_donor_blacklist_add_keyboard(st, str(sid), str(donor_id)),
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(StateFilter(CopyChannelSettings.waiting_for_donor_blacklist_word))
async def donor_blacklist_add_msg(message: types.Message, state: FSMContext) -> None:
    data = await state.get_data()
    st = data.get("cpy_dbl_st", "f")
    sid = int(data.get("cpy_dbl_sid") or 0)
    donor_id = int(data.get("cpy_dbl_donor") or 0)
    word = (message.text or "").strip()
    user_id = message.from_user.id
    await state.clear()
    if not sid or not donor_id or not _owns_donor_scope(user_id, st, sid):
        await message.answer("❌ Немає доступу.")
        return
    user_id = _panel_uid(user_id, st, sid)
    if not word:
        await message.answer("❌ Слово не може бути порожнім.")
        return
    ok = add_copy_donor_blacklist_word(
        user_id, _scope_type_from_st(st), sid, donor_id, word
    )
    await message.answer(
        f"✅ Фразу <b>{html.escape(word)}</b> додано."
        if ok
        else "ℹ️ Ця фраза вже є у списку.",
        parse_mode="HTML",
    )
    words = get_copy_donor_blacklist(user_id, _scope_type_from_st(st), sid, donor_id)
    await message.answer(
        f"🚫 <b>Чорний список донора</b>\n\nЗараз у списку: <b>{len(words)}</b>",
        reply_markup=get_copy_donor_blacklist_keyboard(st, str(sid), str(donor_id), words),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("cpy_dblrm:"))
async def donor_blacklist_remove(callback: types.CallbackQuery, state: FSMContext) -> None:
    parts = (callback.data or "").removeprefix("cpy_dblrm:").split(":")
    if len(parts) != 4:
        await callback.answer()
        return
    try:
        word_id, st, sid, donor_id = int(parts[0]), parts[1], int(parts[2]), int(parts[3])
    except ValueError:
        await callback.answer()
        return
    if not _owns_donor_scope(callback.from_user.id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(callback.from_user.id, st, sid)
    word = get_copy_donor_blacklist_word_by_id(word_id, user_id=user_id)
    remove_copy_donor_blacklist_word(word_id, user_id=user_id)
    await callback.answer(f"✅ «{word}» видалено" if word else "Видалено")
    await _show_donor_blacklist(callback.message, callback.from_user.id, st, sid, donor_id)


@router.callback_query(F.data.startswith("cpy_dblclr:"))
async def donor_blacklist_clear(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_donor_bl(callback.data or "", "cpy_dblclr:")
    if not parsed:
        await callback.answer()
        return
    st, sid, donor_id = parsed
    if not _owns_donor_scope(callback.from_user.id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(callback.from_user.id, st, sid)
    clear_copy_donor_blacklist(
        user_id, _scope_type_from_st(st), sid, donor_id
    )
    await callback.answer("✅ Список очищено")
    await _show_donor_blacklist(callback.message, callback.from_user.id, st, sid, donor_id)


def _parse_donor_wm(data: str, prefix: str) -> tuple[str, int, int, int | None] | None:
    raw = (data or "").removeprefix(prefix)
    parts = raw.split(":")
    if prefix == "cpy_dwch:":
        if len(parts) != 4:
            return None
        st, sid, did, cid = parts
        if st not in ("f", "c"):
            return None
        try:
            return st, int(sid), int(did), int(cid)
        except ValueError:
            return None
    if len(parts) != 3:
        return None
    st, sid, did = parts
    if st not in ("f", "c"):
        return None
    try:
        return st, int(sid), int(did), None
    except ValueError:
        return None


def _donor_watermark_nav_id(st: str, scope_id: int) -> int:
    return 3 if st == "c" else -int(scope_id)


async def _open_donor_watermark(
    callback: types.CallbackQuery,
    *,
    user_id: int,
    st: str,
    scope_id: int,
    donor_id: int,
    channel_id: int,
) -> None:
    from handlers.client_handlers.watermark_handlers import (
        watermark_nav_back,
        watermark_nav_back_text,
    )
    from keyboards.client_keyboards.watermark_keyboards import (
        get_watermark_management_keyboard,
    )

    targets = _donor_target_channels(user_id, st, scope_id)
    if int(channel_id) not in {int(x) for x in targets}:
        await callback.answer("Канал не належить цьому копіюванню.", show_alert=True)
        return
    cid = str(channel_id)
    did = str(donor_id)
    nav = _donor_watermark_nav_id(st, scope_id)
    exists = has_watermark(user_id, cid, did)
    fallback = has_watermark(user_id, cid, "manual")
    ch = get_channel_by_id(int(channel_id), user_id=user_id)
    title = html.escape((ch[2] if ch else cid) or cid)
    if exists:
        text = (
            f"{E.water} <b>Водяний знак донора</b>\n\n"
            f"Канал: <b>{title}</b>\n"
            "✅ Свій знак цього донора активний.\n\nОберіть дію:"
        )
    elif fallback:
        text = (
            f"{E.water} <b>Водяний знак донора</b>\n\n"
            f"Канал: <b>{title}</b>\n"
            "Свого знака немає — копії візьмуть знак каналу.\n"
            "Можна додати окремий знак саме для цього донора."
        )
    else:
        text = (
            f"{E.water} <b>Водяний знак донора</b>\n\n"
            f"Канал: <b>{title}</b>\n"
            "❌ Водяний знак не встановлено.\n\nОберіть дію:"
        )
    keyboard = get_watermark_management_keyboard(
        cid,
        did,
        nav,
        exists,
        back_callback=watermark_nav_back(cid, nav, did),
        back_text=watermark_nav_back_text(nav, did),
    )
    await callback.message.edit_text(text, reply_markup=keyboard, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_dwm:"))
async def donor_watermark_open(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_donor_wm(callback.data or "", "cpy_dwm:")
    if not parsed:
        await callback.answer()
        return
    st, sid, donor_id, _cid = parsed
    user_id = callback.from_user.id
    if not _owns_donor_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)
    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    donors = list_copy_donors(user_id, scope_type, sid)
    if not any(int(d[0]) == int(donor_id) for d in donors):
        await callback.answer("Донор не знайдено", show_alert=True)
        return
    await state.clear()
    targets = _donor_target_channels(user_id, st, sid)
    if not targets:
        await callback.answer("Спочатку додайте канал призначення.", show_alert=True)
        return
    if len(targets) == 1:
        await _open_donor_watermark(
            callback,
            user_id=user_id,
            st=st,
            scope_id=sid,
            donor_id=donor_id,
            channel_id=int(targets[0]),
        )
        return
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    rows = []
    for cid in targets:
        ch = get_channel_by_id(int(cid), user_id=user_id)
        title = ((ch[2] if ch else str(cid)) or str(cid))[:40]
        own = has_watermark(user_id, str(cid), str(donor_id))
        rows.append(
            [
                InlineKeyboardButton(
                    text=title,
                    callback_data=f"cpy_dwch:{st}:{sid}:{donor_id}:{cid}",
                    icon_custom_emoji_id=Icon.ok if own else Icon.frame,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="Назад",
                callback_data=f"cpy_d{'f' if st == 'f' else 'c'}:{sid}:{donor_id}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    await callback.message.edit_text(
        f"{E.water} <b>Водяний знак донора</b>\n\nОберіть канал призначення:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_dwch:"))
async def donor_watermark_channel(callback: types.CallbackQuery, state: FSMContext) -> None:
    parsed = _parse_donor_wm(callback.data or "", "cpy_dwch:")
    if not parsed or parsed[3] is None:
        await callback.answer()
        return
    st, sid, donor_id, channel_id = parsed
    user_id = callback.from_user.id
    if not _owns_donor_scope(user_id, st, sid):
        await callback.answer("❌ Немає доступу", show_alert=True)
        return
    user_id = _panel_uid(user_id, st, sid)
    await state.clear()
    await _open_donor_watermark(
        callback,
        user_id=user_id,
        st=st,
        scope_id=sid,
        donor_id=donor_id,
        channel_id=int(channel_id),
    )

