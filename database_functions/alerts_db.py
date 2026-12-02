"""Channel alert settings and per-region active state."""

from __future__ import annotations

import json
from datetime import datetime

from database_functions.connection import conn, cursor


def _now() -> str:
    return datetime.now().strftime("%d.%m.%Y %H:%M:%S")


def create_alerts_tables() -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            channel_id TEXT NOT NULL,
            channel_title TEXT NOT NULL,
            channel_link TEXT NOT NULL,
            regions TEXT DEFAULT '[]',
            start_alert_text TEXT,
            start_alert_entities TEXT,
            end_alert_text TEXT,
            end_alert_entities TEXT,
            direction_alert_text TEXT,
            direction_alert_entities TEXT,
            collection_text TEXT,
            collection_entities TEXT,
            status TEXT DEFAULT 'active',
            parse_all INTEGER DEFAULT 0,
            last_collection_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT,
            UNIQUE(user_id, channel_id)
        )
        """
    )
    conn.commit()

    for col_sql in (
        "ALTER TABLE channel_alerts ADD COLUMN direction_alert_text TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN direction_alert_entities TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN collection_text TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN collection_entities TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN parse_all INTEGER DEFAULT 0",
        "ALTER TABLE channel_alerts ADD COLUMN last_collection_at TEXT",
    ):
        try:
            cursor.execute(col_sql)
            conn.commit()
        except Exception:
            pass

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS active_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            channel_id TEXT NOT NULL,
            region_id TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            started_at TEXT NOT NULL,
            last_update TEXT NOT NULL,
            UNIQUE(user_id, channel_id, region_id)
        )
        """
    )
    conn.commit()

    for idx in (
        "CREATE INDEX IF NOT EXISTS idx_channel_alerts_user ON channel_alerts(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_channel_alerts_channel ON channel_alerts(channel_id)",
        "CREATE INDEX IF NOT EXISTS idx_channel_alerts_status ON channel_alerts(status)",
        "CREATE INDEX IF NOT EXISTS idx_active_alerts_channel ON active_alerts(channel_id)",
    ):
        try:
            cursor.execute(idx)
            conn.commit()
        except Exception:
            pass


def _row_to_settings(row: tuple) -> dict:
    (
        _id,
        channel_title,
        channel_link,
        regions_json,
        start_text,
        start_entities,
        end_text,
        end_entities,
        direction_text,
        direction_entities,
        collection_text,
        collection_entities,
        status,
        parse_all,
        last_collection_at,
        created_at,
        updated_at,
    ) = row
    return {
        "id": _id,
        "channel_title": channel_title,
        "channel_link": channel_link,
        "regions": json.loads(regions_json) if regions_json else [],
        "start_alert_text": start_text,
        "start_alert_entities": start_entities,
        "end_alert_text": end_text,
        "end_alert_entities": end_entities,
        "direction_alert_text": direction_text,
        "direction_alert_entities": direction_entities,
        "collection_text": collection_text,
        "collection_entities": collection_entities,
        "status": status,
        "parse_all": bool(parse_all),
        "last_collection_at": last_collection_at,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def add_channel_alerts_settings(
    user_id: int,
    channel_id: str,
    channel_title: str,
    channel_link: str,
    *,
    regions: list | None = None,
    status: str = "active",
    parse_all: bool = False,
) -> bool:
    ts = _now()
    try:
        cursor.execute(
            """
            INSERT INTO channel_alerts
            (user_id, channel_id, channel_title, channel_link, regions, status, parse_all,
             created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, channel_id) DO UPDATE SET
                channel_title = excluded.channel_title,
                channel_link = excluded.channel_link,
                updated_at = excluded.updated_at
            """,
            (
                user_id,
                str(channel_id),
                channel_title,
                channel_link,
                json.dumps(regions or []),
                status,
                1 if parse_all else 0,
                ts,
                ts,
            ),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"add_channel_alerts_settings: {e}")
        return False


def get_channel_alerts_settings(user_id: int, channel_id: str | int) -> dict | None:
    try:
        cursor.execute(
            """
            SELECT id, channel_title, channel_link, regions,
                   start_alert_text, start_alert_entities,
                   end_alert_text, end_alert_entities,
                   direction_alert_text, direction_alert_entities,
                   collection_text, collection_entities,
                   status, parse_all, last_collection_at, created_at, updated_at
            FROM channel_alerts
            WHERE user_id = ? AND channel_id = ?
            LIMIT 1
            """,
            (user_id, str(channel_id)),
        )
        row = cursor.fetchone()
        return _row_to_settings(row) if row else None
    except Exception as e:
        print(f"get_channel_alerts_settings: {e}")
        return None


def update_channel_alerts_regions(user_id: int, channel_id: str | int, regions: list) -> bool:
    try:
        cursor.execute(
            """
            UPDATE channel_alerts SET regions = ?, updated_at = ?
            WHERE user_id = ? AND channel_id = ?
            """,
            (json.dumps(regions), _now(), user_id, str(channel_id)),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"update_channel_alerts_regions: {e}")
        return False


def update_channel_alerts_text(
    user_id: int,
    channel_id: str | int,
    text_type: str,
    text: str | None,
    entities: str | None,
) -> bool:
    columns = {
        "start": ("start_alert_text", "start_alert_entities"),
        "end": ("end_alert_text", "end_alert_entities"),
        "direction": ("direction_alert_text", "direction_alert_entities"),
        "collection": ("collection_text", "collection_entities"),
    }
    pair = columns.get(text_type)
    if not pair:
        return False
    col_text, col_entities = pair
    try:
        cursor.execute(
            f"""
            UPDATE channel_alerts
            SET {col_text} = ?, {col_entities} = ?, updated_at = ?
            WHERE user_id = ? AND channel_id = ?
            """,
            (text, entities, _now(), user_id, str(channel_id)),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"update_channel_alerts_text: {e}")
        return False


def update_channel_alerts_status(user_id: int, channel_id: str | int, status: str) -> bool:
    try:
        cursor.execute(
            """
            UPDATE channel_alerts SET status = ?, updated_at = ?
            WHERE user_id = ? AND channel_id = ?
            """,
            (status, _now(), user_id, str(channel_id)),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"update_channel_alerts_status: {e}")
        return False


def update_channel_alerts_parse_all(user_id: int, channel_id: str | int, parse_all: bool) -> bool:
    try:
        cursor.execute(
            """
            UPDATE channel_alerts SET parse_all = ?, updated_at = ?
            WHERE user_id = ? AND channel_id = ?
            """,
            (1 if parse_all else 0, _now(), user_id, str(channel_id)),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"update_channel_alerts_parse_all: {e}")
        return False


def update_last_collection_at(user_id: int, channel_id: str | int) -> bool:
    try:
        cursor.execute(
            """
            UPDATE channel_alerts SET last_collection_at = ?, updated_at = ?
            WHERE user_id = ? AND channel_id = ?
            """,
            (_now(), _now(), user_id, str(channel_id)),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"update_last_collection_at: {e}")
        return False


def delete_channel_alerts_settings(user_id: int, channel_id: str | int) -> bool:
    try:
        cursor.execute(
            "DELETE FROM channel_alerts WHERE user_id = ? AND channel_id = ?",
            (user_id, str(channel_id)),
        )
        cursor.execute(
            "DELETE FROM active_alerts WHERE user_id = ? AND channel_id = ?",
            (user_id, str(channel_id)),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"delete_channel_alerts_settings: {e}")
        return False


def get_active_alerts_channels() -> list[dict]:
    try:
        cursor.execute(
            """
            SELECT user_id, channel_id, channel_title, regions,
                   start_alert_text, start_alert_entities,
                   end_alert_text, end_alert_entities,
                   direction_alert_text, direction_alert_entities,
                   collection_text, collection_entities,
                   parse_all
            FROM channel_alerts
            WHERE status = 'active'
            """
        )
        rows = cursor.fetchall()
        out: list[dict] = []
        for row in rows:
            out.append(
                {
                    "user_id": row[0],
                    "channel_id": row[1],
                    "channel_title": row[2],
                    "regions": json.loads(row[3]) if row[3] else [],
                    "start_alert_text": row[4],
                    "start_alert_entities": row[5],
                    "end_alert_text": row[6],
                    "end_alert_entities": row[7],
                    "direction_alert_text": row[8],
                    "direction_alert_entities": row[9],
                    "collection_text": row[10],
                    "collection_entities": row[11],
                    "parse_all": bool(row[12]),
                }
            )
        return out
    except Exception as e:
        print(f"get_active_alerts_channels: {e}")
        return []


def add_active_alert(user_id: int, channel_id: str, region_id: str, alert_type: str) -> bool:
    ts = _now()
    try:
        cursor.execute(
            """
            INSERT OR REPLACE INTO active_alerts
            (user_id, channel_id, region_id, alert_type, started_at, last_update)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, str(channel_id), region_id, alert_type, ts, ts),
        )
        conn.commit()
        return True
    except Exception as e:
        print(f"add_active_alert: {e}")
        return False


def remove_active_alert(user_id: int, channel_id: str, region_id: str) -> bool:
    try:
        cursor.execute(
            """
            DELETE FROM active_alerts
            WHERE user_id = ? AND channel_id = ? AND region_id = ?
            """,
            (user_id, str(channel_id), region_id),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"remove_active_alert: {e}")
        return False


def is_alert_active(user_id: int, channel_id: str, region_id: str) -> bool:
    try:
        cursor.execute(
            """
            SELECT 1 FROM active_alerts
            WHERE user_id = ? AND channel_id = ? AND region_id = ?
            LIMIT 1
            """,
            (user_id, str(channel_id), region_id),
        )
        return cursor.fetchone() is not None
    except Exception as e:
        print(f"is_alert_active: {e}")
        return False


def get_active_alerts_for_channel(user_id: int, channel_id: str) -> list[dict]:
    try:
        cursor.execute(
            """
            SELECT region_id, alert_type, started_at, last_update
            FROM active_alerts
            WHERE user_id = ? AND channel_id = ?
            """,
            (user_id, str(channel_id)),
        )
        return [
            {
                "region_id": r[0],
                "alert_type": r[1],
                "started_at": r[2],
                "last_update": r[3],
            }
            for r in cursor.fetchall()
        ]
    except Exception as e:
        print(f"get_active_alerts_for_channel: {e}")
        return []


def channels_with_any_active_alerts() -> list[dict]:
    """Distinct channels that currently have at least one stored active alert."""
    try:
        cursor.execute(
            """
            SELECT DISTINCT ca.user_id, ca.channel_id, ca.collection_text,
                   ca.collection_entities, ca.last_collection_at
            FROM channel_alerts ca
            INNER JOIN active_alerts aa
              ON aa.user_id = ca.user_id AND aa.channel_id = ca.channel_id
            WHERE ca.status = 'active'
              AND ca.collection_text IS NOT NULL
              AND TRIM(ca.collection_text) != ''
            """
        )
        return [
            {
                "user_id": r[0],
                "channel_id": r[1],
                "collection_text": r[2],
                "collection_entities": r[3],
                "last_collection_at": r[4],
            }
            for r in cursor.fetchall()
        ]
    except Exception as e:
        print(f"channels_with_any_active_alerts: {e}")
        return []