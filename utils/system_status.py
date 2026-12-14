"""Admin system health: parsers, Telegram/Telethon, APIs, scheduler."""

from __future__ import annotations

import html
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _ok(flag: bool) -> str:
    return "✅" if flag else "❌"


def _warn(flag: bool) -> str:
    return "✅" if flag else "⚠️"


def _esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=False)


def _ago(ts: float | None) -> str:
    if not ts:
        return "—"
    sec = max(0, int(time.time() - ts))
    if sec < 60:
        return f"{sec} с тому"
    if sec < 3600:
        return f"{sec // 60} хв тому"
    if sec < 86400:
        return f"{sec // 3600} год тому"
    return f"{sec // 86400} д тому"


def _file_info(path: Path) -> str:
    if not path.exists():
        return "немає"
    try:
        st = path.stat()
        age = _ago(st.st_mtime)
        size_kb = st.st_size / 1024
        return f"є ({size_kb:.0f} КБ, {age})"
    except Exception:
        return "є"


async def _bot_section(bot) -> list[str]:
    lines = ["<b>🤖 Telegram Bot API</b>"]
    try:
        me = await bot.get_me()
        lines.append(f"{_ok(True)} @{_esc(me.username)} · id <code>{me.id}</code>")
    except Exception as e:
        lines.append(f"{_ok(False)} get_me: <code>{_esc(str(e)[:120])}</code>")
    return lines


async def _telethon_section() -> list[str]:
    lines = ["", "<b>📡 Telegram-парсер (Telethon / копіювання)</b>"]
    try:
        from utils.copy_utils.telethon_copy_client import get_telethon_client

        client = await get_telethon_client()
        if client is None:
            lines.append(f"{_ok(False)} клієнт недоступний (немає сесії / API_ID)")
            return lines
        connected = bool(client.is_connected())
        authorized = False
        me_label = "—"
        try:
            authorized = bool(await client.is_user_authorized())
            if authorized:
                me = await client.get_me()
                uname = getattr(me, "username", None)
                me_label = f"@{uname}" if uname else str(getattr(me, "id", "?"))
        except Exception as e:
            lines.append(f"{_warn(False)} перевірка: <code>{_esc(str(e)[:100])}</code>")
        lines.append(f"{_ok(connected)} з'єднання · {_ok(authorized)} авторизація · {_esc(me_label)}")
        try:
            from utils.copy_utils.copy_mirror_monitor import copy_mirror_monitor

            running = bool(getattr(copy_mirror_monitor, "_started", False))
            lines.append(f"{_ok(running)} моніторинг донорів")
        except Exception:
            lines.append(f"{_warn(False)} моніторинг: статус невідомий")
    except Exception as e:
        lines.append(f"{_ok(False)} <code>{_esc(str(e)[:140])}</code>")
    return lines


def _rss_section() -> list[str]:
    lines = ["", "<b>📰 RSS / news_pool</b>"]
    try:
        from database_functions.copy_mirror_feeds_db import list_active_rss_scopes
        from utils.copy_utils.copy_news_pool_poll import get_news_pool, _pool_lock_err

        scopes = list_active_rss_scopes()
        lines.append(f"{_ok(True)} активних підписок: <b>{len(scopes)}</b>")
        pool = get_news_pool()
        if pool is None:
            lines.append(f"{_ok(False)} пул: {_esc(_pool_lock_err or 'не ініціалізовано')}")
        else:
            health = pool.health()
            ok_n = sum(1 for h in health.values() if h.get("ok") is True)
            bad_n = sum(1 for h in health.values() if h.get("ok") is False)
            unk_n = len(health) - ok_n - bad_n
            lines.append(
                f"{_ok(ok_n > 0 or not health)} джерел у пулі: <b>{len(health)}</b> "
                f"(ok {ok_n} · fail {bad_n} · ? {unk_n})"
            )
            # show up to 4 failing
            failed = [
                (sid, h.get("last_error") or "error")
                for sid, h in health.items()
                if h.get("ok") is False
            ][:4]
            for sid, err in failed:
                lines.append(f"   • <code>{_esc(sid)}</code>: {_esc(str(err)[:80])}")
        from app.paths import DATABASE_DIR

        db = DATABASE_DIR / "news_pool.db"
        lines.append(f"🗄 news_pool.db: {_esc(_file_info(db))}")
    except Exception as e:
        lines.append(f"{_ok(False)} <code>{_esc(str(e)[:140])}</code>")
    return lines


def _threads_section() -> list[str]:
    lines = ["", "<b>🧵 Threads-парсер</b>"]
    try:
        from database_functions.copy_mirror_feeds_db import list_active_threads_scopes
        from utils.copy_utils.copy_threads_poll import (
            threads_data_dir,
            threads_runtime_status,
            threads_session_ready,
        )

        status = threads_runtime_status()
        ready = threads_session_ready()
        lines.append(f"{_ok(ready)} сесія: {_esc(status)}")
        scopes = list_active_threads_scopes()
        lines.append(f"{_ok(True)} активних підписок: <b>{len(scopes)}</b>")
        data_dir = threads_data_dir()
        account = (os.getenv("THREADS_ACCOUNT") or "default").strip() or "default"
        sess = data_dir / "sessions" / f"{account}.json"
        lines.append(f"📁 {_esc(sess)} · {_esc(_file_info(sess))}")
        try:
            import playwright  # noqa: F401

            lines.append(f"{_ok(True)} playwright встановлено")
        except ImportError:
            lines.append(f"{_ok(False)} playwright не встановлено")
    except Exception as e:
        lines.append(f"{_ok(False)} <code>{_esc(str(e)[:140])}</code>")
    return lines


async def _geo_news_section() -> list[str]:
    lines = ["", "<b>🗺 База новин GEO (ODB)</b>"]
    try:
        from database_functions.copy_mirror_news_db import list_active_news_api_scopes
        from utils.news_api import ODB_NEWS_API_KEY, ODB_NEWS_API_BASE_URL

        scopes = list_active_news_api_scopes()
        key_ok = bool(ODB_NEWS_API_KEY)
        lines.append(f"{_ok(key_ok)} API key · {_esc(ODB_NEWS_API_BASE_URL)}")
        lines.append(f"{_ok(True)} активних підписок: <b>{len(scopes)}</b>")
    except Exception as e:
        lines.append(f"{_ok(False)} <code>{_esc(str(e)[:140])}</code>")
    return lines


def _alerts_section() -> list[str]:
    lines = ["", "<b>🚨 Ukraine Alarm</b>"]
    try:
        from utils.alerts_service import (
            get_alerts_last_error,
            list_active_regions,
            peek_cached_ukraine_alerts,
        )

        cached = peek_cached_ukraine_alerts()
        err = get_alerts_last_error()
        if cached is None:
            lines.append(f"{_warn(False)} кеш порожній")
        else:
            on = list_active_regions(cached) or []
            lines.append(f"{_ok(True)} кеш: {len(cached)} регіон(ів), активних тривог: <b>{len(on)}</b>")
        if err:
            lines.append(f"{_warn(False)} остання помилка: <code>{_esc(err[:120])}</code>")
        else:
            lines.append(f"{_ok(True)} без останньої помилки API")
        key = bool((os.getenv("ALERTS_KEY") or "").strip())
        lines.append(f"{_ok(key)} ALERTS_KEY")
    except Exception as e:
        lines.append(f"{_ok(False)} <code>{_esc(str(e)[:140])}</code>")
    return lines


def _scheduler_section() -> list[str]:
    lines = ["", "<b>⏱ Scheduler</b>"]
    try:
        from app.runtime import scheduler

        running = bool(scheduler.running)
        lines.append(f"{_ok(running)} APScheduler")
        jobs = scheduler.get_jobs() if running else []
        interesting = {
            "poll_news_api_geo": "GEO новини",
            "poll_copy_news_rss": "RSS",
            "poll_copy_threads": "Threads",
            "poll_copy_mirror_donor_joins": "донори",
            "check_scheduled_posts": "контент-план",
            "alerts_api_reconcile": "тривоги API",
        }
        by_id = {j.id: j for j in jobs}
        for jid, title in interesting.items():
            job = by_id.get(jid)
            if not job:
                lines.append(f"{_warn(False)} {title}: не зареєстровано")
                continue
            nxt = job.next_run_time
            if nxt:
                if nxt.tzinfo is None:
                    nxt = nxt.replace(tzinfo=timezone.utc)
                local = nxt.astimezone()
                lines.append(
                    f"{_ok(True)} {title}: next {_esc(local.strftime('%H:%M:%S %d.%m'))}"
                )
            else:
                lines.append(f"{_warn(False)} {title}: next —")
        lines.append(f"усього jobs: <b>{len(jobs)}</b>")
    except Exception as e:
        lines.append(f"{_ok(False)} <code>{_esc(str(e)[:140])}</code>")
    return lines


def _runtime_section() -> list[str]:
    lines = ["", "<b>🖥 Runtime</b>"]
    try:
        from app.paths import DB_PATH, LOGS_DIR, PROJECT_ROOT, SESSIONS_DIR

        lines.append(f"📂 project: <code>{_esc(PROJECT_ROOT.name)}</code>")
        lines.append(f"🗄 DB: {_esc(_file_info(Path(DB_PATH)))}")
        lines.append(f"📁 sessions: {_esc(_file_info(SESSIONS_DIR))}")
        err_log = LOGS_DIR / "errors.log"
        lines.append(f"🧾 errors.log: {_esc(_file_info(err_log))}")
        # pending copy count
        try:
            from database_functions.connection import cursor

            cursor.execute(
                "SELECT COUNT(*) FROM copy_mirror_pending_publish WHERE status='pending'"
            )
            pending = cursor.fetchone()[0]
            lines.append(f"⏳ pending апрувів: <b>{int(pending or 0)}</b>")
        except Exception:
            pass
    except Exception as e:
        lines.append(f"{_ok(False)} <code>{_esc(str(e)[:140])}</code>")
    return lines


async def build_system_status_html(bot) -> str:
    """Full admin system status message (HTML)."""
    now = datetime.now().astimezone().strftime("%d.%m.%Y %H:%M:%S %Z")
    parts: list[str] = [
        "<b>🩺 Стан системи</b>",
        f"<i>{_esc(now)}</i>",
        "",
    ]
    parts.extend(await _bot_section(bot))
    parts.extend(await _telethon_section())
    parts.extend(_rss_section())
    parts.extend(_threads_section())
    parts.extend(await _geo_news_section())
    parts.extend(_alerts_section())
    parts.extend(_scheduler_section())
    parts.extend(_runtime_section())
    text = "\n".join(parts)
    if len(text) > 4000:
        text = text[:3990] + "…"
    return text
