from datetime import datetime

from database_functions.connection import conn, cursor
from utils.premium_emoji_html import premium_emoji_canonical_to_html


def _normalize_signature_row(row):
    if not row:
        return row
    values = list(row)
    if len(values) > 3:
        values[3] = premium_emoji_canonical_to_html(values[3] or "")
    return tuple(values)


def _rewrite_stored_premium_emoji_signatures() -> None:
    cursor.execute("SELECT id, signature_text FROM auto_signatures")
    changed = False
    for signature_id, signature_text in cursor.fetchall():
        converted = premium_emoji_canonical_to_html(signature_text or "")
        if converted != (signature_text or ""):
            cursor.execute(
                "UPDATE auto_signatures SET signature_text = ? WHERE id = ?",
                (converted, int(signature_id)),
            )
            changed = True
    if changed:
        conn.commit()


def _ensure_is_default_column() -> None:
    cursor.execute("PRAGMA table_info(auto_signatures)")
    cols = {row[1] for row in cursor.fetchall()}
    if "is_default" not in cols:
        cursor.execute(
            "ALTER TABLE auto_signatures ADD COLUMN is_default INTEGER DEFAULT 0"
        )
        conn.commit()


def _ensure_one_default_per_channel() -> None:
    """Якщо в каналі є підписи, але жоден не дефолтний — позначити найстаріший."""
    cursor.execute("SELECT DISTINCT channel_id FROM auto_signatures")
    for (cid,) in cursor.fetchall():
        cursor.execute(
            """
            SELECT COUNT(*) FROM auto_signatures
            WHERE channel_id = ? AND COALESCE(is_default, 0) = 1
            """,
            (cid,),
        )
        if int(cursor.fetchone()[0] or 0) > 0:
            continue
        cursor.execute(
            """
            SELECT id FROM auto_signatures
            WHERE channel_id = ?
            ORDER BY id ASC
            LIMIT 1
            """,
            (cid,),
        )
        row = cursor.fetchone()
        if row:
            cursor.execute(
                "UPDATE auto_signatures SET is_default = 1 WHERE id = ?",
                (row[0],),
            )
    conn.commit()


def create_auto_signatures_tables():
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS auto_signatures (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER NOT NULL,
            signature_name TEXT NOT NULL,
            signature_text TEXT NOT NULL,
            is_enabled INTEGER DEFAULT 1,
            is_default INTEGER DEFAULT 0,
            created_date TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_auto_sig_settings (
            channel_id INTEGER PRIMARY KEY,
            manual_posting INTEGER DEFAULT 0,
            forwarding INTEGER DEFAULT 0
        )
        """
    )
    conn.commit()
    _ensure_is_default_column()
    _ensure_one_default_per_channel()
    _rewrite_stored_premium_emoji_signatures()


def get_auto_signatures(channel_id: int):
    cursor.execute(
        """
        SELECT id, channel_id, signature_name, signature_text, is_enabled,
               created_date, COALESCE(is_default, 0)
        FROM auto_signatures
        WHERE channel_id = ?
        ORDER BY COALESCE(is_default, 0) DESC, id ASC
        """,
        (int(channel_id),),
    )
    return [_normalize_signature_row(row) for row in cursor.fetchall()]


def get_auto_signature_by_id(signature_id: int):
    cursor.execute(
        """
        SELECT id, channel_id, signature_name, signature_text, is_enabled,
               created_date, COALESCE(is_default, 0)
        FROM auto_signatures
        WHERE id = ?
        """,
        (int(signature_id),),
    )
    return _normalize_signature_row(cursor.fetchone())


def get_auto_signature(channel_id: int, signature_id: int | None = None):
    """Дефолтний увімкнений підпис каналу, або конкретний за id (лише якщо enabled)."""
    cid = int(channel_id)
    if signature_id:
        row = get_auto_signature_by_id(int(signature_id))
        if row and int(row[1]) == cid and int(row[4] or 0):
            return row
        return None
    cursor.execute(
        """
        SELECT id, channel_id, signature_name, signature_text, is_enabled,
               created_date, COALESCE(is_default, 0)
        FROM auto_signatures
        WHERE channel_id = ? AND COALESCE(is_enabled, 1) = 1
        ORDER BY COALESCE(is_default, 0) DESC, id ASC
        LIMIT 1
        """,
        (cid,),
    )
    return _normalize_signature_row(cursor.fetchone())


def add_auto_signature(
    channel_id: int,
    signature_name: str,
    signature_text: str,
    *,
    make_default: bool | None = None,
) -> int | None:
    """Додає підпис. Перший у каналі стає дефолтним."""
    cid = int(channel_id)
    signature_text = premium_emoji_canonical_to_html(signature_text or "")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    existing = get_auto_signatures(cid)
    is_default = 1 if (make_default is True or not existing) else 0
    if is_default and existing:
        cursor.execute(
            "UPDATE auto_signatures SET is_default = 0 WHERE channel_id = ?",
            (cid,),
        )
    cursor.execute(
        """
        INSERT INTO auto_signatures
        (channel_id, signature_name, signature_text, is_enabled, is_default, created_date)
        VALUES (?, ?, ?, 1, ?, ?)
        """,
        (cid, signature_name, signature_text, is_default, now),
    )
    conn.commit()
    return cursor.lastrowid


def update_auto_signature(
    signature_id: int, signature_name: str, signature_text: str
) -> bool:
    signature_text = premium_emoji_canonical_to_html(signature_text or "")
    cursor.execute(
        """
        UPDATE auto_signatures
        SET signature_name = ?, signature_text = ?, is_enabled = 1
        WHERE id = ?
        """,
        (signature_name, signature_text, int(signature_id)),
    )
    conn.commit()
    return cursor.rowcount > 0


def set_default_auto_signature(channel_id: int, signature_id: int) -> bool:
    cid = int(channel_id)
    row = get_auto_signature_by_id(int(signature_id))
    if not row or int(row[1]) != cid:
        return False
    cursor.execute(
        "UPDATE auto_signatures SET is_default = 0 WHERE channel_id = ?",
        (cid,),
    )
    cursor.execute(
        "UPDATE auto_signatures SET is_default = 1 WHERE id = ?",
        (int(signature_id),),
    )
    conn.commit()
    return True


def delete_auto_signature(signature_id: int) -> bool:
    row = get_auto_signature_by_id(int(signature_id))
    if not row:
        return False
    channel_id = int(row[1])
    was_default = bool(row[6]) if len(row) > 6 else False
    cursor.execute("DELETE FROM auto_signatures WHERE id = ?", (int(signature_id),))
    conn.commit()
    if was_default:
        _ensure_one_default_per_channel()
    else:
        # якщо лишились підписи без дефолту
        remaining = get_auto_signatures(channel_id)
        if remaining and not any(r[6] for r in remaining):
            set_default_auto_signature(channel_id, remaining[0][0])
    return True


def get_channel_auto_sig_settings(channel_id: int) -> dict:
    """Прапорці: підпис на ручні пости / пересилання."""
    cursor.execute(
        """
        SELECT manual_posting, forwarding
        FROM channel_auto_sig_settings
        WHERE channel_id = ?
        """,
        (int(channel_id),),
    )
    row = cursor.fetchone()
    if not row:
        return {"manual_posting": False, "forwarding": False}
    return {
        "manual_posting": bool(row[0]),
        "forwarding": bool(row[1]),
    }


def set_channel_auto_sig_manual_posting(channel_id: int, enabled: bool) -> bool:
    cid = int(channel_id)
    cursor.execute(
        """
        INSERT INTO channel_auto_sig_settings (channel_id, manual_posting, forwarding)
        VALUES (?, ?, 0)
        ON CONFLICT(channel_id) DO UPDATE SET manual_posting = excluded.manual_posting
        """,
        (cid, 1 if enabled else 0),
    )
    conn.commit()
    return True


def is_manual_autosign_enabled(channel_id: int) -> bool:
    return bool(get_channel_auto_sig_settings(channel_id).get("manual_posting"))
