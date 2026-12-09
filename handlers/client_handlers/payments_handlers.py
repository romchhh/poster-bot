"""Telegram Stars checkout: тарифи + пакети токенів."""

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
    PLANS,
    adjust_tokens,
    grant_plan,
    snapshot,
    try_record_stars_payment,
)
from texts.messages import billing as billing_msg
from utils.billing_notify import send_billing_notices
from utils.billing_ux import safe_edit_text
from utils.stars_payments import (
    find_catalog_item,
    parse_payload,
    plan_catalog_rows,
    plan_features_html,
    plan_purchase_effect,
    token_catalog_rows,
)
from utils.ui_emoji import Icon

logger = logging.getLogger(__name__)
router = Router()


def _back_row() -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton(
                text="◀️ Назад",
                callback_data="buy_menu",
                icon_custom_emoji_id=Icon.back,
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


def get_buy_hub_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="💎 Тарифи",
                    callback_data="buy_plans",
                    icon_custom_emoji_id=Icon.spark,
                )
            ],
            [
                InlineKeyboardButton(
                    text="🪙 Пакети токенів",
                    callback_data="buy_tokens",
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
            [
                InlineKeyboardButton(
                    text="У налаштування",
                    callback_data="back_to_settings",
                    icon_custom_emoji_id=Icon.settings,
                )
            ],
        ]
    )


def get_buy_plans_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=item["label"],
                callback_data=f"buy_stars:{item['payload']}",
                icon_custom_emoji_id=Icon.spark,
            )
        ]
        for item in plan_catalog_rows()
    ]
    rows.extend(_back_row())
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_buy_tokens_keyboard() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=item["label"],
                callback_data=f"buy_stars:{item['payload']}",
                icon_custom_emoji_id=Icon.list,
            )
        ]
        for item in token_catalog_rows()
    ]
    rows.extend(_back_row())
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_buy_confirm_keyboard(payload: str) -> InlineKeyboardMarkup:
    back = "buy_plans" if payload.startswith("plan:") else "buy_tokens"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Оплатити Stars",
                    callback_data=f"buy_stars_pay:{payload}",
                    icon_custom_emoji_id=Icon.spark,
                )
            ],
            [
                InlineKeyboardButton(
                    text="◀️ Назад",
                    callback_data=back,
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ]
    )


def _after_payment_keyboard() -> InlineKeyboardMarkup:
    from keyboards.client_keyboards.settings_keyboards import get_back_to_settings_keyboard

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="💳 Ще покупки",
                    callback_data="buy_menu",
                    icon_custom_emoji_id=Icon.spark,
                )
            ],
            [
                InlineKeyboardButton(
                    text="У профіль",
                    callback_data="settings_profile",
                    icon_custom_emoji_id=Icon.user,
                )
            ],
            *get_back_to_settings_keyboard().inline_keyboard,
        ]
    )


@router.callback_query(F.data == "buy_menu")
async def buy_menu(callback: types.CallbackQuery):
    info = snapshot(callback.from_user.id)
    if info.get("blocked"):
        await callback.answer("Акаунт заблоковано", show_alert=True)
        return
    text = billing_msg.buy_hub(
        title=info["title"],
        tokens=info["tokens"],
        active=bool(info["active"]),
        ends_at=info.get("ends_at"),
    )
    await safe_edit_text(
        callback.message, text, reply_markup=get_buy_hub_keyboard()
    )
    await callback.answer()


@router.callback_query(F.data == "buy_plans")
async def buy_plans(callback: types.CallbackQuery):
    info = snapshot(callback.from_user.id)
    text = billing_msg.buy_plans_screen(
        title=info["title"],
        active=bool(info["active"]),
        features_html=plan_features_html(),
    )
    await safe_edit_text(
        callback.message, text, reply_markup=get_buy_plans_keyboard()
    )
    await callback.answer()


@router.callback_query(F.data == "buy_tokens")
async def buy_tokens(callback: types.CallbackQuery):
    info = snapshot(callback.from_user.id)
    text = billing_msg.buy_tokens_screen(tokens=info["tokens"])
    await safe_edit_text(
        callback.message, text, reply_markup=get_buy_tokens_keyboard()
    )
    await callback.answer()


@router.callback_query(F.data.startswith("buy_stars:"))
async def buy_stars_preview(callback: types.CallbackQuery):
    payload = callback.data.removeprefix("buy_stars:")
    item = find_catalog_item(payload)
    parsed = parse_payload(payload)
    if not item or not parsed:
        await callback.answer("Недоступно", show_alert=True)
        return

    info = snapshot(callback.from_user.id)
    if info.get("blocked"):
        await callback.answer("Акаунт заблоковано", show_alert=True)
        return

    note = ""
    if parsed["kind"] == "plan":
        effect = plan_purchase_effect(
            info.get("stored_plan") or "none",
            active=bool(info["active"]),
            buy_plan=str(parsed["plan"]),
        )
        buy_title = PLANS.get(str(parsed["plan"]), {}).get("title") or str(parsed["plan"]).upper()
        note = billing_msg.plan_effect_note(
            effect=effect,
            current_title=info["title"],
            buy_title=buy_title,
        )

    text = billing_msg.buy_item_preview(
        title=item["title"],
        description=item["description"],
        stars=int(item["stars"]),
        note=note,
    )
    await safe_edit_text(
        callback.message, text, reply_markup=get_buy_confirm_keyboard(payload)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("buy_stars_pay:"))
async def buy_stars_invoice(callback: types.CallbackQuery):
    payload = callback.data.removeprefix("buy_stars_pay:")
    item = find_catalog_item(payload)
    parsed = parse_payload(payload)
    if not item or not parsed:
        await callback.answer("Недоступно", show_alert=True)
        return
    info = snapshot(callback.from_user.id)
    if info.get("blocked"):
        await callback.answer("Акаунт заблоковано", show_alert=True)
        return
    prices = [LabeledPrice(label=item["title"][:32], amount=int(item["stars"]))]
    try:
        await callback.message.answer_invoice(
            title=item["title"][:32],
            description=item["description"][:255],
            payload=payload,
            currency="XTR",
            prices=prices,
            provider_token="",
        )
    except Exception:
        logger.exception("answer_invoice failed payload=%s", payload)
        await callback.answer("Не вдалося створити рахунок Stars", show_alert=True)
        return
    await callback.answer("Рахунок Stars надіслано ↓")


@router.pre_checkout_query()
async def stars_pre_checkout(query: PreCheckoutQuery):
    parsed = parse_payload(query.invoice_payload or "")
    if not parsed:
        await query.answer(ok=False, error_message="Невірний товар")
        return
    if int(query.total_amount or 0) != int(parsed["stars"]):
        await query.answer(ok=False, error_message="Сума не збігається")
        return
    uid = query.from_user.id if query.from_user else None
    if uid is not None:
        info = snapshot(uid)
        if info.get("blocked"):
            await query.answer(ok=False, error_message="Акаунт заблоковано")
            return
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def stars_successful_payment(message: types.Message):
    sp = message.successful_payment
    if not sp or sp.currency != "XTR":
        return
    payload = sp.invoice_payload or ""
    parsed = parse_payload(payload)
    if not parsed:
        await message.answer(
            "Оплату Stars отримано, але товар не розпізнано. Напишіть у підтримку."
        )
        try:
            from utils.admin_notifications import notify_admins

            await notify_admins(
                f"⚠️ Stars unknown payload user={message.from_user.id} payload={payload!r}"
            )
        except Exception:
            pass
        return

    uid = message.from_user.id
    charge_id = (
        getattr(sp, "telegram_payment_charge_id", None)
        or getattr(sp, "provider_payment_charge_id", None)
        or ""
    )
    if not charge_id:
        charge_id = f"xtr:{uid}:{payload}:{message.message_id}:{int(sp.total_amount or 0)}"

    if not try_record_stars_payment(
        str(charge_id),
        uid,
        payload,
        stars=int(sp.total_amount or parsed["stars"]),
        kind=str(parsed["kind"]),
    ):
        logger.info("Stars payment already processed charge_id=%s user=%s", charge_id, uid)
        await message.answer("✅ Цю оплату вже зараховано раніше.")
        return

    kb = _after_payment_keyboard()
    try:
        if parsed["kind"] == "tokens":
            adjust_tokens(uid, float(parsed["tokens"]), actor_id=uid)
            bal = snapshot(uid)["tokens"]
            await message.answer(
                billing_msg.tokens_credited(
                    amount=float(parsed["tokens"]), balance=bal
                ),
                parse_mode="HTML",
                reply_markup=kb,
            )
            return

        if parsed["kind"] == "plan":
            notices = grant_plan(
                uid,
                str(parsed["plan"]),
                int(parsed["days"]),
                actor_id=uid,
                prevent_downgrade=True,
            )
            info = snapshot(uid)
            await message.answer(
                billing_msg.plan_granted(
                    title=info["title"],
                    days=int(parsed["days"]),
                    ends_at=info.get("ends_at"),
                    tokens=float(PLANS[str(parsed["plan"])]["tokens"]),
                    balance=float(info["tokens"]),
                ),
                parse_mode="HTML",
                reply_markup=kb,
            )
            if notices:
                await send_billing_notices(notices)
            return

        await message.answer(
            "Оплату отримано. Напишіть у підтримку для ручного нарахування.",
            reply_markup=kb,
        )
    except Exception as e:
        logger.exception(
            "Stars fulfillment failed user=%s charge=%s payload=%s",
            uid,
            charge_id,
            payload,
        )
        try:
            from utils.admin_notifications import notify_critical_error

            await notify_critical_error(
                f"Stars fulfill user={uid} charge={charge_id} payload={payload}",
                e,
            )
        except Exception:
            pass
        await message.answer(
            "✅ Оплату Stars отримано. Нарахування тимчасово з затримкою — "
            "підтримка вже повідомлена. Не сплачуйте повторно.",
            reply_markup=kb,
        )
