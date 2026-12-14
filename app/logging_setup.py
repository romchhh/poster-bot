from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from app.paths import LOGS_DIR, ensure_runtime_dirs


class TelegramErrorHandler(logging.Handler):
    """Дублює ERROR/CRITICAL у ADMIN_ERROR_CHAT_ID (з cooldown у notify_admins)."""

    _SKIP_PREFIXES = (
        "utils.admin_notifications",
        "aiogram.client",
        "aiogram.dispatcher",
        "aiogram.event",
        "aiohttp",
        "httpx",
        "asyncio",
        "apscheduler",
    )

    # Transient / expected noise that should not page admins
    _SKIP_SUBSTRINGS = (
        "connection reset by peer",
        "telegramnetworkerror",
        "clientoserror",
        "server disconnected",
        "failed to fetch updates",
        "send alert to",
        "alert send",
    )

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno < logging.ERROR:
            return
        # Уникаємо рекурсії / шуму мережі / shutdown asyncio
        if record.name.startswith(self._SKIP_PREFIXES):
            return
        try:
            import sys

            if sys.meta_path is None:
                return
            msg = self.format(record)
            low = (msg or "").lower()
            if any(s in low for s in self._SKIP_SUBSTRINGS):
                return
            from utils.admin_notifications import notify_log_error, schedule_admin_notify

            schedule_admin_notify(
                notify_log_error(record.name, record.levelname, msg)
            )
        except Exception:
            # Не викликаємо handleError під час interpreter shutdown
            try:
                import sys as _sys

                if _sys.meta_path is not None:
                    self.handleError(record)
            except Exception:
                pass


def setup_logging(level: int = logging.INFO) -> None:
    ensure_runtime_dirs()
    root = logging.getLogger()
    root.setLevel(level)

    fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Не дублюємо хендлери при повторному виклику
    has_stdout = any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        and getattr(h, "stream", None) is sys.stdout
        for h in root.handlers
    )
    if not has_stdout:
        stream = logging.StreamHandler(sys.stdout)
        stream.setFormatter(fmt)
        stream.setLevel(level)
        root.addHandler(stream)

    bot_log = LOGS_DIR / "bot.log"
    err_log = LOGS_DIR / "errors.log"

    has_bot_file = any(
        isinstance(h, RotatingFileHandler)
        and getattr(h, "baseFilename", "").endswith("bot.log")
        for h in root.handlers
    )
    if not has_bot_file:
        bot_fh = RotatingFileHandler(
            bot_log,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        bot_fh.setLevel(logging.INFO)
        bot_fh.setFormatter(fmt)
        root.addHandler(bot_fh)

    has_err_file = any(
        isinstance(h, RotatingFileHandler)
        and getattr(h, "baseFilename", "").endswith("errors.log")
        for h in root.handlers
    )
    if not has_err_file:
        err_fh = RotatingFileHandler(
            err_log,
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        err_fh.setLevel(logging.ERROR)
        err_fh.setFormatter(fmt)
        root.addHandler(err_fh)

    has_tg = any(isinstance(h, TelegramErrorHandler) for h in root.handlers)
    if not has_tg:
        tg = TelegramErrorHandler(level=logging.ERROR)
        tg.setFormatter(fmt)
        root.addHandler(tg)

    # Quiet noisy libraries a bit
    logging.getLogger("aiogram").setLevel(logging.INFO)
    logging.getLogger("apscheduler").setLevel(logging.INFO)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
