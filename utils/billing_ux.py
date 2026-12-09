"""Shared billing UX: denial→Stars CTA, safe message edits."""

from __future__ import annotations

import logging

from aiogram import types
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from utils.ui_emoji import Icon

logger = logging.getLogger(__name__)


def get_denial_keyboard(*, feature: str = "posting") -> InlineKeyboardMarkup:
    """Кнопки після відмови в доступі — одразу на Stars."""
    if feature in ("ai", "tokens"):
        primary = ("⭐ Купити / поповнити Stars", "buy_menu")
        secondary = ("💎 Тарифи з AI", "buy_plans")
    else:
        primary = ("⭐ Купити тариф через Stars", "buy_plans")
        secondary = ("🪙 Пакети токенів", "buy_tokens")
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=primary[0],
                    callback_data=primary[1],
                    icon_custom_emoji_id=Icon.spark,
                )
            ],
            [
                InlineKeyboardButton(
                    text=secondary[0],
                    callback_data=secondary[1],
                    icon_custom_emoji_id=Icon.list,
                )
            ],
            [
                InlineKeyboardButton(
                    text="У профіль",
                    callback_data="settings_profile",
                    icon_custom_emoji_id=Icon.user,
                )
            ],
        ]
    )


async def reject_with_buy(
    target: types.Message | types.CallbackQuery,
    reason: str,
    *,
    feature: str = "posting",
) -> None:
    """Показати причину відмови + CTA на покупку Stars."""
    text = f"❌ {reason}"
    kb = get_denial_keyboard(feature=feature)
    if isinstance(target, types.CallbackQuery):
        try:
            await target.answer(reason[:180], show_alert=True)
        except Exception:
            pass
        msg = target.message
        if msg is not None:
            try:
                await msg.answer(text, reply_markup=kb, parse_mode="HTML")
            except Exception:
                logger.debug("reject_with_buy: failed to send follow-up", exc_info=True)
        return
    await target.answer(text, reply_markup=kb, parse_mode="HTML")


async def safe_edit_text(
    message: types.Message,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
    parse_mode: str | None = "HTML",
) -> types.Message:
    """edit_text або новий answer, якщо повідомлення вже не редаговане (invoice тощо)."""
    try:
        return await message.edit_text(
            text, reply_markup=reply_markup, parse_mode=parse_mode
        )
    except TelegramBadRequest as e:
        err = str(e).lower()
        if "message is not modified" in err:
            return message
        logger.debug("safe_edit_text fallback to answer: %s", e)
        return await message.answer(
            text, reply_markup=reply_markup, parse_mode=parse_mode
        )
    except Exception:
        logger.debug("safe_edit_text unexpected fallback", exc_info=True)
        return await message.answer(
            text, reply_markup=reply_markup, parse_mode=parse_mode
        )
