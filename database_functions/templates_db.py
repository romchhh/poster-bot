"""Template Media (ULTRA): per-channel media templates keyed by theme/persona."""

from __future__ import annotations

from database_functions.connection import conn, cursor


def create_templates_tables() -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS media_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            template_key TEXT NOT NULL,
            display_name TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT 'photo',
            media_file_id TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(channel_id, template_key)
        )
        """
    )
    conn.commit()


def upsert_template(
    *,
    user_id: int,
    channel_id: int,
    template_key: str,
    display_name: str,
    media_type: str,
    media_file_id: str,
) -> bool:
    key = (template_key or "").strip().lower()[:40]
    if not key or not media_file_id:
        return False
    cursor.execute(
        """
        INSERT INTO media_templates
            (user_id, channel_id, template_key, display_name, media_type, media_file_id)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(channel_id, template_key) DO UPDATE SET
            display_name = excluded.display_name,
            media_type = excluded.media_type,
            media_file_id = excluded.media_file_id,
            user_id = excluded.user_id
        """,
        (
            int(user_id),
            int(channel_id),
            key,
            (display_name or key)[:80],
            media_type or "photo",
            media_file_id,
        ),
    )
    conn.commit()
    return True


def list_templates_for_channel(channel_id: int) -> list[dict]:
    cursor.execute(
        """
        SELECT id, template_key, display_name, media_type, media_file_id
        FROM media_templates WHERE channel_id = ?
        ORDER BY display_name
        """,
        (int(channel_id),),
    )
    return [
        {
            "id": int(r[0]),
            "template_key": r[1],
            "display_name": r[2],
            "media_type": r[3],
            "media_file_id": r[4],
        }
        for r in cursor.fetchall()
    ]


def list_template_keys_for_user(user_id: int) -> list[str]:
    cursor.execute(
        """
        SELECT DISTINCT template_key FROM media_templates
        WHERE user_id = ?
        ORDER BY template_key
        """,
        (int(user_id),),
    )
    return [str(r[0]) for r in cursor.fetchall()]


def get_template(channel_id: int, template_key: str) -> dict | None:
    cursor.execute(
        """
        SELECT id, template_key, display_name, media_type, media_file_id
        FROM media_templates
        WHERE channel_id = ? AND template_key = ?
        """,
        (int(channel_id), (template_key or "").strip().lower()),
    )
    row = cursor.fetchone()
    if not row:
        return None
    return {
        "id": int(row[0]),
        "template_key": row[1],
        "display_name": row[2],
        "media_type": row[3],
        "media_file_id": row[4],
    }


def delete_template(template_id: int, user_id: int) -> bool:
    cursor.execute(
        "DELETE FROM media_templates WHERE id = ? AND user_id = ?",
        (int(template_id), int(user_id)),
    )
    conn.commit()
    return cursor.rowcount > 0
