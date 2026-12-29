"""News API (GEO) settings per copy/mirror scope — like ReposterBot folder_news_api."""

from __future__ import annotations

from datetime import datetime

from database_functions.connection import conn, cursor
from utils.news_api import normalize_selected_geos


def create_copy_mirror_news_tables() -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS copy_mirror_news_api (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            scope_type TEXT NOT NULL CHECK(scope_type IN ('folder', 'channel')),
            scope_id INTEGER NOT NULL,
            selected_geos TEXT NOT NULL DEFAULT '',
            news_chat_id INTEGER,
            news_chat_title TEXT,
            last_checked_at TEXT,
            status TEXT NOT NULL DEFAULT 'inactive',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, scope_type, scope_id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS copy_mirror_news_seen (
            scope_type TEXT NOT NULL,
            scope_id INTEGER NOT NULL,
            news_key TEXT NOT NULL,
            seen_at TEXT NOT NULL,
            PRIMARY KEY (scope_type, scope_id, news_key)
        )
        """
    )
    conn.commit()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_scope_news_api(user_id: int, scope_type: str, scope_id: int) -> dict | None:
    cursor.execute(
        """
        SELECT selected_geos, news_chat_id, news_chat_title, last_checked_at, status
        FROM copy_mirror_news_api
        WHERE user_id = ? AND scope_type = ? AND scope_id = ?
        """,
        (int(user_id), scope_type, int(scope_id)),
    )
    row = cursor.fetchone()
    if not row:
        return None
    geos = normalize_selected_geos((row[0] or "").split(",") if row[0] else [])
    return {
        "user_id": int(user_id),
        "scope_type": scope_type,
        "scope_id": int(scope_id),
        "selected_geos": geos,
        "news_chat_id": int(row[1]) if row[1] is not None else None,
        "news_chat_title": row[2],
        "last_checked_at": row[3],
        "status": row[4] or "inactive",
        "active": (row[4] or "") == "active",
    }


def upsert_scope_news_api(
    user_id: int,
    scope_type: str,
    scope_id: int,
    *,
    selected_geos: list[str] | None = None,
    news_chat_id: int | None = None,
    news_chat_title: str | None = None,
    status: str | None = None,
) -> None:
    existing = get_scope_news_api(user_id, scope_type, scope_id)
    geos = (
        normalize_selected_geos(selected_geos)
        if selected_geos is not None
        else (existing["selected_geos"] if existing else [])
    )
    chat_id = (
        news_chat_id
        if news_chat_id is not None
        else (existing["news_chat_id"] if existing else None)
    )
    chat_title = (
        news_chat_title
        if news_chat_title is not None
        else (existing["news_chat_title"] if existing else None)
    )
    st = status if status is not None else (existing["status"] if existing else "inactive")
    stamp = _now()
    cursor.execute(
        """
        INSERT INTO copy_mirror_news_api
            (user_id, scope_type, scope_id, selected_geos, news_chat_id, news_chat_title,
             status, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, scope_type, scope_id) DO UPDATE SET
            selected_geos = excluded.selected_geos,
            news_chat_id = COALESCE(excluded.news_chat_id, copy_mirror_news_api.news_chat_id),
            news_chat_title = COALESCE(excluded.news_chat_title, copy_mirror_news_api.news_chat_title),
            status = excluded.status,
            updated_at = excluded.updated_at
        """,
        (
            int(user_id),
            scope_type,
            int(scope_id),
            ",".join(geos),
            chat_id,
            chat_title or "",
            st,
            stamp,
            stamp,
        ),
    )
    conn.commit()


def set_scope_news_chat(
    user_id: int,
    scope_type: str,
    scope_id: int,
    news_chat_id: int,
    news_chat_title: str | None,
) -> None:
    upsert_scope_news_api(
        user_id,
        scope_type,
        scope_id,
        news_chat_id=int(news_chat_id),
        news_chat_title=news_chat_title or "",
    )


def news_chat_conflicts_with_donor_approve(
    user_id: int, scope_type: str, scope_id: int, news_chat_id: int | None
) -> bool:
    """Папка з донором не повинна отримувати новини API в чат апруву."""
    if not news_chat_id:
        return False
    from database_functions.copy_mirror_db import get_copy_destination, list_copy_donors

    donors = list_copy_donors(int(user_id), scope_type, int(scope_id))
    if not donors:
        return False
    dest = get_copy_destination(int(user_id), scope_type, int(scope_id))
    if not dest or dest[0] is None:
        return False
    return int(dest[0]) == int(news_chat_id)


def activate_scope_news_api(
    user_id: int, scope_type: str, scope_id: int, selected_geos: list[str]
) -> str | None:
    geos = normalize_selected_geos(selected_geos)
    if not geos:
        return "Оберіть хоча б один регіон GEO."
    info = get_scope_news_api(user_id, scope_type, scope_id)
    if not info or not info.get("news_chat_id"):
        return "Спочатку налаштуйте чат для новин."
    if news_chat_conflicts_with_donor_approve(
        user_id, scope_type, scope_id, info.get("news_chat_id")
    ):
        return "Для папки з донором оберіть окремий чат для новин, не чат апруву."
    upsert_scope_news_api(
        user_id, scope_type, scope_id, selected_geos=geos, status="active"
    )
    return None


def deactivate_scope_news_api(user_id: int, scope_type: str, scope_id: int) -> None:
    upsert_scope_news_api(user_id, scope_type, scope_id, status="inactive")


def list_active_news_api_scopes() -> list[dict]:
    cursor.execute(
        """
        SELECT user_id, scope_type, scope_id, selected_geos, news_chat_id, last_checked_at
        FROM copy_mirror_news_api
        WHERE status = 'active' AND news_chat_id IS NOT NULL
        """
    )
    rows = cursor.fetchall()
    out = []
    for r in rows:
        geos = normalize_selected_geos((r[3] or "").split(",") if r[3] else [])
        if not geos:
            continue
        if news_chat_conflicts_with_donor_approve(int(r[0]), str(r[1]), int(r[2]), int(r[4])):
            continue
        out.append(
            {
                "user_id": int(r[0]),
                "scope_type": str(r[1]),
                "scope_id": int(r[2]),
                "selected_geos": geos,
                "news_chat_id": int(r[4]),
                "last_checked_at": r[5],
            }
        )
    return out


def update_scope_news_last_checked(
    user_id: int, scope_type: str, scope_id: int, last_checked_at: str
) -> None:
    cursor.execute(
        """
        UPDATE copy_mirror_news_api
        SET last_checked_at = ?, updated_at = ?
        WHERE user_id = ? AND scope_type = ? AND scope_id = ?
        """,
        (last_checked_at, _now(), int(user_id), scope_type, int(scope_id)),
    )
    conn.commit()


def news_already_seen(scope_type: str, scope_id: int, news_key: str) -> bool:
    cursor.execute(
        """
        SELECT 1 FROM copy_mirror_news_seen
        WHERE scope_type = ? AND scope_id = ? AND news_key = ?
        """,
        (scope_type, int(scope_id), news_key),
    )
    return cursor.fetchone() is not None


def mark_news_seen(scope_type: str, scope_id: int, news_key: str) -> None:
    cursor.execute(
        """
        INSERT OR IGNORE INTO copy_mirror_news_seen
            (scope_type, scope_id, news_key, seen_at)
        VALUES (?, ?, ?, ?)
        """,
        (scope_type, int(scope_id), news_key, _now()),
    )
    conn.commit()


def purge_old_news_seen(*, days: int = 7) -> int:
    """Delete GEO seen keys older than N days (TZ retention)."""
    days = max(1, int(days))
    cursor.execute(
        """
        DELETE FROM copy_mirror_news_seen
        WHERE datetime(seen_at) < datetime('now', ?)
        """,
        (f"-{days} days",),
    )
    deleted = cursor.rowcount if cursor.rowcount is not None else 0
    conn.commit()
    return int(deleted or 0)


def count_seen_last_days(scope_type: str, scope_id: int, *, days: int = 1) -> int:
    days = max(1, int(days))
    cursor.execute(
        """
        SELECT COUNT(*) FROM copy_mirror_news_seen
        WHERE scope_type = ? AND scope_id = ?
          AND datetime(seen_at) >= datetime('now', ?)
        """,
        (scope_type, int(scope_id), f"-{days} days"),
    )
    row = cursor.fetchone()
    return int(row[0] or 0) if row else 0
