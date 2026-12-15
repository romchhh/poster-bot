"""Per-scope RSS (news_pool) and Threads subscriptions for copy/mirror."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from database_functions.connection import conn, cursor


RSS_PSEUDO_DONOR_CHAT_ID = -900_000_000_000_02
THREADS_PSEUDO_DONOR_CHAT_ID = -900_000_000_000_03

RSS_DEFAULT_SETTINGS: dict[str, Any] = {
    "max_per_poll": 5,
    "seed_on_enable": 3,
    "ukraine_only_world": True,
    "include_partial": False,
    "require_image": False,
    "min_body_chars": 0,
}

THREADS_DEFAULT_SETTINGS: dict[str, Any] = {
    "max_per_poll": 5,
    "collect_limit": 15,
    "max_age_hours": 48,
    "min_length": 40,
    "min_likes": 0,
    "skip_replies": True,
    "require_media": False,
    "verified_only": False,
    "download_media": True,
    "stop_words": [],
}
_THR_MIN_LIKES = (0, 1, 5, 20, 50)

_RSS_MAX_PER = (1, 3, 5, 8, 10)
_RSS_SEED = (0, 1, 3, 5)
_RSS_MIN_BODY = (0, 80, 200, 400)
_THR_MAX_PER = (1, 3, 5, 8, 10)
_THR_COLLECT = (10, 15, 20, 30)
_THR_AGE = (12, 24, 48, 72, 0)  # 0 = без обмеження
_THR_MIN_LEN = (0, 20, 40, 80, 120)


def create_copy_mirror_feeds_tables() -> None:
    cursor.executescript(
        """
        CREATE TABLE IF NOT EXISTS copy_mirror_rss (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            scope_type TEXT NOT NULL CHECK(scope_type IN ('folder', 'channel')),
            scope_id INTEGER NOT NULL,
            selected_sources TEXT NOT NULL DEFAULT '[]',
            news_chat_id INTEGER,
            news_chat_title TEXT,
            status TEXT NOT NULL DEFAULT 'inactive',
            settings TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, scope_type, scope_id)
        );

        CREATE TABLE IF NOT EXISTS copy_mirror_threads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            scope_type TEXT NOT NULL CHECK(scope_type IN ('folder', 'channel')),
            scope_id INTEGER NOT NULL,
            keywords TEXT NOT NULL DEFAULT '[]',
            topics TEXT NOT NULL DEFAULT '[]',
            profiles TEXT NOT NULL DEFAULT '[]',
            news_chat_id INTEGER,
            news_chat_title TEXT,
            status TEXT NOT NULL DEFAULT 'inactive',
            settings TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(user_id, scope_type, scope_id)
        );

        CREATE TABLE IF NOT EXISTS copy_mirror_feed_seen (
            source_kind TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id INTEGER NOT NULL,
            item_key TEXT NOT NULL,
            seen_at TEXT NOT NULL,
            PRIMARY KEY (source_kind, scope_type, scope_id, item_key)
        );
        """
    )
    conn.commit()
    _ensure_column("copy_mirror_rss", "settings", "TEXT NOT NULL DEFAULT '{}'")
    _ensure_column("copy_mirror_threads", "settings", "TEXT NOT NULL DEFAULT '{}'")


def _ensure_column(table: str, column: str, decl: str) -> None:
    cursor.execute(f"PRAGMA table_info({table})")
    cols = {row[1] for row in cursor.fetchall()}
    if column not in cols:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        conn.commit()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()]
    except Exception:
        pass
    return [p.strip() for p in str(raw).split(",") if p.strip()]


def _dump_list(items: list[str] | None) -> str:
    return json.dumps(list(items or []), ensure_ascii=False)


def _parse_settings(raw: str | None, defaults: dict[str, Any]) -> dict[str, Any]:
    out = dict(defaults)
    if not raw:
        return out
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            out.update({k: v for k, v in data.items() if k in defaults or k == "stop_words"})
    except Exception:
        pass
    # normalize types
    for key in (
        "max_per_poll",
        "seed_on_enable",
        "min_body_chars",
        "collect_limit",
        "max_age_hours",
        "min_length",
        "min_likes",
    ):
        if key in out:
            try:
                out[key] = int(out[key])
            except (TypeError, ValueError):
                out[key] = defaults.get(key, 0)
    for key in (
        "ukraine_only_world",
        "include_partial",
        "require_image",
        "skip_replies",
        "require_media",
        "verified_only",
        "download_media",
    ):
        if key in out:
            out[key] = bool(out[key])
    if "stop_words" in out and not isinstance(out["stop_words"], list):
        out["stop_words"] = _json_list(str(out["stop_words"]))
    elif "stop_words" in out:
        out["stop_words"] = [str(x).strip() for x in out["stop_words"] if str(x).strip()]
    return out


def _dump_settings(settings: dict[str, Any] | None, defaults: dict[str, Any]) -> str:
    merged = _parse_settings(json.dumps(settings or {}), defaults)
    return json.dumps(merged, ensure_ascii=False)


def _cycle(values: tuple, current, *, default=None):
    cur = current if current is not None else default
    try:
        idx = list(values).index(cur)
        return values[(idx + 1) % len(values)]
    except ValueError:
        return values[0]


# ── RSS ──────────────────────────────────────────────────────────────────────


def get_scope_rss(user_id: int, scope_type: str, scope_id: int) -> dict[str, Any] | None:
    cursor.execute(
        """
        SELECT selected_sources, news_chat_id, news_chat_title, status, settings
        FROM copy_mirror_rss
        WHERE user_id=? AND scope_type=? AND scope_id=?
        """,
        (int(user_id), scope_type, int(scope_id)),
    )
    row = cursor.fetchone()
    if not row:
        return None
    return {
        "user_id": int(user_id),
        "scope_type": scope_type,
        "scope_id": int(scope_id),
        "selected_sources": _json_list(row[0]),
        "news_chat_id": int(row[1]) if row[1] is not None else None,
        "news_chat_title": row[2],
        "status": row[3] or "inactive",
        "active": (row[3] or "") == "active",
        "settings": _parse_settings(row[4] if len(row) > 4 else None, RSS_DEFAULT_SETTINGS),
    }


def upsert_scope_rss(
    user_id: int,
    scope_type: str,
    scope_id: int,
    *,
    selected_sources: list[str] | None = None,
    news_chat_id: int | None = None,
    news_chat_title: str | None = None,
    status: str | None = None,
    settings: dict[str, Any] | None = None,
) -> None:
    existing = get_scope_rss(user_id, scope_type, scope_id)
    sources = (
        list(selected_sources)
        if selected_sources is not None
        else (existing["selected_sources"] if existing else [])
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
    conf = (
        _parse_settings(json.dumps(settings), RSS_DEFAULT_SETTINGS)
        if settings is not None
        else (existing["settings"] if existing else dict(RSS_DEFAULT_SETTINGS))
    )
    stamp = _now()
    cursor.execute(
        """
        INSERT INTO copy_mirror_rss
            (user_id, scope_type, scope_id, selected_sources, news_chat_id,
             news_chat_title, status, settings, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, scope_type, scope_id) DO UPDATE SET
            selected_sources = excluded.selected_sources,
            news_chat_id = COALESCE(excluded.news_chat_id, copy_mirror_rss.news_chat_id),
            news_chat_title = COALESCE(excluded.news_chat_title, copy_mirror_rss.news_chat_title),
            status = excluded.status,
            settings = excluded.settings,
            updated_at = excluded.updated_at
        """,
        (
            int(user_id),
            scope_type,
            int(scope_id),
            _dump_list(sources),
            chat_id,
            chat_title,
            st,
            _dump_settings(conf, RSS_DEFAULT_SETTINGS),
            stamp,
            stamp,
        ),
    )
    conn.commit()


def update_scope_rss_settings(
    user_id: int, scope_type: str, scope_id: int, **patch: Any
) -> dict[str, Any]:
    info = get_scope_rss(user_id, scope_type, scope_id)
    conf = dict((info or {}).get("settings") or RSS_DEFAULT_SETTINGS)
    conf.update(patch)
    upsert_scope_rss(user_id, scope_type, scope_id, settings=conf)
    return _parse_settings(json.dumps(conf), RSS_DEFAULT_SETTINGS)


def cycle_rss_setting(user_id: int, scope_type: str, scope_id: int, key: str) -> dict[str, Any]:
    info = get_scope_rss(user_id, scope_type, scope_id)
    conf = dict((info or {}).get("settings") or RSS_DEFAULT_SETTINGS)
    if key == "max_per_poll":
        conf[key] = _cycle(_RSS_MAX_PER, conf.get(key), default=5)
    elif key == "seed_on_enable":
        conf[key] = _cycle(_RSS_SEED, conf.get(key), default=3)
    elif key == "min_body_chars":
        conf[key] = _cycle(_RSS_MIN_BODY, conf.get(key), default=0)
    elif key in ("ukraine_only_world", "include_partial", "require_image"):
        conf[key] = not bool(conf.get(key))
    else:
        return conf
    upsert_scope_rss(user_id, scope_type, scope_id, settings=conf)
    return _parse_settings(json.dumps(conf), RSS_DEFAULT_SETTINGS)


def set_scope_rss_chat(
    user_id: int, scope_type: str, scope_id: int, chat_id: int, title: str | None
) -> None:
    upsert_scope_rss(
        user_id,
        scope_type,
        scope_id,
        news_chat_id=int(chat_id),
        news_chat_title=title,
    )


def activate_scope_rss(
    user_id: int, scope_type: str, scope_id: int, sources: list[str]
) -> str | None:
    if not sources:
        return "Оберіть хоча б одне джерело."
    info = get_scope_rss(user_id, scope_type, scope_id)
    if not info or not info.get("news_chat_id"):
        return "Спочатку оберіть окремий чат для RSS-новин."
    upsert_scope_rss(
        user_id, scope_type, scope_id, selected_sources=sources, status="active"
    )
    return None


def deactivate_scope_rss(user_id: int, scope_type: str, scope_id: int) -> None:
    upsert_scope_rss(user_id, scope_type, scope_id, status="inactive")


def list_active_rss_scopes() -> list[dict[str, Any]]:
    cursor.execute(
        """
        SELECT user_id, scope_type, scope_id, selected_sources, news_chat_id,
               news_chat_title, settings
        FROM copy_mirror_rss
        WHERE status='active' AND news_chat_id IS NOT NULL
        """
    )
    out = []
    for row in cursor.fetchall():
        sources = _json_list(row[3])
        if not sources:
            continue
        out.append(
            {
                "user_id": int(row[0]),
                "scope_type": row[1],
                "scope_id": int(row[2]),
                "selected_sources": sources,
                "news_chat_id": int(row[4]),
                "news_chat_title": row[5],
                "settings": _parse_settings(
                    row[6] if len(row) > 6 else None, RSS_DEFAULT_SETTINGS
                ),
            }
        )
    return out


# ── Threads ──────────────────────────────────────────────────────────────────


def get_scope_threads(user_id: int, scope_type: str, scope_id: int) -> dict[str, Any] | None:
    cursor.execute(
        """
        SELECT keywords, topics, profiles, news_chat_id, news_chat_title, status, settings
        FROM copy_mirror_threads
        WHERE user_id=? AND scope_type=? AND scope_id=?
        """,
        (int(user_id), scope_type, int(scope_id)),
    )
    row = cursor.fetchone()
    if not row:
        return None
    return {
        "user_id": int(user_id),
        "scope_type": scope_type,
        "scope_id": int(scope_id),
        "keywords": _json_list(row[0]),
        "topics": _json_list(row[1]),
        "profiles": _json_list(row[2]),
        "news_chat_id": int(row[3]) if row[3] is not None else None,
        "news_chat_title": row[4],
        "status": row[5] or "inactive",
        "active": (row[5] or "") == "active",
        "settings": _parse_settings(
            row[6] if len(row) > 6 else None, THREADS_DEFAULT_SETTINGS
        ),
    }


def upsert_scope_threads(
    user_id: int,
    scope_type: str,
    scope_id: int,
    *,
    keywords: list[str] | None = None,
    topics: list[str] | None = None,
    profiles: list[str] | None = None,
    news_chat_id: int | None = None,
    news_chat_title: str | None = None,
    status: str | None = None,
    settings: dict[str, Any] | None = None,
) -> None:
    existing = get_scope_threads(user_id, scope_type, scope_id)
    kws = keywords if keywords is not None else (existing["keywords"] if existing else [])
    tps = topics if topics is not None else (existing["topics"] if existing else [])
    prs = profiles if profiles is not None else (existing["profiles"] if existing else [])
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
    conf = (
        _parse_settings(json.dumps(settings), THREADS_DEFAULT_SETTINGS)
        if settings is not None
        else (existing["settings"] if existing else dict(THREADS_DEFAULT_SETTINGS))
    )
    stamp = _now()
    cursor.execute(
        """
        INSERT INTO copy_mirror_threads
            (user_id, scope_type, scope_id, keywords, topics, profiles,
             news_chat_id, news_chat_title, status, settings, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, scope_type, scope_id) DO UPDATE SET
            keywords = excluded.keywords,
            topics = excluded.topics,
            profiles = excluded.profiles,
            news_chat_id = COALESCE(excluded.news_chat_id, copy_mirror_threads.news_chat_id),
            news_chat_title = COALESCE(excluded.news_chat_title, copy_mirror_threads.news_chat_title),
            status = excluded.status,
            settings = excluded.settings,
            updated_at = excluded.updated_at
        """,
        (
            int(user_id),
            scope_type,
            int(scope_id),
            _dump_list(kws),
            _dump_list(tps),
            _dump_list(prs),
            chat_id,
            chat_title,
            st,
            _dump_settings(conf, THREADS_DEFAULT_SETTINGS),
            stamp,
            stamp,
        ),
    )
    conn.commit()


def update_scope_threads_settings(
    user_id: int, scope_type: str, scope_id: int, **patch: Any
) -> dict[str, Any]:
    info = get_scope_threads(user_id, scope_type, scope_id)
    conf = dict((info or {}).get("settings") or THREADS_DEFAULT_SETTINGS)
    conf.update(patch)
    upsert_scope_threads(user_id, scope_type, scope_id, settings=conf)
    return _parse_settings(json.dumps(conf), THREADS_DEFAULT_SETTINGS)


def cycle_threads_setting(
    user_id: int, scope_type: str, scope_id: int, key: str
) -> dict[str, Any]:
    info = get_scope_threads(user_id, scope_type, scope_id)
    conf = dict((info or {}).get("settings") or THREADS_DEFAULT_SETTINGS)
    if key == "max_per_poll":
        conf[key] = _cycle(_THR_MAX_PER, conf.get(key), default=5)
    elif key == "collect_limit":
        conf[key] = _cycle(_THR_COLLECT, conf.get(key), default=15)
    elif key == "max_age_hours":
        conf[key] = _cycle(_THR_AGE, conf.get(key), default=48)
    elif key == "min_length":
        conf[key] = _cycle(_THR_MIN_LEN, conf.get(key), default=40)
    elif key == "min_likes":
        conf[key] = _cycle(_THR_MIN_LIKES, conf.get(key), default=0)
    elif key in ("skip_replies", "require_media", "verified_only", "download_media"):
        conf[key] = not bool(conf.get(key))
    else:
        return conf
    upsert_scope_threads(user_id, scope_type, scope_id, settings=conf)
    return _parse_settings(json.dumps(conf), THREADS_DEFAULT_SETTINGS)


def set_scope_threads_chat(
    user_id: int, scope_type: str, scope_id: int, chat_id: int, title: str | None
) -> None:
    upsert_scope_threads(
        user_id,
        scope_type,
        scope_id,
        news_chat_id=int(chat_id),
        news_chat_title=title,
    )


def activate_scope_threads(
    user_id: int, scope_type: str, scope_id: int
) -> str | None:
    info = get_scope_threads(user_id, scope_type, scope_id)
    if not info or not info.get("news_chat_id"):
        return "Спочатку оберіть окремий чат для Threads."
    if not (info.get("keywords") or info.get("topics") or info.get("profiles")):
        return "Додайте ключові слова, теми або профілі."
    upsert_scope_threads(user_id, scope_type, scope_id, status="active")
    return None


def deactivate_scope_threads(user_id: int, scope_type: str, scope_id: int) -> None:
    upsert_scope_threads(user_id, scope_type, scope_id, status="inactive")


def list_active_threads_scopes() -> list[dict[str, Any]]:
    cursor.execute(
        """
        SELECT user_id, scope_type, scope_id, keywords, topics, profiles,
               news_chat_id, news_chat_title, settings
        FROM copy_mirror_threads
        WHERE status='active' AND news_chat_id IS NOT NULL
        """
    )
    out = []
    for row in cursor.fetchall():
        kws, tps, prs = _json_list(row[3]), _json_list(row[4]), _json_list(row[5])
        if not (kws or tps or prs):
            continue
        out.append(
            {
                "user_id": int(row[0]),
                "scope_type": row[1],
                "scope_id": int(row[2]),
                "keywords": kws,
                "topics": tps,
                "profiles": prs,
                "news_chat_id": int(row[6]),
                "news_chat_title": row[7],
                "settings": _parse_settings(
                    row[8] if len(row) > 8 else None, THREADS_DEFAULT_SETTINGS
                ),
            }
        )
    return out


# ── seen ─────────────────────────────────────────────────────────────────────


def feed_already_seen(
    source_kind: str, scope_type: str, scope_id: int, item_key: str
) -> bool:
    cursor.execute(
        """
        SELECT 1 FROM copy_mirror_feed_seen
        WHERE source_kind=? AND scope_type=? AND scope_id=? AND item_key=?
        """,
        (source_kind, scope_type, int(scope_id), str(item_key)),
    )
    return cursor.fetchone() is not None


def mark_feed_seen(
    source_kind: str, scope_type: str, scope_id: int, item_key: str
) -> None:
    cursor.execute(
        """
        INSERT OR IGNORE INTO copy_mirror_feed_seen
            (source_kind, scope_type, scope_id, item_key, seen_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (source_kind, scope_type, int(scope_id), str(item_key), _now()),
    )
    conn.commit()


def try_claim_feed_seen(
    source_kind: str, scope_type: str, scope_id: int, item_key: str
) -> bool:
    """Atomic dedup claim before deliver (INSERT OR IGNORE). True = this caller won."""
    cursor.execute(
        """
        INSERT OR IGNORE INTO copy_mirror_feed_seen
            (source_kind, scope_type, scope_id, item_key, seen_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (source_kind, scope_type, int(scope_id), str(item_key), _now()),
    )
    conn.commit()
    return cursor.rowcount == 1


def release_feed_seen(
    source_kind: str, scope_type: str, scope_id: int, item_key: str
) -> None:
    """Drop claim so a failed deliver can be retried on the next poll."""
    cursor.execute(
        """
        DELETE FROM copy_mirror_feed_seen
        WHERE source_kind=? AND scope_type=? AND scope_id=? AND item_key=?
        """,
        (source_kind, scope_type, int(scope_id), str(item_key)),
    )
    conn.commit()


def purge_old_feed_seen(days: int = 14) -> int:
    days = max(1, int(days))
    cursor.execute(
        """
        DELETE FROM copy_mirror_feed_seen
        WHERE datetime(seen_at) < datetime('now', ?)
        """,
        (f"-{days} days",),
    )
    deleted = cursor.rowcount if cursor.rowcount is not None else 0
    conn.commit()
    return int(deleted or 0)
