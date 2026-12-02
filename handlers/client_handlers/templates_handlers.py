"""Template Media ULTRA — CRUD + pick in approve."""

from __future__ import annotations

import html

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database_functions.billing_db import denial
from database_functions.channels_db import get_channel_by_id
from database_functions.templates_db import (
    delete_template,
    list_templates_for_channel,
    upsert_template,
)
from states.client_states import TemplateMediaStates
from texts import Btn, Settings
from utils.ui_emoji import E, Icon

router = Router()


def _templates_kb(channel_id: int, items: list[dict]) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text="➕ Додати шаблон",
                callback_data=f"tpl_add_{channel_id}",
                icon_custom_emoji_id=Icon.add,
            )
        ]
    ]
    for t in items:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{t['display_name']} ({t['template_key']})",
                    callback_data=f"tpl_view_{t['id']}",
                ),
                InlineKeyboardButton(
                    text="🗑",
                    callback_data=f"tpl_del_{t['id']}_{channel_id}",
                ),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data=f"channel_settings_{channel_id}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("tpl_ch_"))
async def templates_channel_menu(callback: types.CallbackQuery, state: FSMContext):
    channel_id = int(callback.data.removeprefix("tpl_ch_"))
    reason = denial(callback.from_user.id, "editors")
    if reason:
        await callback.answer(
            "Template Media доступний на ULTRA.", show_alert=True
        )
        return
    ch = get_channel_by_id(channel_id, user_id=callback.from_user.id)
    if not ch:
        await callback.answer("Немає доступу", show_alert=True)
        return
    items = list_templates_for_channel(channel_id)
    title = html.escape(ch[2] or str(channel_id))
    await callback.message.edit_text(
        f"{E.art} <b>{Settings.templates}</b>\n\n"
        f"Канал: <b>{title}</b>\n"
        f"Шаблонів: <b>{len(items)}</b>\n\n"
        "Ключ (тема/персона) + медіа. У апруві можна обрати ключ для підстановки.",
        parse_mode="HTML",
        reply_markup=_templates_kb(channel_id, items),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("tpl_add_"))
async def templates_add_start(callback: types.CallbackQuery, state: FSMContext):
    if denial(callback.from_user.id, "editors"):
        await callback.answer("ULTRA only", show_alert=True)
        return
    channel_id = int(callback.data.removeprefix("tpl_add_"))
    await state.set_state(TemplateMediaStates.waiting_key)
    await state.update_data(tpl_channel_id=channel_id)
    await callback.message.answer(
        "Введіть <b>ключ</b> шаблону (латиниця/цифри, напр. <code>war</code>, <code>zelensky</code>):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(TemplateMediaStates.waiting_key, F.text)
async def templates_key(message: types.Message, state: FSMContext):
    key = (message.text or "").strip().lower()
    if not key or len(key) > 40 or " " in key:
        await message.answer("Ключ без пробілів, до 40 символів.")
        return
    await state.update_data(tpl_key=key, tpl_name=key)
    await state.set_state(TemplateMediaStates.waiting_media)
    await message.answer("Надішліть фото (або документ-зображення) для цього ключа:")


@router.message(TemplateMediaStates.waiting_media, F.photo)
async def templates_media_photo(message: types.Message, state: FSMContext):
    data = await state.get_data()
    channel_id = data.get("tpl_channel_id")
    key = data.get("tpl_key")
    if not channel_id or not key:
        await state.clear()
        return
    file_id = message.photo[-1].file_id
    ok = upsert_template(
        user_id=message.from_user.id,
        channel_id=int(channel_id),
        template_key=key,
        display_name=str(data.get("tpl_name") or key),
        media_type="photo",
        media_file_id=file_id,
    )
    await state.clear()
    await message.answer(
        f"{'✅' if ok else '❌'} Шаблон <code>{html.escape(key)}</code> збережено.",
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("tpl_del_"))
async def templates_delete(callback: types.CallbackQuery, state: FSMContext):
    rest = callback.data.removeprefix("tpl_del_")
    tid_s, ch_s = rest.split("_", 1)
    ok = delete_template(int(tid_s), callback.from_user.id)
    await callback.answer("Видалено" if ok else "Помилка")
    callback.data = f"tpl_ch_{ch_s}"
    await templates_channel_menu(callback, state)
