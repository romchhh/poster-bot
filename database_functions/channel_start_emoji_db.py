"""Premium start-emoji pool per channel (tariff caps: START 1 / PRO 3 / ULTRA 10)."""

from __future__ import annotations

import hashlib
import random
import re

from database_functions.connection import conn, cursor

START_EMOJI_MODES = ("all", "random", "by_text", "sequential")

START_EMOJI_MODE_LABELS = {
    "all": "Усі разом",
    "random": "Випадково",
    "by_text": "За текстом",
    "sequential": "По черзі",
}


def create_channel_start_emoji_table():
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_start_emoji (
            channel_id INTEGER PRIMARY KEY,
            emoji_id TEXT NOT NULL,
            emoji_text TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_start_emoji_pool (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER NOT NULL,
            emoji_id TEXT NOT NULL,
            emoji_text TEXT NOT NULL,
            UNIQUE(channel_id, emoji_id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_start_emoji_settings (
            channel_id INTEGER PRIMARY KEY,
            mode TEXT NOT NULL DEFAULT 'random',
            seq INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    _migrate_legacy_to_pool()


def _migrate_legacy_to_pool() -> None:
    cursor.execute("SELECT channel_id, emoji_id, emoji_text FROM channel_start_emoji")
    for channel_id, emoji_id, emoji_text in cursor.fetchall():
        cursor.execute(
            """
            INSERT OR IGNORE INTO channel_start_emoji_pool (channel_id, emoji_id, emoji_text)
            VALUES (?, ?, ?)
            """,
            (int(channel_id), emoji_id, emoji_text),
        )
    conn.commit()


def list_channel_start_emoji_pool(channel_id: int) -> list[tuple[str, str]]:
    return [(emoji_id, emoji_text) for _id, emoji_id, emoji_text in list_channel_start_emoji_pool_rows(channel_id)]


def list_channel_start_emoji_pool_rows(
    channel_id: int,
) -> list[tuple[int, str, str]]:
    cursor.execute(
        """
        SELECT id, emoji_id, emoji_text FROM channel_start_emoji_pool
        WHERE channel_id = ?
        ORDER BY id ASC
        """,
        (int(channel_id),),
    )
    return [(int(r[0]), str(r[1]), str(r[2])) for r in cursor.fetchall()]


def count_channel_start_emoji_pool(channel_id: int) -> int:
    cursor.execute(
        "SELECT COUNT(*) FROM channel_start_emoji_pool WHERE channel_id = ?",
        (int(channel_id),),
    )
    return int(cursor.fetchone()[0] or 0)


def get_channel_start_emoji(channel_id: int):
    """Backward-compatible: first pool item (or legacy row)."""
    pool = list_channel_start_emoji_pool(channel_id)
    if pool:
        return pool[0][0], pool[0][1]
    cursor.execute(
        "SELECT emoji_id, emoji_text FROM channel_start_emoji WHERE channel_id = ?",
        (int(channel_id),),
    )
    row = cursor.fetchone()
    if not row:
        return None, None
    return row[0], row[1]


def get_channel_start_emoji_mode(channel_id: int) -> str:
    cursor.execute(
        "SELECT mode FROM channel_start_emoji_settings WHERE channel_id = ?",
        (int(channel_id),),
    )
    row = cursor.fetchone()
    mode = str(row[0]).strip() if row and row[0] else "random"
    return mode if mode in START_EMOJI_MODES else "random"


def set_channel_start_emoji_mode(channel_id: int, mode: str) -> str:
    chosen = mode if mode in START_EMOJI_MODES else "random"
    cursor.execute(
        """
        INSERT INTO channel_start_emoji_settings (channel_id, mode, seq)
        VALUES (?, ?, 0)
        ON CONFLICT(channel_id) DO UPDATE SET mode = excluded.mode
        """,
        (int(channel_id), chosen),
    )
    conn.commit()
    return chosen


def _bump_channel_start_emoji_seq(channel_id: int) -> int:
    cursor.execute(
        """
        INSERT INTO channel_start_emoji_settings (channel_id, mode, seq)
        VALUES (?, 'sequential', 1)
        ON CONFLICT(channel_id) DO UPDATE SET seq = seq + 1
        """,
        (int(channel_id),),
    )
    conn.commit()
    cursor.execute(
        "SELECT seq FROM channel_start_emoji_settings WHERE channel_id = ?",
        (int(channel_id),),
    )
    row = cursor.fetchone()
    return int(row[0] or 1) - 1


def _normalize_for_hash(text: str) -> str:
    plain = re.sub(r"<[^>]+>", " ", text or "")
    plain = re.sub(r"\s+", " ", plain).strip().lower()
    return plain[:500]


def pick_channel_start_emojis(
    channel_id: int, post_text: str = ""
) -> list[tuple[str, str]]:
    """Емодзі на початок поста за режимом каналу."""
    pool = list_channel_start_emoji_pool(channel_id)
    if not pool:
        emoji_id, emoji_text = get_channel_start_emoji(channel_id)
        if emoji_id and emoji_text:
            return [(str(emoji_id), str(emoji_text))]
        return []
    if len(pool) == 1:
        return [pool[0]]

    mode = get_channel_start_emoji_mode(channel_id)
    if mode == "all":
        return list(pool)
    if mode == "by_text":
        key = _normalize_for_hash(post_text)
        if not key:
            return [random.choice(pool)]
        idx = int(hashlib.md5(key.encode("utf-8")).hexdigest(), 16) % len(pool)
        return [pool[idx]]
    if mode == "sequential":
        idx = _bump_channel_start_emoji_seq(channel_id) % len(pool)
        return [pool[idx]]
    return [random.choice(pool)]


def pick_channel_start_emoji(channel_id: int, *, mode: str = "random"):
    """Перше обране емодзі. mode лишено для сумісності викликів."""
    del mode
    items = pick_channel_start_emojis(channel_id)
    if not items:
        return None, None
    return items[0]


def save_channel_start_emoji(channel_id: int, emoji_id: str, emoji_text: str) -> bool:
    """Add to pool (+ keep legacy single-row synced to first item)."""
    cursor.execute(
        """
        INSERT OR IGNORE INTO channel_start_emoji_pool (channel_id, emoji_id, emoji_text)
        VALUES (?, ?, ?)
        """,
        (int(channel_id), emoji_id, emoji_text),
    )
    _sync_legacy_start_emoji(channel_id)
    return True


def _sync_legacy_start_emoji(channel_id: int) -> None:
    pool = list_channel_start_emoji_pool(channel_id)
    if pool:
        cursor.execute(
            """
            INSERT INTO channel_start_emoji (channel_id, emoji_id, emoji_text)
            VALUES (?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET
                emoji_id = excluded.emoji_id,
                emoji_text = excluded.emoji_text
            """,
            (int(channel_id), pool[0][0], pool[0][1]),
        )
    else:
        cursor.execute(
            "DELETE FROM channel_start_emoji WHERE channel_id = ?",
            (int(channel_id),),
        )
    conn.commit()


def remove_channel_start_emoji_entry(entry_id: int) -> int | None:
    cursor.execute(
        "SELECT channel_id FROM channel_start_emoji_pool WHERE id = ?",
        (int(entry_id),),
    )
    row = cursor.fetchone()
    if not row:
        return None
    channel_id = int(row[0])
    cursor.execute(
        "DELETE FROM channel_start_emoji_pool WHERE id = ?",
        (int(entry_id),),
    )
    conn.commit()
    _sync_legacy_start_emoji(channel_id)
    return channel_id


def remove_channel_start_emoji(channel_id: int, emoji_id: str | None = None) -> bool:
    if emoji_id:
        cursor.execute(
            "DELETE FROM channel_start_emoji_pool WHERE channel_id = ? AND emoji_id = ?",
            (int(channel_id), emoji_id),
        )
    else:
        cursor.execute(
            "DELETE FROM channel_start_emoji_pool WHERE channel_id = ?",
            (int(channel_id),),
        )
    _sync_legacy_start_emoji(channel_id)
    return True
