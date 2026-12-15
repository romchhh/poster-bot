"""Inline + reply keyboards for AI-асистент."""

from __future__ import annotations

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from texts import Btn, ChatGPT, Settings
from utils.chatgpt_service import SCENARIOS
from utils.ui_emoji import Icon


def get_chatgpt_hub_keyboard(*, has_last: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=ChatGPT.new_chat,
                callback_data="cgpt_new",
                icon_custom_emoji_id=Icon.spark,
            )
        ],
    ]
    if has_last:
        rows.append(
            [
                InlineKeyboardButton(
                    text=ChatGPT.continue_chat,
                    callback_data="cgpt_continue",
                    icon_custom_emoji_id=Icon.chat,
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text=ChatGPT.scenarios,
                    callback_data="cgpt_scen",
                    icon_custom_emoji_id=Icon.list,
                ),
                InlineKeyboardButton(
                    text=ChatGPT.prompts,
                    callback_data="cgpt_prompts",
                    icon_custom_emoji_id=Icon.doc,
                ),
            ],
            [
                InlineKeyboardButton(
                    text=ChatGPT.sessions,
                    callback_data="cgpt_sessions",
                    icon_custom_emoji_id=Icon.folder,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.to_main,
                    callback_data="cgpt_main",
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_scenarios_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    keys = list(SCENARIOS.keys())
    for i in range(0, len(keys), 2):
        chunk = keys[i : i + 2]
        row = []
        for k in chunk:
            row.append(
                InlineKeyboardButton(
                    text=SCENARIOS[k]["title"],
                    callback_data=f"cgpt_scen_{k}",
                )
            )
        rows.append(row)
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data="cgpt_hub",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_sessions_keyboard(sessions: list[dict]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for s in sessions:
        title = (s.get("title") or "Чат")[:36]
        n = int(s.get("messages") or 0)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{title} · {n}",
                    callback_data=f"cgpt_open_{int(s['id'])}",
                    icon_custom_emoji_id=Icon.chat,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data="cgpt_hub",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_prompts_keyboard(
    builtins: list[dict],
    customs: list[dict],
    *,
    can_add: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if builtins:
        rows.append(
            [
                InlineKeyboardButton(
                    text="— Пресети SkyPost —",
                    callback_data="cgpt_noop",
                )
            ]
        )
        for p in builtins:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"✨ {p['title'][:40]}",
                        callback_data=f"cgpt_pr_{int(p['id'])}",
                    )
                ]
            )
    if customs:
        rows.append(
            [
                InlineKeyboardButton(
                    text="— Мої промпти —",
                    callback_data="cgpt_noop",
                )
            ]
        )
        for p in customs:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=str(p["title"])[:40],
                        callback_data=f"cgpt_pr_{int(p['id'])}",
                        icon_custom_emoji_id=Icon.star if p.get("is_favorite") else Icon.doc,
                    ),
                    InlineKeyboardButton(
                        text="Видалити",
                        callback_data=f"cgpt_prd_{int(p['id'])}",
                        icon_custom_emoji_id=Icon.trash,
                    ),
                ]
            )
    if can_add:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Новий промпт",
                    callback_data="cgpt_pr_add",
                    icon_custom_emoji_id=Icon.add,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data="cgpt_hub",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_chat_reply_keyboard() -> ReplyKeyboardMarkup:
    scen_row1 = [
        KeyboardButton(text=SCENARIOS["rewrite"]["title"]),
        KeyboardButton(text=SCENARIOS["heads"]["title"]),
        KeyboardButton(text=SCENARIOS["post"]["title"]),
    ]
    scen_row2 = [
        KeyboardButton(text=SCENARIOS["short"]["title"]),
        KeyboardButton(text=SCENARIOS["proof"]["title"]),
        KeyboardButton(text=SCENARIOS["ideas"]["title"]),
    ]
    scen_row3 = [
        KeyboardButton(text=SCENARIOS["uk"]["title"]),
        KeyboardButton(text=SCENARIOS["en"]["title"]),
        KeyboardButton(text=SCENARIOS["improve"]["title"]),
    ]
    return ReplyKeyboardMarkup(
        keyboard=[
            scen_row1,
            scen_row2,
            scen_row3,
            [
                KeyboardButton(
                    text=ChatGPT.end_chat,
                    icon_custom_emoji_id=Icon.cancel,
                ),
                KeyboardButton(
                    text=ChatGPT.hub,
                    icon_custom_emoji_id=Icon.spark,
                ),
            ],
            [
                KeyboardButton(
                    text=Settings.to_main,
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_assistant_stop_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=ChatGPT.stop,
                    callback_data="cgpt_stop",
                    icon_custom_emoji_id=Icon.cancel,
                )
            ]
        ]
    )


def get_assistant_actions_keyboard(
    session_id: int,
    *,
    show_apply_pending: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=ChatGPT.save_prompt,
                callback_data=f"cgpt_save_{session_id}",
                icon_custom_emoji_id=Icon.doc,
            ),
            InlineKeyboardButton(
                text=ChatGPT.regenerate,
                callback_data=f"cgpt_regen_{session_id}",
                icon_custom_emoji_id=Icon.refresh,
            ),
        ]
    ]
    if show_apply_pending:
        rows.append(
            [
                InlineKeyboardButton(
                    text=ChatGPT.apply_pending,
                    callback_data=f"cgpt_apply_{session_id}",
                    icon_custom_emoji_id=Icon.ok,
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_prompt_detail_keyboard(prompt_id: int, *, builtin: bool) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text="Запустити з цим промптом",
                callback_data=f"cgpt_prrun_{prompt_id}",
                icon_custom_emoji_id=Icon.ok,
            )
        ]
    ]
    if not builtin:
        rows.append(
            [
                InlineKeyboardButton(
                    text="Обране",
                    callback_data=f"cgpt_prf_{prompt_id}",
                    icon_custom_emoji_id=Icon.star,
                ),
                InlineKeyboardButton(
                    text="Видалити",
                    callback_data=f"cgpt_prd_{prompt_id}",
                    icon_custom_emoji_id=Icon.trash,
                ),
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data="cgpt_prompts",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
