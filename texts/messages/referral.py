"""Referral invite copy for sharing (ElfDuck-style compact caption)."""

INVITE_SHARE_BUTTON = "Отримати бонус"


def invite_share_caption(referral_link: str | None = None) -> str:
    """Короткий HTML-підпис для фото-картки. Посилання — лише на кнопці."""
    _ = referral_link
    return (
        "<b>SkyPost</b>\n\n"
        "Залітай за моїм посиланням — бот для постингу й автоматизації Telegram-каналів.\n"
        "🎁 Я отримую <b>+3 дні</b> і <b>+1 токен</b>, коли ти приєднаєшся."
    )


def invite_share_plain() -> str:
    """Plain text для fallback t.me/share/url."""
    return (
        "SkyPost\n"
        "Залітай за моїм посиланням — бот для постингу й автоматизації каналів.\n"
        "Я отримую +3 дні і +1 токен, коли ти приєднаєшся. 👇"
    )
