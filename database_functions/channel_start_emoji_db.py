"""Premium start-emoji pool per channel (tariff caps: START 1 / PRO 3 / ULTRA 10)."""

from __future__ import annotations

import random

from database_functions.connection import conn, cursor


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
    cursor.execute(
        """
        SELECT emoji_id, emoji_text FROM channel_start_emoji_pool
        WHERE channel_id = ?
        ORDER BY id ASC
        """,
        (int(channel_id),),
    )
    return [(str(r[0]), str(r[1])) for r in cursor.fetchall()]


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


def pick_channel_start_emoji(channel_id: int, *, mode: str = "random"):
    """Return (emoji_id, emoji_text) from pool; random by default (§7.1)."""
    pool = list_channel_start_emoji_pool(channel_id)
    if not pool:
        return get_channel_start_emoji(channel_id)
    if mode == "all":
        return pool[0][0], pool[0][1]
    return random.choice(pool)


def save_channel_start_emoji(channel_id: int, emoji_id: str, emoji_text: str) -> bool:
    """Add to pool (+ keep legacy single-row synced to first item)."""
    cursor.execute(
        """
        INSERT OR IGNORE INTO channel_start_emoji_pool (channel_id, emoji_id, emoji_text)
        VALUES (?, ?, ?)
        """,
        (int(channel_id), emoji_id, emoji_text),
    )
    # Sync legacy table to first pool emoji for older readers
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
    conn.commit()
    return True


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
    return True
