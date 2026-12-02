"""Stars checkout for token packs and plans."""

from __future__ import annotations

import logging

from aiogram import F, Router, types
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    PreCheckoutQuery,
)

from database_functions.billing_db import (
    adjust_tokens,
    grant_plan,
    snapshot,
    try_record_stars_payment,
)
from keyboards.client_keyboards.settings_keyboards import get_back_to_settings_keyboard
from texts import Settings
from utils.stars_payments import catalog_rows, parse_payload
from utils.ui_emoji import Icon

logger = logging.getLogger(__name__)
router = Router()


def get_buy_menu_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for item in catalog_rows():
        rows.append(
            [
                InlineKeyboardButton(
                    text=item["label"],
                    callback_data=f"buy_stars:{item['payload']}",
                    icon_custom_emoji_id=Icon.spark,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.to_settings,
                callback_data="back_to_settings",
                icon_custom_emoji_id=Icon.settings,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "buy_menu")
async def buy_menu(callback: types.CallbackQuery):
    info = snapshot(callback.from_user.id)
    await callback.message.edit_text(
        f"💳 <b>Покупка через Telegram Stars</b>\n\n"
        f"Баланс: <b>{info['tokens']:g}</b> ток. · тариф <b>{info['title']}</b>\n\n"
        f"Оберіть пакет токенів або підписку:",
        parse_mode="HTML",
        reply_markup=get_buy_menu_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("buy_stars:"))
async def buy_stars_invoice(callback: types.CallbackQuery):
    payload = callback.data.removeprefix("buy_stars:")
    item = next((c for c in catalog_rows() if c["payload"] == payload), None)
    parsed = parse_payload(payload)
    if not item or not parsed:
        await callback.answer("Недоступно", show_alert=True)
        return
    prices = [LabeledPrice(label=item["title"], amount=int(item["stars"]))]
    try:
        await callback.message.answer_invoice(
            title=item["title"][:32],
            description=item["description"][:255],
            payload=payload,
            currency="XTR",
            prices=prices,
            provider_token="",  # empty for Stars
        )
    except Exception:
        logger.exception("answer_invoice failed")
        await callback.answer("Не вдалося створити рахунок", show_alert=True)
        return
    await callback.answer()


@router.pre_checkout_query()
async def stars_pre_checkout(query: PreCheckoutQuery):
    parsed = parse_payload(query.invoice_payload or "")
    if not parsed:
        await query.answer(ok=False, error_message="Невірний товар")
        return
    if int(query.total_amount or 0) != int(parsed["stars"]):
        await query.answer(ok=False, error_message="Сума не збігається")
        return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def stars_successful_payment(message: types.Message):
    sp = message.successful_payment
    if not sp or sp.currency != "XTR":
        return
    parsed = parse_payload(sp.invoice_payload or "")
    if not parsed:
        await message.answer("Оплату отримано, але товар не розпізнано. Напишіть у підтримку.")
        return
    uid = message.from_user.id
    charge_id = (
        getattr(sp, "telegram_payment_charge_id", None)
        or getattr(sp, "provider_payment_charge_id", None)
        or ""
    )
    if not try_record_stars_payment(str(charge_id), uid, sp.invoice_payload or ""):
        logger.info("Stars payment already processed charge_id=%s user=%s", charge_id, uid)
        await message.answer("✅ Цю оплату вже зараховано раніше.")
        return
    if parsed["kind"] == "tokens":
        adjust_tokens(uid, float(parsed["tokens"]), actor_id=uid)
        bal = snapshot(uid)["tokens"]
        await message.answer(
            f"✅ Нараховано <b>+{parsed['tokens']}</b> токенів.\n"
            f"Баланс: <b>{bal:g}</b>",
            parse_mode="HTML",
            reply_markup=get_back_to_settings_keyboard(),
        )
        return
    if parsed["kind"] == "plan":
        grant_plan(uid, parsed["plan"], int(parsed["days"]), actor_id=uid)
        info = snapshot(uid)
        await message.answer(
            f"✅ Підписка <b>{info['title']}</b> на {parsed['days']} дн. активована.\n"
            f"Токени: <b>{info['tokens']:g}</b>",
            parse_mode="HTML",
            reply_markup=get_back_to_settings_keyboard(),
        )
