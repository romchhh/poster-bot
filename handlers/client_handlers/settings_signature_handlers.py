"""Settings: auto-signatures (multiple per channel + default)."""

from utils.ui_emoji import E, Icon
from aiogram import Router, F, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from app.runtime import bot
import asyncio
import html
import re
from keyboards.client_keyboards.settings_keyboards import (
    get_auto_signature_create_keyboard,
    get_auto_signature_manage_keyboard,
    get_auto_signature_save_keyboard,
    get_auto_signatures_list_keyboard,
    get_back_to_auto_signature_keyboard,
)
from database_functions.client_db import get_user_language
from database_functions.channels_db import get_channel_by_id
from database_functions.auto_signatures_db import (
    add_auto_signature,
    delete_auto_signature,
    get_auto_signature_by_id,
    get_auto_signatures,
    get_channel_auto_sig_settings,
    set_channel_auto_sig_manual_posting,
    set_default_auto_signature,
    update_auto_signature,
)
from texts import Settings
from states.client_states import AutoSignatureSettings
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from utils.message_html import safe_truncate_html
from utils.entity_parser import convert_entities_to_html
from handlers.client_handlers.settings_account_handlers import (
    generate_signature_name_from_text,
)

router = Router()
auto_signature_data = {}
_AUTO_SIG_CPY_SUFFIX = "|cpy"
_CHANNEL_ID_RE = re.compile(r"^-?\d+$")


def _strip_auto_sig_cpy(callback_data: str) -> tuple[str, bool]:
    if callback_data.endswith(_AUTO_SIG_CPY_SUFFIX):
        return (callback_data[: -len(_AUTO_SIG_CPY_SUFFIX)], True)
    return (callback_data, False)


def _parse_channel_id(raw: str) -> int | None:
    """Telegram channel ids are negative — не використовувати str.isdigit()."""
    value = (raw or "").strip()
    if not _CHANNEL_ID_RE.fullmatch(value):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _sig_is_default(row) -> bool:
    return bool(row[6]) if row and len(row) > 6 else False


def _list_screen_content(
    channel_id: int,
    user_id: int,
    user_language: str = "uk",
    *,
    from_copy_manage: bool = False,
):
    channel_info = get_channel_by_id(channel_id, user_id=user_id)
    if not channel_info:
        return None
    channel_title = channel_info[2]
    channel_link = channel_info[4] if len(channel_info) > 4 and channel_info[4] else "#"
    escaped_channel_title = html.escape(channel_title)
    signatures = get_auto_signatures(channel_id)
    manual_on = bool(
        get_channel_auto_sig_settings(channel_id).get("manual_posting")
    )
    manual_line = (
        f"✅ <b>{Settings.autosign_manual_on}</b>\n"
        "<i>Бот дописує дефолтний підпис до постів, опублікованих не через SkyPost.</i>"
        if manual_on
        else (
            f"☑️ <b>{Settings.autosign_manual_off}</b>\n"
            "<i>Підпис лише для постів через бота. Увімкніть — і для ручних публікацій.</i>"
        )
    )
    if not signatures:
        text = (
            f"{E.sign} <b>АВТОПІДПИСИ</b>\n\n"
            f"{E.channel} Канал: <a href=\"{channel_link}\">{escaped_channel_title}</a>\n\n"
            "Поки немає підписів.\n"
            "Додайте перший — він стане дефолтним."
        )
        keyboard = get_auto_signature_create_keyboard(
            channel_id,
            from_copy_manage=from_copy_manage,
            manual_posting=manual_on,
            show_manual=False,
        )
        return text, keyboard

    lines = []
    for row in signatures:
        name = html.escape((row[2] or "Автопідпис").strip() or "Автопідпис")
        mark = "⭐ " if _sig_is_default(row) else "• "
        preview = safe_truncate_html(row[3] or "", 80)
        lines.append(f"{mark}<b>{name}</b>\n{preview}")
    text = (
        f"{E.sign} <b>АВТОПІДПИСИ</b>\n\n"
        f"{E.channel} Канал: <a href=\"{channel_link}\">{escaped_channel_title}</a>\n\n"
        + "\n\n".join(lines)
        + f"\n\n{manual_line}\n\n"
        "<i>⭐ — дефолтний (ручні пости + формат каналу). "
        "У створенні поста можна обрати будь-який.</i>"
    )
    keyboard = get_auto_signatures_list_keyboard(
        channel_id,
        signatures,
        from_copy_manage=from_copy_manage,
        manual_posting=manual_on,
    )
    return text, keyboard


def _auto_signature_manage_screen_content(
    signature_id: int,
    user_id: int,
    user_language: str = "uk",
    *,
    from_copy_manage: bool = False,
):
    signature_info = get_auto_signature_by_id(signature_id)
    if not signature_info:
        return None
    _sig_id, channel_id, signature_name, signature_text, _enabled, *_rest = signature_info
    is_default = _sig_is_default(signature_info)
    channel_info = get_channel_by_id(channel_id, user_id=user_id)
    if not channel_info:
        return None
    channel_title = channel_info[2]
    channel_link = channel_info[4] if len(channel_info) > 4 and channel_info[4] else "#"
    display_text = safe_truncate_html(signature_text)
    escaped_channel_title = html.escape(channel_title)
    default_line = (
        f"⭐ <b>{Settings.autosign_default}</b>"
        if is_default
        else f"<i>Не дефолтний — можна призначити.</i>"
    )
    message_text = (
        f"{E.sign} <b>{html.escape(signature_name or 'Автопідпис')}</b>\n\n"
        f"{E.channel} Канал: <a href=\"{channel_link}\">{escaped_channel_title}</a>\n"
        f"{default_line}\n\n"
        f"💬 <b>Прев'ю:</b>\n{display_text}"
    )
    keyboard = get_auto_signature_manage_keyboard(
        signature_id,
        channel_id,
        from_copy_manage=from_copy_manage,
        is_default=is_default,
    )
    return message_text, keyboard


async def _edit_auto_signature_screen(
    callback: types.CallbackQuery, text: str, reply_markup
) -> bool:
    try:
        await callback.message.edit_text(
            text=text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except TelegramBadRequest as e:
        if "message is not modified" in (e.message or "").lower():
            await callback.answer()
            return False
        raise
    return True


@router.callback_query(F.data.startswith("auto_signature_settings_"))
async def auto_signature_settings(callback: types.CallbackQuery, state: FSMContext):
    base, from_copy = _strip_auto_sig_cpy(callback.data)
    channel_id = _parse_channel_id(base.removeprefix("auto_signature_settings_"))
    if channel_id is None:
        await callback.answer("❌ Некоректні дані")
        return
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    await state.update_data(auto_sig_from_copy=from_copy)
    payload = _list_screen_content(
        channel_id, user_id, user_language, from_copy_manage=from_copy
    )
    if not payload:
        await callback.answer("❌ Канал не знайдено")
        return
    message_text, keyboard = payload
    if await _edit_auto_signature_screen(callback, message_text, keyboard):
        await callback.answer()


@router.callback_query(F.data.startswith("auto_signature_manage_"))
async def auto_signature_manage(callback: types.CallbackQuery, state: FSMContext):
    base, from_copy = _strip_auto_sig_cpy(callback.data)
    m = re.fullmatch(r"auto_signature_manage_(\d+)", base)
    if not m:
        await callback.answer("❌ Некоректні дані")
        return
    signature_id = int(m.group(1))
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    await state.update_data(auto_sig_from_copy=from_copy)
    payload = _auto_signature_manage_screen_content(
        signature_id, user_id, user_language, from_copy_manage=from_copy
    )
    if not payload:
        await callback.answer("❌ Автопідпис не знайдено")
        return
    message_text, keyboard = payload
    if await _edit_auto_signature_screen(callback, message_text, keyboard):
        await callback.answer()


@router.callback_query(F.data.startswith("auto_signature_manual_"))
async def auto_signature_toggle_manual(callback: types.CallbackQuery, state: FSMContext):
    """Увімкнути/вимкнути автопідпис на пости, опубліковані не через бота."""
    base, from_copy = _strip_auto_sig_cpy(callback.data)
    channel_id = _parse_channel_id(base.removeprefix("auto_signature_manual_"))
    if channel_id is None:
        await callback.answer("❌ Некоректні дані")
        return
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    await state.update_data(auto_sig_from_copy=from_copy)

    channel_info = get_channel_by_id(channel_id, user_id=user_id)
    if not channel_info:
        await callback.answer("❌ Канал не знайдено", show_alert=True)
        return

    signatures = get_auto_signatures(channel_id)
    if not signatures:
        await callback.answer(
            "Спочатку додайте текст автопідпису",
            show_alert=True,
        )
        return

    current = bool(get_channel_auto_sig_settings(channel_id).get("manual_posting"))
    set_channel_auto_sig_manual_posting(channel_id, not current)
    payload = _list_screen_content(
        channel_id, user_id, user_language, from_copy_manage=from_copy
    )
    if not payload:
        await callback.answer()
        return
    message_text, keyboard = payload
    if await _edit_auto_signature_screen(callback, message_text, keyboard):
        await callback.answer(
            "Увімкнено для ручних постів" if not current else "Вимкнено для ручних постів"
        )


@router.callback_query(F.data.startswith("auto_signature_default_"))
async def auto_signature_set_default(callback: types.CallbackQuery, state: FSMContext):
    base, from_copy = _strip_auto_sig_cpy(callback.data)
    m = re.fullmatch(r"auto_signature_default_(\d+)_(-?\d+)", base)
    if not m:
        await callback.answer("❌ Некоректні дані")
        return
    signature_id = int(m.group(1))
    channel_id = int(m.group(2))
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    await state.update_data(auto_sig_from_copy=from_copy)
    if not set_default_auto_signature(channel_id, signature_id):
        await callback.answer("❌ Не вдалося призначити", show_alert=True)
        return
    payload = _auto_signature_manage_screen_content(
        signature_id, user_id, user_language, from_copy_manage=from_copy
    )
    if not payload:
        await callback.answer("❌ Автопідпис не знайдено")
        return
    message_text, keyboard = payload
    if await _edit_auto_signature_screen(callback, message_text, keyboard):
        await callback.answer("⭐ Дефолтний")


@router.callback_query(F.data.startswith("auto_signature_create_"))
async def auto_signature_create(callback: types.CallbackQuery, state: FSMContext):
    base, from_copy = _strip_auto_sig_cpy(callback.data)
    channel_id = _parse_channel_id(base.removeprefix("auto_signature_create_"))
    if channel_id is None:
        await callback.answer("❌ Некоректні дані")
        return
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    await state.update_data(
        auto_sig_from_copy=from_copy, auto_sig_channel_id=channel_id
    )
    auto_signature_data[user_id] = {"channel_id": channel_id}
    create_text_prompts = {
        "uk": f"{E.sign} <b>НОВИЙ АВТОПІДПИС</b>\n\nВведіть текст автопідпису:"
    }
    await callback.message.edit_text(
        text=create_text_prompts.get(user_language, create_text_prompts["uk"]),
        parse_mode="HTML",
        reply_markup=get_back_to_auto_signature_keyboard(
            channel_id, from_copy_manage=from_copy
        ),
    )
    await state.set_state(AutoSignatureSettings.waiting_for_text)
    await callback.answer()


@router.callback_query(F.data.startswith("auto_signature_edit_"))
async def auto_signature_edit(callback: types.CallbackQuery, state: FSMContext):
    base, from_copy = _strip_auto_sig_cpy(callback.data)
    m = re.fullmatch(r"auto_signature_edit_(\d+)_(-?\d+)", base)
    if not m:
        await callback.answer("❌ Некоректні дані")
        return
    signature_id = int(m.group(1))
    channel_id = int(m.group(2))
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    await state.update_data(
        auto_sig_from_copy=from_copy, auto_sig_channel_id=channel_id
    )
    signature_info = get_auto_signature_by_id(signature_id)
    if not signature_info:
        await callback.answer("❌ Автопідпис не знайдено")
        return
    signature_name = signature_info[2]
    signature_text = signature_info[3]
    auto_signature_data[user_id] = {
        "channel_id": channel_id,
        "signature_id": signature_id,
        "name": signature_name,
        "text": signature_text,
        "is_editing": True,
    }
    preview_text = safe_truncate_html(signature_text)
    edit_text_prompts = {
        "uk": (
            f"{E.sign} <b>РЕДАГУВАННЯ АВТОПІДПИСУ</b>\n\n"
            f"💬 <b>Поточний текст:</b>\n{preview_text}\n\n"
            "Введіть новий текст автопідпису:"
        )
    }
    await callback.message.edit_text(
        text=edit_text_prompts.get(user_language, edit_text_prompts["uk"]),
        parse_mode="HTML",
        reply_markup=get_back_to_auto_signature_keyboard(
            channel_id, from_copy_manage=from_copy
        ),
        disable_web_page_preview=True,
    )
    await state.set_state(AutoSignatureSettings.waiting_for_text)
    await callback.answer()


@router.callback_query(
    F.data.startswith("auto_signature_delete_")
    & ~F.data.startswith("auto_signature_delete_confirmed_")
    & ~F.data.startswith("auto_signature_delete_confirm_")
)
async def auto_signature_delete(callback: types.CallbackQuery, state: FSMContext):
    base, from_copy = _strip_auto_sig_cpy(callback.data)
    m = re.fullmatch(r"auto_signature_delete_(\d+)", base)
    if not m:
        await callback.answer("❌ Некоректні дані")
        return
    signature_id = int(m.group(1))
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    await state.update_data(auto_sig_from_copy=from_copy)
    signature_info = get_auto_signature_by_id(signature_id)
    if not signature_info:
        await callback.answer("❌ Автопідпис не знайдено")
        return
    channel_id = signature_info[1]
    signature_name = signature_info[2]
    confirm_texts = {
        "uk": {
            "title": "❗️ Підтвердження видалення",
            "message": f"Видалити автопідпис «{html.escape(signature_name)}»?",
            "confirm": "Так, видалити",
            "cancel": "Ні, скасувати",
        }
    }
    text = confirm_texts.get(user_language, confirm_texts["uk"])
    sfx = _AUTO_SIG_CPY_SUFFIX if from_copy else ""
    keyboard = [
        [
            InlineKeyboardButton(
                text=text["confirm"],
                callback_data=f"auto_signature_delete_confirmed_{signature_id}{sfx}",
                icon_custom_emoji_id=Icon.trash,
            ),
            InlineKeyboardButton(
                text=text["cancel"],
                callback_data=f"auto_signature_manage_{signature_id}{sfx}",
                icon_custom_emoji_id=Icon.cancel,
            ),
        ]
    ]
    await callback.message.edit_text(
        f"{text['title']}\n\n{text['message']}",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("auto_signature_delete_confirmed_"))
async def auto_signature_delete_confirmed(
    callback: types.CallbackQuery, state: FSMContext
):
    base, from_copy = _strip_auto_sig_cpy(callback.data)
    m = re.fullmatch(r"auto_signature_delete_confirmed_(\d+)", base)
    if not m:
        await callback.answer("❌ Некоректні дані")
        return
    signature_id = int(m.group(1))
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    await state.update_data(auto_sig_from_copy=from_copy)
    signature_info = get_auto_signature_by_id(signature_id)
    if not signature_info:
        await callback.answer("❌ Автопідпис не знайдено")
        return
    channel_id = signature_info[1]
    delete_auto_signature(signature_id)
    payload = _list_screen_content(
        channel_id, user_id, user_language, from_copy_manage=from_copy
    )
    if not payload:
        await callback.answer("❌ Канал не знайдено")
        return
    message_text, keyboard = payload
    await callback.message.edit_text(
        text=message_text,
        parse_mode="HTML",
        reply_markup=keyboard,
        disable_web_page_preview=True,
    )
    await callback.answer("✅ Видалено")


@router.message(AutoSignatureSettings.waiting_for_text)
async def auto_signature_text_received(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    user_language = get_user_language(user_id) or "uk"
    signature_text = (message.text or message.caption or "").strip()
    ents = message.entities or message.caption_entities
    try:
        await bot.delete_message(chat_id=message.chat.id, message_id=message.message_id)
    except Exception:
        pass
    if not signature_text:
        error_msg = await message.answer("❌ Текст не може бути порожнім")
        await asyncio.sleep(3)
        try:
            await bot.delete_message(
                chat_id=message.chat.id, message_id=error_msg.message_id
            )
        except Exception:
            pass
        return
    if ents:
        signature_text_html = convert_entities_to_html(signature_text, ents)
    else:
        signature_text_html = html.escape(signature_text)
    auto_generated_name = generate_signature_name_from_text(signature_text_html)
    fsm_data = await state.get_data()
    draft = dict(auto_signature_data.get(user_id) or {})
    if not draft.get("channel_id"):
        draft["channel_id"] = fsm_data.get("auto_sig_channel_id")
    if not draft.get("channel_id"):
        await message.answer("❌ Сесію втрачено. Відкрийте автопідпис знову.")
        await state.clear()
        return
    draft["text"] = signature_text_html
    draft["name"] = auto_generated_name
    auto_signature_data[user_id] = draft
    await state.update_data(auto_sig_draft=draft)
    preview_text = safe_truncate_html(signature_text_html)
    is_editing = bool(draft.get("is_editing"))
    if is_editing:
        confirmation_tpl = (
            f"{E.sign} <b>Підтвердження оновлення</b>\n\n"
            "💬 <b>Прев'ю автопідпису:</b>\n{text}\n\n❓ Зберегти зміни?"
        )
    else:
        confirmation_tpl = (
            "✅ <b>Підтвердження збереження</b>\n\n"
            "💬 <b>Прев'ю автопідпису:</b>\n{text}\n\n❓ Зберегти автопідпис?"
        )
    confirmation_text = confirmation_tpl.format(text=preview_text)
    keyboard = get_auto_signature_save_keyboard()
    await message.answer(
        text=confirmation_text,
        parse_mode="HTML",
        reply_markup=keyboard,
        disable_web_page_preview=True,
    )
    await state.set_state(AutoSignatureSettings.confirming_save)


@router.callback_query(F.data == "auto_signature_save")
async def auto_signature_save(callback: types.CallbackQuery, state: FSMContext):
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    fsm_data = await state.get_data()
    from_copy_manage = bool(fsm_data.get("auto_sig_from_copy", False))
    data = auto_signature_data.get(user_id) or fsm_data.get("auto_sig_draft")
    if not data or not data.get("channel_id") or not data.get("text"):
        await callback.answer("❌ Дані втрачено, спробуйте ще раз", show_alert=True)
        return
    channel_id = data["channel_id"]
    signature_name = data.get("name") or "Автопідпис"
    signature_text = data["text"]
    is_editing = data.get("is_editing", False)
    signature_id = data.get("signature_id")
    try:
        if is_editing and signature_id:
            success = update_auto_signature(
                signature_id, signature_name, signature_text
            )
            if not success:
                success = bool(
                    add_auto_signature(channel_id, signature_name, signature_text)
                )
        else:
            success = bool(
                add_auto_signature(channel_id, signature_name, signature_text)
            )
    except Exception as exc:
        print(f"auto_signature_save error: {exc}")
        await callback.answer("❌ Помилка при збереженні", show_alert=True)
        return
    if success:
        success_text = (
            "✅ <b>Автопідпис оновлено!</b>"
            if is_editing
            else "✅ <b>Автопідпис створено!</b>"
        )
        await callback.message.edit_text(text=success_text, parse_mode="HTML")
        auto_signature_data.pop(user_id, None)
        await state.clear()
        await asyncio.sleep(0.8)
        payload = _list_screen_content(
            channel_id, user_id, user_language, from_copy_manage=from_copy_manage
        )
        if not payload:
            await callback.answer("❌ Канал не знайдено")
            return
        message_text, keyboard = payload
        await callback.message.edit_text(
            text=message_text,
            parse_mode="HTML",
            reply_markup=keyboard,
            disable_web_page_preview=True,
        )
        await callback.answer()
    else:
        await callback.answer("❌ Помилка при збереженні", show_alert=True)


@router.callback_query(F.data == "auto_signature_cancel")
async def auto_signature_cancel(callback: types.CallbackQuery, state: FSMContext):
    user_id = callback.from_user.id
    user_language = get_user_language(user_id) or "uk"
    fsm_data = await state.get_data()
    from_copy_manage = bool(fsm_data.get("auto_sig_from_copy", False))
    draft = auto_signature_data.get(user_id) or fsm_data.get("auto_sig_draft") or {}
    channel_id = draft.get("channel_id") or fsm_data.get("auto_sig_channel_id")
    auto_signature_data.pop(user_id, None)
    if not channel_id:
        await state.clear()
        await callback.answer("❌ Дані втрачено", show_alert=True)
        return
    await state.clear()
    payload = _list_screen_content(
        channel_id, user_id, user_language, from_copy_manage=from_copy_manage
    )
    if not payload:
        await callback.answer("❌ Канал не знайдено")
        return
    message_text, keyboard = payload
    await callback.message.edit_text(
        text=message_text,
        parse_mode="HTML",
        reply_markup=keyboard,
        disable_web_page_preview=True,
    )
    await callback.answer("Скасовано")
