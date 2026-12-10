"""Screens for AI-асистент / ChatGPT product."""

from __future__ import annotations

from utils.ui_emoji import E


def hub_html(
    *,
    plan_title: str,
    tokens: float,
    sessions_n: int,
    prompts_n: int,
    prompt_limit: int,
    model: str,
) -> str:
    return (
        f"{E.spark} <b>AI-асистент SkyPost</b>\n\n"
        f"Редакційний ChatGPT для сітки каналів: діалоги з контекстом, "
        f"сценарії рерайту й бібліотека промптів.\n\n"
        f"📦 Тариф: <b>{plan_title}</b>\n"
        f"🪙 Баланс: <b>{tokens:g}</b> ток.\n"
        f"💬 Чати: <b>{sessions_n}</b>\n"
        f"📚 Промпти: <b>{prompts_n}</b> / {prompt_limit}\n"
        f"🧠 Модель: <code>{model}</code>\n\n"
        f"Вартість запиту: <b>0.1</b> токена · PRO / ULTRA / бета"
    )


CHAT_INTRO = (
    f"{E.spark} <b>Чат активний</b>\n\n"
    "Пишіть як у ChatGPT — відповідь з’явиться одразу й буде дописуватись наживо "
    "(можна зупинити кнопкою під повідомленням).\n"
    "Після відповіді просто надішліть наступне повідомлення — діалог триває "
    "(контекст сесії зберігається).\n"
    "Є доступ до каналів/розкладу і підказки по SkyPost.\n"
    "Швидкі сценарії — кнопками нижче. Завершити — «Завершити чат»."
)


def scenario_pick_html() -> str:
    return (
        f"{E.list} <b>Сценарії</b>\n\n"
        "Оберіть режим — відкриється чат із готовим системним промптом. "
        "Далі просто надішліть текст або тему."
    )


def prompts_hub_html(*, used: int, limit: int) -> str:
    return (
        f"{E.list} <b>Бібліотека промптів</b>\n\n"
        f"Ваші: <b>{used}</b> / {limit}\n"
        "Системні пресети — для всієї команди. Збережені — лише ваші.\n\n"
        "Оберіть промпт, щоб стартувати чат, або додайте свій."
    )


SESSIONS_EMPTY = f"{E.chat} Поки немає збережених чатів. Почніть «Новий чат»."


def sessions_html(n: int) -> str:
    return f"{E.chat} <b>Мої чати</b> ({n})\n\nОберіть сесію, щоб продовжити."


ACCESS_DENIED = (
    f"{E.warn} <b>AI-асистент недоступний</b>\n\n"
    "Потрібен тариф <b>PRO</b>, <b>ULTRA</b> або <b>бета</b> з AI.\n"
    "Оформіть підписку через <b>Telegram Stars</b> у профілі."
)
