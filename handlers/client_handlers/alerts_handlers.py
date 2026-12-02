from __future__ import annotations

import json

from aiogram import F, Router, types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import MessageEntity

from content.alert_regions import all_regions, region_names
from database_functions.alerts_db import (
    add_channel_alerts_settings,
    delete_channel_alerts_settings,
    get_channel_alerts_settings,
    update_channel_alerts_parse_all,
    update_channel_alerts_regions,
    update_channel_alerts_status,
    update_channel_alerts_text,
)
from database_functions.channels_db import get_channel_by_id
from keyboards.client_keyboards.alerts_keyboards import (
    get_alerts_main_keyboard,
    get_alerts_regions_keyboard,
    get_alerts_text_keyboard,
)
from states.client_states import AlertsStates
from utils.entity_parser import convert_entities_to_html

router = Router()

_TEXT_KINDS = {
    "yellow": (
        "yellow_alert_text",
        "yellow_alert_entities",
        AlertsStates.waiting_yellow_text,
        "жовтої тривоги",
    ),
    "red": (
        "red_alert_text",
        "red_alert_entities",
        AlertsStates.waiting_red_text,
        "червоної тривоги",
    ),
    "end": ("end_alert_text", "end_alert_entities", AlertsStates.waiting_end_text, "відбою"),
    "direction": (
        "direction_alert_text",
        "direction_alert_entities",
        AlertsStates.waiting_direction_text,
        "напрямку",
    ),
    "collection": (
        "collection_text",
        "collection_entities",
        AlertsStates.waiting_collection_text,
        "збору",
    ),
    # legacy fallback (старі канали з «початком»)
    "start": ("start_alert_text", "start_alert_entities", AlertsStates.waiting_start_text, "початку"),
}


def _entities_from_message(message: types.Message) -> str | None:
    ents = message.entities or message.caption_entities
    if not ents:
        return None
    data = []
    for entity in ents:
        item = {
            "type": str(entity.type).split(".")[-1],
            "offset": entity.offset,
            "length": entity.length,
        }
        if entity.url:
            item["url"] = entity.url
        if entity.custom_emoji_id:
            item["custom_emoji_id"] = entity.custom_emoji_id
        data.append(item)
    return json.dumps(data, ensure_ascii=False)


def _settings_summary(settings: dict) -> str:
    if settings.get("parse_all"):
        regions_text = f"Усі області ({len(all_regions)})"
    elif settings.get("regions"):
        names = [region_names.get(c, c) for c in settings["regions"]]
        regions_text = ", ".join(names[:4]) + (f" (+{len(names) - 4})" if len(names) > 4 else "")
    else:
        regions_text = "Не обрано"

    status = "🟢 Активно" if settings.get("status") == "active" else "⏸ Призупинено"
    parse_all = "✅ Парсити всі" if settings.get("parse_all") else "☑️ Парсити всі"

    def preview(key: str, entities_key: str) -> str:
        raw = settings.get(key) or ""
        if not raw:
            return "—"
        ent = settings.get(entities_key)
        if ent:
            try:
                entities_data = json.loads(ent)
                entities = [
                    MessageEntity(
                        type=e["type"],
                        offset=e["offset"],
                        length=e["length"],
                        **{k: v for k, v in e.items() if k in ("url", "custom_emoji_id")},
                    )
                    for e in entities_data
                ]
                return convert_entities_to_html(raw, entities)
            except Exception:
                pass
        return raw[:200]

    yellow_preview = preview("yellow_alert_text", "yellow_alert_entities")
    if yellow_preview == "—" and settings.get("start_alert_text"):
        yellow_preview = preview("start_alert_text", "start_alert_entities") + " <i>(legacy)</i>"
    red_preview = preview("red_alert_text", "red_alert_entities")
    if red_preview == "—" and settings.get("start_alert_text"):
        red_preview = preview("start_alert_text", "start_alert_entities") + " <i>(legacy)</i>"

    return (
        f"🚨 <b>Тривоги</b> · {settings.get('channel_title', '')}\n\n"
        f"<b>Статус:</b> {status}\n<b>{parse_all}</b>\n"
        f"<b>Області підписки:</b> {regions_text}\n"
        f"<i>Пости йдуть по громадах/районах API (жовта / червона окремо).</i>\n\n"
        f"<b>🟡 Жовта:</b> {yellow_preview}\n"
        f"<b>🔴 Червона:</b> {red_preview}\n"
        f"<b>✅ Відбій:</b> {preview('end_alert_text', 'end_alert_entities')}\n"
        f"<b>Напрямок:</b> {preview('direction_alert_text', 'direction_alert_entities')}\n"
        f"<b>Збір (кожні 30 хв):</b> {preview('collection_text', 'collection_entities')}"
    )


async def _ensure_settings(user_id: int, channel_id: str) -> dict | None:
    settings = get_channel_alerts_settings(user_id, channel_id)
    if settings:
        return settings
    row = get_channel_by_id(int(channel_id), user_id)
    if not row:
        return None
    title = row[1]
    link = row[3] or f"https://t.me/c/{str(channel_id).replace('-100', '')}"
    if not add_channel_alerts_settings(user_id, channel_id, title, link):
        return None
    return get_channel_alerts_settings(user_id, channel_id)


@router.callback_query(F.data.startswith("alerts_manage_"))
async def alerts_manage(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    channel_id = callback.data.removeprefix("alerts_manage_")
    user_id = callback.from_user.id
    settings = await _ensure_settings(user_id, channel_id)
    if not settings:
        await callback.answer("❌ Канал не знайдено", show_alert=True)
        return
    text = _settings_summary(settings)
    kb = get_alerts_main_keyboard(channel_id, settings)
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data.startswith("alerts_toggle_status_"))
async def alerts_toggle_status(callback: types.CallbackQuery, state: FSMContext):
    channel_id = callback.data.removeprefix("alerts_toggle_status_")
    user_id = callback.from_user.id
    settings = get_channel_alerts_settings(user_id, channel_id)
    if not settings:
        await callback.answer("❌ Немає налаштувань")
        return
    new_status = "paused" if settings["status"] == "active" else "active"
    update_channel_alerts_status(user_id, channel_id, new_status)
    await alerts_manage(callback, state)


@router.callback_query(F.data.startswith("alerts_delete_"))
async def alerts_delete(callback: types.CallbackQuery, state: FSMContext):
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from utils.ui_emoji import Icon

    channel_id = callback.data.removeprefix("alerts_delete_")
    user_id = callback.from_user.id
    delete_channel_alerts_settings(user_id, channel_id)
    await state.clear()
    await callback.message.edit_text(
        "🗑 Налаштування тривог видалено.",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="◀️ До каналу",
                        icon_custom_emoji_id=Icon.settings,
                        callback_data=f"channel_settings_{channel_id}",
                    )
                ]
            ]
        ),
    )
    await callback.answer("Видалено")


@router.callback_query(F.data.startswith("alerts_toggle_parse_all_"))
async def alerts_toggle_parse_all(callback: types.CallbackQuery, state: FSMContext):
    channel_id = callback.data.removeprefix("alerts_toggle_parse_all_")
    user_id = callback.from_user.id
    settings = get_channel_alerts_settings(user_id, channel_id)
    if not settings:
        await callback.answer("❌ Немає налаштувань")
        return
    update_channel_alerts_parse_all(user_id, channel_id, not settings.get("parse_all"))
    await alerts_manage(callback, state)


@router.callback_query(F.data.startswith("alerts_regions_"))
async def alerts_regions_menu(callback: types.CallbackQuery, state: FSMContext):
    channel_id = callback.data.removeprefix("alerts_regions_")
    user_id = callback.from_user.id
    settings = get_channel_alerts_settings(user_id, channel_id)
    if not settings:
        await callback.answer("❌ Немає налаштувань")
        return
    await state.update_data(alerts_channel_id=channel_id, temp_regions=list(settings.get("regions") or []))
    kb = get_alerts_regions_keyboard(channel_id, settings.get("regions") or [])
    await callback.message.edit_text(
        "🌍 <b>Регіони</b>\n\nОберіть області (або увімкніть «Парсити всі» в меню).",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


def _split_channel_suffix(rest: str) -> tuple[str, str]:
    idx = rest.find("_")
    if idx < 0:
        return rest, ""
    return rest[:idx], rest[idx + 1 :]


@router.callback_query(F.data.startswith("alerts_toggle_region_"))
async def alerts_toggle_region(callback: types.CallbackQuery, state: FSMContext):
    rest = callback.data.removeprefix("alerts_toggle_region_")
    channel_id, region = _split_channel_suffix(rest)
    if not region:
        await callback.answer("❌ Помилка даних")
        return
    data = await state.get_data()
    current = list(data.get("temp_regions") or [])
    if region in current:
        current.remove(region)
    else:
        current.append(region)
    await state.update_data(temp_regions=current, alerts_channel_id=channel_id)
    await callback.message.edit_reply_markup(reply_markup=get_alerts_regions_keyboard(channel_id, current))
    await callback.answer()


@router.callback_query(F.data.startswith("alerts_select_all_regions_"))
async def alerts_select_all_regions(callback: types.CallbackQuery, state: FSMContext):
    channel_id = callback.data.removeprefix("alerts_select_all_regions_")
    await state.update_data(temp_regions=list(all_regions), alerts_channel_id=channel_id)
    await callback.message.edit_reply_markup(reply_markup=get_alerts_regions_keyboard(channel_id, all_regions))
    await callback.answer()


@router.callback_query(F.data.startswith("alerts_clear_regions_"))
async def alerts_clear_regions(callback: types.CallbackQuery, state: FSMContext):
    channel_id = callback.data.removeprefix("alerts_clear_regions_")
    await state.update_data(temp_regions=[], alerts_channel_id=channel_id)
    await callback.message.edit_reply_markup(reply_markup=get_alerts_regions_keyboard(channel_id, []))
    await callback.answer()


@router.callback_query(F.data.startswith("alerts_save_regions_"))
async def alerts_save_regions(callback: types.CallbackQuery, state: FSMContext):
    channel_id = callback.data.removeprefix("alerts_save_regions_")
    user_id = callback.from_user.id
    data = await state.get_data()
    regions = data.get("temp_regions") or []
    if update_channel_alerts_regions(user_id, channel_id, regions):
        await callback.answer("✅ Збережено")
    else:
        await callback.answer("❌ Помилка збереження")
    await alerts_manage(callback, state)


def _text_menu_handler(kind: str):
    prefix = f"alerts_{kind}_text_"

    async def handler(callback: types.CallbackQuery, state: FSMContext):
        channel_id = callback.data.removeprefix(prefix)
        user_id = callback.from_user.id
        settings = get_channel_alerts_settings(user_id, channel_id)
        if not settings:
            await callback.answer("❌ Немає налаштувань")
            return
        text_key, ent_key, _, label = _TEXT_KINDS[kind]
        current = settings.get(text_key) or "—"
        kb = get_alerts_text_keyboard(channel_id, kind, bool(settings.get(text_key)))
        await callback.message.edit_text(
            f"<b>Текст {label}</b>\n\nПоточний:\n{current}",
            reply_markup=kb,
            parse_mode="HTML",
        )
        await callback.answer()

    return handler


for _k in ("yellow", "red", "end", "direction", "collection", "start"):
    router.callback_query.register(_text_menu_handler(_k), F.data.startswith(f"alerts_{_k}_text_"))


@router.callback_query(F.data.startswith("alerts_edit_text_"))
async def alerts_edit_text(callback: types.CallbackQuery, state: FSMContext):
    channel_id, kind = _split_channel_suffix(callback.data.removeprefix("alerts_edit_text_"))
    if kind not in _TEXT_KINDS:
        await callback.answer("❌ Невідомий тип")
        return
    _, _, st, label = _TEXT_KINDS[kind]
    await state.update_data(alerts_channel_id=channel_id, alerts_text_kind=kind)
    await state.set_state(st)
    await callback.message.edit_text(
        f"✏️ Надішліть текст для <b>{label}</b>.\n\n"
        "Плейсхолдери:\n"
        "<code>{region_name}</code> — громада/район/область з API\n"
        "<code>{oblast_name}</code> — область підписки\n"
        "<code>{region_type}</code> — область/район/громада\n"
        "<code>{alert_types}</code> — типи тривог\n"
        "<code>{danger_level}</code> — жовта / червона",
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("alerts_clear_text_"))
async def alerts_clear_text(callback: types.CallbackQuery, state: FSMContext):
    channel_id, kind = _split_channel_suffix(callback.data.removeprefix("alerts_clear_text_"))
    if kind not in _TEXT_KINDS:
        await callback.answer("❌")
        return
    update_channel_alerts_text(callback.from_user.id, channel_id, kind, None, None)
    await callback.answer("Видалено")
    await alerts_manage(callback, state)


async def _save_text_message(message: types.Message, state: FSMContext):
    data = await state.get_data()
    channel_id = data.get("alerts_channel_id")
    kind = data.get("alerts_text_kind")
    if not channel_id or kind not in _TEXT_KINDS:
        await message.answer("❌ Сесію втрачено")
        await state.clear()
        return
    text = message.text or message.caption or ""
    entities = _entities_from_message(message)
    if update_channel_alerts_text(message.from_user.id, channel_id, kind, text, entities):
        await message.answer("✅ Збережено")
        settings = get_channel_alerts_settings(message.from_user.id, channel_id)
        if settings:
            await message.answer(
                _settings_summary(settings),
                reply_markup=get_alerts_main_keyboard(channel_id, settings),
                parse_mode="HTML",
            )
    else:
        await message.answer("❌ Не вдалося зберегти")
    await state.clear()


for _k, (_, _, st, _) in _TEXT_KINDS.items():
    router.message.register(_save_text_message, StateFilter(st))