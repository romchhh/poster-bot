"""ULTRA folder editors + access helpers (§9)."""

from __future__ import annotations

from datetime import datetime

from database_functions.connection import conn, cursor


def create_folder_editors_table() -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS folder_editors (
            folder_id INTEGER NOT NULL,
            editor_user_id INTEGER NOT NULL,
            added_at TEXT NOT NULL,
            PRIMARY KEY (folder_id, editor_user_id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS editor_token_journal (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            editor_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            note TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()


def add_folder_editor(folder_id: int, editor_user_id: int) -> bool:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        cursor.execute(
            """
            INSERT INTO folder_editors (folder_id, editor_user_id, added_at)
            VALUES (?, ?, ?)
            """,
            (int(folder_id), int(editor_user_id), stamp),
        )
        conn.commit()
        return True
    except Exception:
        return False


def remove_folder_editor(folder_id: int, editor_user_id: int) -> bool:
    cursor.execute(
        "DELETE FROM folder_editors WHERE folder_id = ? AND editor_user_id = ?",
        (int(folder_id), int(editor_user_id)),
    )
    conn.commit()
    return cursor.rowcount > 0


def is_folder_editor(folder_id: int, editor_user_id: int) -> bool:
    if not folder_id or not editor_user_id:
        return False
    cursor.execute(
        """
        SELECT 1 FROM folder_editors
        WHERE folder_id = ? AND editor_user_id = ?
        LIMIT 1
        """,
        (int(folder_id), int(editor_user_id)),
    )
    return cursor.fetchone() is not None


def list_folder_editors(folder_id: int) -> list[int]:
    cursor.execute(
        "SELECT editor_user_id FROM folder_editors WHERE folder_id = ? ORDER BY added_at",
        (int(folder_id),),
    )
    return [int(r[0]) for r in cursor.fetchall()]


def list_folders_for_editor(editor_user_id: int) -> list[int]:
    cursor.execute(
        "SELECT folder_id FROM folder_editors WHERE editor_user_id = ?",
        (int(editor_user_id),),
    )
    return [int(r[0]) for r in cursor.fetchall()]


def log_editor_token_transfer(
    owner_id: int, editor_id: int, amount: float, note: str = ""
) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute(
        """
        INSERT INTO editor_token_journal (owner_id, editor_id, amount, note, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (int(owner_id), int(editor_id), float(amount), (note or "")[:200], stamp),
    )
    conn.commit()


def list_editor_token_journal(owner_id: int, limit: int = 30) -> list[tuple]:
    cursor.execute(
        """
        SELECT editor_id, amount, note, created_at
        FROM editor_token_journal
        WHERE owner_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (int(owner_id), int(limit)),
    )
    return cursor.fetchall()
