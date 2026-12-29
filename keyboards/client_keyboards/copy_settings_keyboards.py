"""Copy / channel-scope settings keyboards (markup only)."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from texts import Btn, Copy
from utils.ui_emoji import Icon


def _back_btn(st: str, sid: str, back: str) -> list[InlineKeyboardButton]:
    if back == "chs":
        return [
            InlineKeyboardButton(
                text=Copy.back_to_channel_summary,
                callback_data=f"channel_settings_{sid}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    if back == "sfp":
        return [
            InlineKeyboardButton(
                text=Copy.back_to_folders_short,
                callback_data=f"settings_folder_panel:{sid}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    return [
        InlineKeyboardButton(
            text=Copy.back_to_copy,
            callback_data=f"cpy_mg:{st}:{sid}",
            icon_custom_emoji_id=Icon.back,
        )
    ]


def get_channel_scope_settings_keyboard(
    st: str,
    sid: str,
    back: str,
    settings: dict,
    *,
    user_id: int | None,
    show_pause_row: bool,
    emoji_configured: bool,
    autopodpis_configured: bool,
    watermark_configured: bool,
    folder_channels: list[tuple[str, str, bool, bool]] | None = None,
) -> InlineKeyboardMarkup:
    bell = settings.get("bell", True)
    paused = settings.get("paused", False)
    ai = settings.get("ai_rewrite", False)

    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=Copy.sound_on if bell else Copy.sound_off,
                callback_data=f"cpy_stbell:{st}:{sid}:{back}",
                icon_custom_emoji_id=Icon.bell if bell else Icon.bell_off,
            )
        ]
    ]

    if show_pause_row:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.start_copy if paused else Copy.pause_copy,
                    callback_data=f"cpy_stpause:{st}:{sid}:{back}",
                    icon_custom_emoji_id=Icon.ok if paused else Icon.cancel,
                )
            ]
        )

    if st == "c":
        cid = sid
        cpy_sfx = "|cpy" if back == "cpy" else ""
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.emoji_prefix_ok if emoji_configured else Copy.emoji_prefix,
                    callback_data=f"cse|m|{cid}{cpy_sfx}",
                    icon_custom_emoji_id=Icon.ok if emoji_configured else Icon.spark,
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.autosign_ok if autopodpis_configured else Copy.autosign,
                    callback_data=f"auto_signature_settings_{cid}{cpy_sfx}",
                    icon_custom_emoji_id=Icon.ok if autopodpis_configured else Icon.sign,
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.ai_rewrite,
                callback_data=f"cpy_stai:{st}:{sid}:{back}",
                icon_custom_emoji_id=Icon.robot if ai else Icon.cancel,
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.blacklist,
                callback_data=f"cpy_stbl:{st}:{sid}:{back}",
                icon_custom_emoji_id=Icon.lock,
            )
        ]
    )

    if st == "c" and user_id is not None:
        cid = sid
        wm_nav = 2 if back == "chs" else 0
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.watermark_ok if watermark_configured else Copy.watermark,
                    callback_data=f"ch_wm|{cid}|{wm_nav}",
                    icon_custom_emoji_id=Icon.ok if watermark_configured else Icon.frame,
                )
            ]
        )

    if st == "f" and folder_channels:
        cpy_sfx = "|cpy" if back == "cpy" else ""
        if len(folder_channels) == 1:
            cid, _title, emoji_ok, autosign_ok = folder_channels[0]
            rows.append(
                [
                    InlineKeyboardButton(
                        text=Copy.emoji_prefix_ok if emoji_ok else Copy.emoji_prefix,
                        callback_data=f"cse|m|{cid}{cpy_sfx}",
                        icon_custom_emoji_id=Icon.ok if emoji_ok else Icon.spark,
                    )
                ]
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=Copy.autosign_ok if autosign_ok else Copy.autosign,
                        callback_data=f"auto_signature_settings_{cid}{cpy_sfx}",
                        icon_custom_emoji_id=Icon.ok if autosign_ok else Icon.sign,
                    )
                ]
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text=Copy.watermark,
                        callback_data=f"ch_wm|{cid}|0",
                        icon_custom_emoji_id=Icon.frame,
                    )
                ]
            )
        else:
            for cid, title, emoji_ok, autosign_ok in folder_channels:
                label = (title or cid)[:40]
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=label,
                            callback_data=f"channel_settings_{cid}",
                            icon_custom_emoji_id=Icon.ok if (emoji_ok or autosign_ok) else Icon.channel,
                        )
                    ]
                )

    rows.append(_back_btn(st, sid, back))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_copy_blacklist_keyboard(
    st: str, sid: str, back: str, words: list[tuple[int, str]]
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=wtxt,
                callback_data=f"cpy_stblrm:{wid}:{st}:{sid}:{back}",
                icon_custom_emoji_id=Icon.cancel,
            )
        ]
        for wid, wtxt in words
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.add_word,
                callback_data=f"cpy_stbladd:{st}:{sid}:{back}",
                icon_custom_emoji_id=Icon.add,
            )
        ]
    )
    if words:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.clear_list,
                    callback_data=f"cpy_stblclr:{st}:{sid}:{back}",
                    icon_custom_emoji_id=Icon.trash,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.back_to_channel_settings,
                callback_data=f"cpy_stg:{st}:{sid}:{back}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _donor_word_label(word: str) -> str:
    compact = " ".join((word or "").split())
    return compact[:48] + ("…" if len(compact) > 48 else "")


def get_copy_donor_blacklist_keyboard(
    st: str, sid: str, donor_id: str, words: list[tuple[int, str]]
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=_donor_word_label(wtxt) or "фраза",
                callback_data=f"cpy_dblrm:{wid}:{st}:{sid}:{donor_id}",
                icon_custom_emoji_id=Icon.cancel,
            )
        ]
        for wid, wtxt in words
    ]
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.add_word,
                callback_data=f"cpy_dbladd:{st}:{sid}:{donor_id}",
                icon_custom_emoji_id=Icon.add,
            )
        ]
    )
    if words:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.clear_list,
                    callback_data=f"cpy_dblclr:{st}:{sid}:{donor_id}",
                    icon_custom_emoji_id=Icon.trash,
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
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_copy_donor_blacklist_add_keyboard(
    st: str, sid: str, donor_id: str
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Btn.cancel,
                    callback_data=f"cpy_dbl:{st}:{sid}:{donor_id}",
                    icon_custom_emoji_id=Icon.cancel,
                )
            ]
        ]
    )


def get_copy_blacklist_add_keyboard(st: str, sid: str, back: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Btn.cancel,
                    callback_data=f"cpy_stbl:{st}:{sid}:{back}",
                    icon_custom_emoji_id=Icon.cancel,
                )
            ]
        ]
    )
