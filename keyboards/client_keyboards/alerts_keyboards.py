from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from content.alert_regions import all_regions, region_names
from texts import Btn
from utils.ui_emoji import Icon


def get_alerts_main_keyboard(channel_id: int | str, settings: dict) -> InlineKeyboardMarkup:
    cid = str(channel_id)
    active = settings.get("status") == "active"
    parse_all = settings.get("parse_all")
    rows = [
        [
            InlineKeyboardButton(
                text="Регіони",
                callback_data=f"alerts_regions_{cid}",
                icon_custom_emoji_id=Icon.pin,
            ),
            InlineKeyboardButton(
                text=("Парсити всі: увімкнено" if parse_all else "Парсити всі: вимкнено"),
                callback_data=f"alerts_toggle_parse_all_{cid}",
                icon_custom_emoji_id=Icon.ok if parse_all else Icon.cancel,
            ),
        ],
        [
            InlineKeyboardButton(
                text="Жовта тривога",
                callback_data=f"alerts_yellow_text_{cid}",
                icon_custom_emoji_id=Icon.warn,
            ),
            InlineKeyboardButton(
                text="Червона тривога",
                callback_data=f"alerts_red_text_{cid}",
                icon_custom_emoji_id=Icon.cancel,
            ),
        ],
        [
            InlineKeyboardButton(
                text="Відбій",
                callback_data=f"alerts_end_text_{cid}",
                icon_custom_emoji_id=Icon.ok,
            ),
            InlineKeyboardButton(
                text="Пост збору",
                callback_data=f"alerts_collection_text_{cid}",
                icon_custom_emoji_id=Icon.megaphone,
            ),
        ],
        [
            InlineKeyboardButton(
                text="Напрямок (шаблон)",
                callback_data=f"alerts_direction_text_{cid}",
                icon_custom_emoji_id=Icon.link,
            ),
        ],
        [
            InlineKeyboardButton(
                text=(
                    "Напрями з каналу: увімкнено"
                    if settings.get("direction_copy")
                    else "Напрями з каналу: вимкнено"
                ),
                callback_data=f"alerts_toggle_direction_copy_{cid}",
                icon_custom_emoji_id=Icon.ok if settings.get("direction_copy") else Icon.cancel,
            ),
        ],
        [
            InlineKeyboardButton(
                text=(
                    "Тривоги: увімкнені (натисніть щоб призупинити)"
                    if active
                    else "Тривоги: вимкнені (натисніть щоб увімкнути)"
                ),
                callback_data=f"alerts_toggle_status_{cid}",
                icon_custom_emoji_id=Icon.ok if active else Icon.cancel,
            ),
        ],
        [
            InlineKeyboardButton(
                text="Інструкція",
                callback_data=f"alerts_help_{cid}",
                icon_custom_emoji_id=Icon.info,
            )
        ],
        [
            InlineKeyboardButton(
                text="Видалити налаштування",
                callback_data=f"alerts_delete_{cid}",
                icon_custom_emoji_id=Icon.trash,
            )
        ],
        [
            InlineKeyboardButton(
                text="До каналу",
                icon_custom_emoji_id=Icon.settings,
                callback_data=f"channel_settings_{channel_id}",
            )
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_alerts_regions_keyboard(channel_id: int | str, selected: list[str]) -> InlineKeyboardMarkup:
    cid = str(channel_id)
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for code in all_regions:
        on = code in selected
        name = region_names.get(code, code)
        row.append(
            InlineKeyboardButton(
                text=name[:14],
                callback_data=f"alerts_toggle_region_{cid}_{code}",
                icon_custom_emoji_id=Icon.ok if on else Icon.cancel,
            )
        )
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton(
                text="Усі",
                callback_data=f"alerts_select_all_regions_{cid}",
                icon_custom_emoji_id=Icon.ok,
            ),
            InlineKeyboardButton(
                text="Очистити",
                callback_data=f"alerts_clear_regions_{cid}",
                icon_custom_emoji_id=Icon.trash,
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text="Зберегти",
                callback_data=f"alerts_save_regions_{cid}",
                icon_custom_emoji_id=Icon.ok,
            ),
            InlineKeyboardButton(
                text=Btn.back,
                callback_data=f"alerts_manage_{cid}",
                icon_custom_emoji_id=Icon.back,
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_alerts_text_keyboard(channel_id: int | str, kind: str, has_text: bool) -> InlineKeyboardMarkup:
    cid = str(channel_id)
    rows = [
        [
            InlineKeyboardButton(
                text="Задати повідомлення",
                callback_data=f"alerts_edit_text_{cid}_{kind}",
                icon_custom_emoji_id=Icon.sign,
            )
        ],
    ]
    if has_text:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Видалити",
                    callback_data=f"alerts_clear_text_{cid}_{kind}",
                    icon_custom_emoji_id=Icon.trash,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data=f"alerts_manage_{cid}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_alerts_text_input_cancel_keyboard(channel_id: int | str, kind: str) -> InlineKeyboardMarkup:
    """Одна кнопка «Скасувати» = вихід з вводу + назад у меню тексту цього типу."""
    cid = str(channel_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Btn.cancel,
                    callback_data=f"alerts_{kind}_text_{cid}",
                    icon_custom_emoji_id=Icon.cancel,
                )
            ]
        ]
    )
