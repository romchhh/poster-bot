"""Сповіщення в чат помилок (ADMIN_ERROR_CHAT_ID) з дедуплікацією."""

from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import Optional

logger = logging.getLogger(__name__)

_last_sent: dict[str, float] = {}


def _get_alert_chat_ids() -> list[int]:
    try:
        from app.config import ADMIN_ERROR_CHAT_ID

        if ADMIN_ERROR_CHAT_ID:
            return [int(ADMIN_ERROR_CHAT_ID)]
    except Exception as e:
        logger.debug("ADMIN_ERROR_CHAT_ID read failed: %s", e)

    try:
        from app.config import administrators

        if administrators:
            return [int(i) for i in administrators]
    except Exception as e:
        logger.debug("administrators read failed: %s", e)
    return []


def _get_cooldown_seconds() -> int:
    try:
        from app.config import ADMIN_ALERT_COOLDOWN_SECONDS

        return int(ADMIN_ALERT_COOLDOWN_SECONDS)
    except Exception:
        return 3600


def _should_send(alert_key: str, cooldown_seconds: int) -> bool:
    now = time.time()
    last = _last_sent.get(alert_key, 0)
    if now - last < cooldown_seconds:
        return False
    _last_sent[alert_key] = now
    if len(_last_sent) > 500:
        cutoff = now - cooldown_seconds
        for key in list(_last_sent):
            if _last_sent[key] < cutoff:
                del _last_sent[key]
    return True


def _escape(text: str) -> str:
    return html.escape(text or "", quote=False)


def classify_openai_error(exc: Exception) -> tuple[str, str]:
    err = str(exc).lower()
    if any(
        marker in err
        for marker in (
            "insufficient_quota",
            "billing",
            "exceeded your current quota",
            "insufficient funds",
            "credit balance",
            "payment required",
            "you exceeded your current quota",
        )
    ):
        return (
            "openai_billing",
            "💳 <b>OpenAI</b>: недостатньо коштів або вичерпано квоту",
        )
    if any(
        marker in err
        for marker in (
            "invalid_api_key",
            "incorrect api key",
            "authentication",
            "invalid x-api-key",
        )
    ):
        return (
            "openai_auth",
            "🔑 <b>OpenAI</b>: невалідний або відсутній API ключ",
        )
    if "rate_limit" in err or "429" in err:
        return (
            "openai_rate_limit",
            "⏳ <b>OpenAI</b>: перевищено ліміт запитів (rate limit)",
        )
    return ("openai_error", "⚠️ <b>OpenAI</b>: помилка API")


def classify_http_api_error(
    service: str,
    status_code: Optional[int] = None,
    detail: str = "",
) -> tuple[str, str]:
    service_title = _escape(service)
    detail_lower = (detail or "").lower()

    if status_code in (401, 403):
        return (
            f"{service}_auth",
            f"🔑 <b>{service_title}</b>: помилка авторизації (HTTP {status_code})",
        )
    if status_code == 429 or "rate limit" in detail_lower:
        return (
            f"{service}_rate_limit",
            f"⏳ <b>{service_title}</b>: перевищено ліміт запитів",
        )
    if status_code and status_code >= 500:
        return (
            f"{service}_server_error",
            f"🛠 <b>{service_title}</b>: помилка сервера (HTTP {status_code})",
        )
    if any(
        marker in detail_lower
        for marker in ("insufficient", "billing", "quota", "payment", "balance")
    ):
        return (
            f"{service}_billing",
            f"💳 <b>{service_title}</b>: можливо недостатньо коштів або квоти",
        )
    if status_code:
        return (
            f"{service}_http_{status_code}",
            f"⚠️ <b>{service_title}</b>: HTTP {status_code}",
        )
    return (f"{service}_error", f"⚠️ <b>{service_title}</b>: помилка API")


async def notify_admins(
    text: str,
    *,
    alert_key: Optional[str] = None,
    cooldown_seconds: Optional[int] = None,
) -> int:
    """Надсилає HTML у ADMIN_ERROR_CHAT_ID (або адмінам, якщо чат не заданий)."""
    chat_ids = _get_alert_chat_ids()
    if not chat_ids:
        logger.warning(
            "Admin alert skipped — no ADMIN_ERROR_CHAT_ID / administrators configured"
        )
        return 0

    cooldown = (
        cooldown_seconds if cooldown_seconds is not None else _get_cooldown_seconds()
    )
    if alert_key and not _should_send(alert_key, cooldown):
        logger.debug("Admin alert suppressed (cooldown): %s", alert_key)
        return 0

    try:
        from app.runtime import bot
    except Exception as e:
        logger.error("Cannot import bot for admin alert: %s", e)
        return 0

    sent = 0
    for chat_id in chat_ids:
        try:
            await bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML")
            sent += 1
        except Exception as e:
            logger.error("Failed to send admin alert to %s: %s", chat_id, e)
    if sent:
        logger.info(
            "Admin alert sent to %s/%s chats (key=%s)",
            sent,
            len(chat_ids),
            alert_key,
        )
    return sent


def schedule_admin_notify(coro) -> None:
    """Планує async-сповіщення з sync-контексту (logging handler тощо)."""
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(coro)
    except RuntimeError:
        logger.warning("Admin notify skipped — no running event loop")


async def notify_openai_error(exc: Exception, context: str = "") -> int:
    alert_key, title = classify_openai_error(exc)
    lines = [title]
    if context:
        lines.append(f"\n📍 Контекст: <i>{_escape(context)}</i>")
    lines.append(f"\n<code>{_escape(str(exc)[:600])}</code>")
    return await notify_admins("\n".join(lines), alert_key=alert_key)


async def notify_http_api_error(
    service: str,
    *,
    status_code: Optional[int] = None,
    detail: str = "",
    context: str = "",
    alert_key: Optional[str] = None,
) -> int:
    key, title = classify_http_api_error(service, status_code, detail)
    effective_key = alert_key or key
    lines = [title]
    if context:
        lines.append(f"\n📍 Контекст: <i>{_escape(context)}</i>")
    if detail:
        lines.append(f"\n<code>{_escape(detail[:600])}</code>")
    return await notify_admins("\n".join(lines), alert_key=effective_key)


async def notify_service_unavailable(
    service: str,
    reason: str,
    *,
    alert_key: Optional[str] = None,
    context: str = "",
) -> int:
    key = alert_key or f"{service.lower().replace(' ', '_')}_unavailable"
    lines = [
        f"🚨 <b>{_escape(service)}</b> не працює",
        f"\n{_escape(reason)}",
    ]
    if context:
        lines.append(f"\n📍 Контекст: <i>{_escape(context)}</i>")
    return await notify_admins("\n".join(lines), alert_key=key)


async def notify_critical_error(source: str, exc: Exception) -> int:
    alert_key = f"critical_{source.lower().replace(' ', '_')}"
    text = (
        f"🚨 <b>Критична помилка</b>: {_escape(source)}\n\n"
        f"<code>{_escape(str(exc)[:800])}</code>"
    )
    return await notify_admins(text, alert_key=alert_key, cooldown_seconds=1800)


def _clip_alert_text(message: str, limit: int = 3500) -> str:
    """Keep both the log header and the exception tail (Telegram 4096 cap)."""
    text = message or ""
    if len(text) <= limit:
        return text
    head = 900
    tail = max(200, limit - head - 5)
    return text[:head] + "\n…\n" + text[-tail:]


async def notify_log_error(logger_name: str, level: str, message: str) -> int:
    """З logging.Handler — великі ERROR/CRITICAL у чат."""
    alert_key = f"log_{level.lower()}_{logger_name}"
    body = _clip_alert_text(_escape(message))
    text = (
        f"🧨 <b>SkyPost {_escape(level)}</b>\n"
        f"<i>{_escape(logger_name)}</i>\n\n"
        f"<code>{body}</code>"
    )
    return await notify_admins(text, alert_key=alert_key, cooldown_seconds=900)
