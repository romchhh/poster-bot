"""Settings hub screens."""

from __future__ import annotations

import html

from utils.ui_emoji import E

INTRO = f"{E.settings} <b>Налаштування SkyPost</b>\n\n"

HUB_FROM_MENU = INTRO + "Канали, папки, часовий пояс і сповіщення — усе поруч."
HUB_BACK = INTRO + "Оберіть розділ нижче."


def _uk_noun(count: int, one: str, few: str, many: str) -> str:
    n = abs(count)
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{count} {word}"


def profile_screen(
    *,
    name: str,
    user_id: int,
    channels: int,
    groups: int,
    referrals: int,
    plan: str,
    tokens: float,
    bonus_days: int,
    next_goal: int | None,
    link: str,
    low_tokens: bool,
    ends_at: str | None = None,
    active: bool = False,
    next_bonus_days: int | None = None,
    next_bonus_tokens: float | None = None,
) -> str:
    from utils.datetime_ui import format_user_datetime

    safe_name = html.escape(name or "Користувач")
    connected = (
        f"{_uk_noun(channels, 'канал', 'канали', 'каналів')}"
        f" · {_uk_noun(groups, 'група', 'групи', 'груп')}"
    )
    if next_goal:
        progress = f"{referrals} / {next_goal}"
        if next_bonus_days is not None and next_bonus_tokens is not None:
            progress += f" → +{next_bonus_days}д / +{next_bonus_tokens:g} ток."
    else:
        progress = "усі пороги відкриті"

    status = "активний" if active else "немає"
    ends_line = (
        f"\n{E.calendar} Діє до: <b>{html.escape(format_user_datetime(ends_at))}</b>"
        if ends_at
        else ""
    )
    token_line = f"Токени: <b>{tokens:g}</b>"
    if low_tokens:
        token_line += " · мало для генерації"

    buy_hint = (
        "Купуйте тариф або токени через <b>Telegram Stars</b> прямо в боті."
        if not active or low_tokens
        else "Публікація, копіювання й автолінкування доступні з активним тарифом."
    )
    return (
        f"{E.user} <b>Мій профіль</b>\n\n"
        f"{safe_name} · ID <code>{user_id}</code>\n"
        f"Тариф: <b>{html.escape(plan)}</b> · {status}{ends_line}\n"
        f"{token_line}\n"
        f"Бонусні дні: <b>{bonus_days}</b>\n"
        f"{E.channel} Підключено: {connected}\n"
        f"{E.editors} Реферали: <b>{referrals}</b> · далі {progress}\n"
        f"Запрошення: <code>{html.escape(link)}</code>\n\n"
        f"{buy_hint}"
    )


def subscription_screen(
    *,
    title: str,
    active: bool,
    ends_at: str | None,
    tokens: float,
    channel_limit: int | None,
) -> str:
    from utils.datetime_ui import format_user_datetime

    limit = "без обмежень" if channel_limit is None else str(channel_limit)
    ends = format_user_datetime(ends_at) if ends_at else "—"
    status = "активний" if active else "немає"
    return (
        f"{E.gem} <b>Моя підписка</b>\n\n"
        f"Тариф: <b>{html.escape(title)}</b> · {status}\n"
        f"{E.calendar} Діє до: {html.escape(ends)}\n"
        f"Токени: <b>{tokens:g}</b>\n"
        f"{E.channel} Ліміт каналів: {limit}\n\n"
        f"Оплата й продовження — через <b>Telegram Stars</b>."
    )
