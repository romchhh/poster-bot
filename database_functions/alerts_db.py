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
        "ALTER TABLE channel_alerts ADD COLUMN yellow_alert_text TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN yellow_alert_entities TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN red_alert_text TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN red_alert_entities TEXT",
        # Media templates (photo / video / animation) per alert kind
        "ALTER TABLE channel_alerts ADD COLUMN start_photo_file_id TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN start_media_type TEXT DEFAULT 'photo'",
        "ALTER TABLE channel_alerts ADD COLUMN end_photo_file_id TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN end_media_type TEXT DEFAULT 'photo'",
        "ALTER TABLE channel_alerts ADD COLUMN yellow_photo_file_id TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN yellow_media_type TEXT DEFAULT 'photo'",
        "ALTER TABLE channel_alerts ADD COLUMN red_photo_file_id TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN red_media_type TEXT DEFAULT 'photo'",
        "ALTER TABLE channel_alerts ADD COLUMN direction_photo_file_id TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN direction_media_type TEXT DEFAULT 'photo'",
        "ALTER TABLE channel_alerts ADD COLUMN collection_photo_file_id TEXT",
        "ALTER TABLE channel_alerts ADD COLUMN collection_media_type TEXT DEFAULT 'photo'",
        "ALTER TABLE channel_alerts ADD COLUMN direction_copy INTEGER DEFAULT 0",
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

    # Глобальний знімок активних регіонів Ukraine Alarm (для карти / статусу без GET)
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ukraine_alarm_regions (
            region_id TEXT PRIMARY KEY,
            region_type TEXT,
            region_name TEXT,
            region_eng_name TEXT,
            oblast_key TEXT,
            last_update TEXT,
            active_alerts_json TEXT NOT NULL DEFAULT '[]',
            updated_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ukraine_alarm_meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS ukraine_alarm_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_type TEXT NOT NULL,
            region_id TEXT NOT NULL,
            region_name TEXT,
            region_type TEXT,
            danger_level TEXT,
            prev_danger TEXT,
            alert_types_json TEXT,
            source TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.commit()

    for idx in (
        "CREATE INDEX IF NOT EXISTS idx_channel_alerts_user ON channel_alerts(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_channel_alerts_channel ON channel_alerts(channel_id)",
        "CREATE INDEX IF NOT EXISTS idx_channel_alerts_status ON channel_alerts(status)",
        "CREATE INDEX IF NOT EXISTS idx_active_alerts_channel ON active_alerts(channel_id)",
        "CREATE INDEX IF NOT EXISTS idx_ua_alarm_oblast ON ukraine_alarm_regions(oblast_key)",
        "CREATE INDEX IF NOT EXISTS idx_ua_alarm_events_created ON ukraine_alarm_events(created_at DESC)",
    ):
        try:
            cursor.execute(idx)
            conn.commit()
        except Exception:
            pass


_ALERT_MEDIA_KINDS = ("start", "end", "yellow", "red", "direction", "collection")


def _media_columns(kind: str) -> tuple[str, str] | None:
    if kind not in _ALERT_MEDIA_KINDS:
        return None
    return f"{kind}_photo_file_id", f"{kind}_media_type"


_SETTINGS_SELECT = """
    id, channel_title, channel_link, regions,
    start_alert_text, start_alert_entities,
    end_alert_text, end_alert_entities,
    direction_alert_text, direction_alert_entities,
    collection_text, collection_entities,
    status, parse_all, last_collection_at, created_at, updated_at,
    yellow_alert_text, yellow_alert_entities,
    red_alert_text, red_alert_entities,
    start_photo_file_id, start_media_type,
    end_photo_file_id, end_media_type,
    yellow_photo_file_id, yellow_media_type,
    red_photo_file_id, red_media_type,
    direction_photo_file_id, direction_media_type,
    collection_photo_file_id, collection_media_type,
    direction_copy
"""


def _row_to_settings(row: tuple) -> dict:
    # SELECT: 17 базових + yellow/red text (4) + media (12) = 33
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
        *extra,
    ) = row
    yellow_text = yellow_ent = red_text = red_ent = None
    media: dict[str, str | None] = {}
    if len(extra) >= 4:
        yellow_text, yellow_ent, red_text, red_ent = extra[:4]
    # media order matches _SETTINGS_SELECT after yellow/red text
    media_keys = (
        "start_photo_file_id",
        "start_media_type",
        "end_photo_file_id",
        "end_media_type",
        "yellow_photo_file_id",
        "yellow_media_type",
        "red_photo_file_id",
        "red_media_type",
        "direction_photo_file_id",
        "direction_media_type",
        "collection_photo_file_id",
        "collection_media_type",
    )
    media_vals = extra[4 : 4 + len(media_keys)] if len(extra) > 4 else ()
    for i, key in enumerate(media_keys):
        val = media_vals[i] if i < len(media_vals) else None
        if key.endswith("_media_type"):
            media[key] = val or "photo"
        else:
            media[key] = val
    direction_copy = 0
    if len(extra) > 4 + len(media_keys):
        direction_copy = extra[4 + len(media_keys)] or 0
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
        "yellow_alert_text": yellow_text,
        "yellow_alert_entities": yellow_ent,
        "red_alert_text": red_text,
        "red_alert_entities": red_ent,
        "status": status,
        "parse_all": bool(parse_all),
        "last_collection_at": last_collection_at,
        "created_at": created_at,
        "updated_at": updated_at,
        "direction_copy": bool(direction_copy),
        **media,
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
            f"""
            SELECT {_SETTINGS_SELECT}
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
        "yellow": ("yellow_alert_text", "yellow_alert_entities"),
        "red": ("red_alert_text", "red_alert_entities"),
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


def update_channel_alerts_photo(
    user_id: int,
    channel_id: str | int,
    photo_type: str,
    file_id: str | None,
    media_type: str = "photo",
) -> bool:
    """Зберігає шаблон медіа (photo/video/animation). file_id=None — прибрати медіа."""
    cols = _media_columns(photo_type)
    if not cols:
        return False
    file_col, type_col = cols
    if media_type not in ("photo", "video", "animation"):
        media_type = "photo"
    try:
        cursor.execute(
            f"""
            UPDATE channel_alerts
            SET {file_col} = ?, {type_col} = ?, updated_at = ?
            WHERE user_id = ? AND channel_id = ?
            """,
            (file_id, media_type if file_id else "photo", _now(), user_id, str(channel_id)),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"update_channel_alerts_photo: {e}")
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


def pause_channel_alerts_by_chat_id(chat_id: int | str, *, reason: str = "") -> list[dict]:
    """Вимкнути всі активні підписки alerts для цього chat_id. Повертає змінені рядки."""
    cid = str(chat_id)
    try:
        cursor.execute(
            """
            SELECT user_id, channel_id, channel_title
            FROM channel_alerts
            WHERE channel_id = ? AND status = 'active'
            """,
            (cid,),
        )
        rows = cursor.fetchall() or []
        if not rows:
            return []
        cursor.execute(
            """
            UPDATE channel_alerts
            SET status = 'inactive', updated_at = ?
            WHERE channel_id = ? AND status = 'active'
            """,
            (_now(), cid),
        )
        conn.commit()
        out = []
        for r in rows:
            out.append(
                {
                    "user_id": int(r[0]),
                    "channel_id": str(r[1]),
                    "channel_title": r[2],
                    "reason": reason or "",
                }
            )
        return out
    except Exception as e:
        print(f"pause_channel_alerts_by_chat_id: {e}")
        return []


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


def update_channel_alerts_direction_copy(
    user_id: int, channel_id: str | int, enabled: bool
) -> bool:
    try:
        cursor.execute(
            """
            UPDATE channel_alerts SET direction_copy = ?, updated_at = ?
            WHERE user_id = ? AND channel_id = ?
            """,
            (1 if enabled else 0, _now(), user_id, str(channel_id)),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        print(f"update_channel_alerts_direction_copy: {e}")
        return False


def list_direction_copy_channels() -> list[dict]:
    """Активні канали з увімкненим копіюванням напрямків."""
    try:
        cursor.execute(
            """
            SELECT user_id, channel_id, channel_title, regions, parse_all,
                   direction_alert_text, direction_alert_entities,
                   direction_photo_file_id, direction_media_type
            FROM channel_alerts
            WHERE status = 'active' AND COALESCE(direction_copy, 0) = 1
            """
        )
        out: list[dict] = []
        for row in cursor.fetchall():
            out.append(
                {
                    "user_id": row[0],
                    "channel_id": row[1],
                    "channel_title": row[2],
                    "regions": json.loads(row[3]) if row[3] else [],
                    "parse_all": bool(row[4]),
                    "direction_alert_text": row[5],
                    "direction_alert_entities": row[6],
                    "direction_photo_file_id": row[7],
                    "direction_media_type": (row[8] or "photo"),
                    "direction_copy": True,
                    "status": "active",
                }
            )
        return out
    except Exception as e:
        print(f"list_direction_copy_channels: {e}")
        return []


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
            f"""
            SELECT user_id, channel_id, channel_title, regions,
                   start_alert_text, start_alert_entities,
                   end_alert_text, end_alert_entities,
                   direction_alert_text, direction_alert_entities,
                   collection_text, collection_entities,
                   parse_all,
                   yellow_alert_text, yellow_alert_entities,
                   red_alert_text, red_alert_entities,
                   start_photo_file_id, start_media_type,
                   end_photo_file_id, end_media_type,
                   yellow_photo_file_id, yellow_media_type,
                   red_photo_file_id, red_media_type,
                   direction_photo_file_id, direction_media_type,
                   collection_photo_file_id, collection_media_type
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
                    "yellow_alert_text": row[13] if len(row) > 13 else None,
                    "yellow_alert_entities": row[14] if len(row) > 14 else None,
                    "red_alert_text": row[15] if len(row) > 15 else None,
                    "red_alert_entities": row[16] if len(row) > 16 else None,
                    "start_photo_file_id": row[17] if len(row) > 17 else None,
                    "start_media_type": (row[18] if len(row) > 18 else None) or "photo",
                    "end_photo_file_id": row[19] if len(row) > 19 else None,
                    "end_media_type": (row[20] if len(row) > 20 else None) or "photo",
                    "yellow_photo_file_id": row[21] if len(row) > 21 else None,
                    "yellow_media_type": (row[22] if len(row) > 22 else None) or "photo",
                    "red_photo_file_id": row[23] if len(row) > 23 else None,
                    "red_media_type": (row[24] if len(row) > 24 else None) or "photo",
                    "direction_photo_file_id": row[25] if len(row) > 25 else None,
                    "direction_media_type": (row[26] if len(row) > 26 else None) or "photo",
                    "collection_photo_file_id": row[27] if len(row) > 27 else None,
                    "collection_media_type": (row[28] if len(row) > 28 else None) or "photo",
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
                   ca.collection_entities, ca.last_collection_at,
                   ca.collection_photo_file_id, ca.collection_media_type
            FROM channel_alerts ca
            INNER JOIN active_alerts aa
              ON aa.user_id = ca.user_id AND aa.channel_id = ca.channel_id
            WHERE ca.status = 'active'
              AND (
                (ca.collection_text IS NOT NULL AND TRIM(ca.collection_text) != '')
                OR (ca.collection_photo_file_id IS NOT NULL AND TRIM(ca.collection_photo_file_id) != '')
              )
            """
        )
        return [
            {
                "user_id": r[0],
                "channel_id": r[1],
                "collection_text": r[2],
                "collection_entities": r[3],
                "last_collection_at": r[4],
                "collection_photo_file_id": r[5] if len(r) > 5 else None,
                "collection_media_type": (r[6] if len(r) > 6 else None) or "photo",
            }
            for r in cursor.fetchall()
        ]
    except Exception as e:
        print(f"channels_with_any_active_alerts: {e}")
        return []


def set_ukraine_alarm_meta(key: str, value: str) -> None:
    cursor.execute(
        """
        INSERT INTO ukraine_alarm_meta (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )
    conn.commit()


def get_ukraine_alarm_meta(key: str) -> str | None:
    cursor.execute("SELECT value FROM ukraine_alarm_meta WHERE key = ?", (key,))
    row = cursor.fetchone()
    return row[0] if row else None


def upsert_ukraine_alarm_region(region: dict) -> None:
    """Зберігає / оновлює один активний AlertRegionModel."""
    rid = str(region.get("regionId") or "")
    if not rid:
        return
    active = region.get("activeAlerts") or []
    if not active:
        delete_ukraine_alarm_region(rid)
        return
    from content.alert_regions import OBLAST_ID_TO_KEY, REGION_ID_TO_OBLAST

    oblast_key = REGION_ID_TO_OBLAST.get(rid) or OBLAST_ID_TO_KEY.get(rid)
    cursor.execute(
        """
        INSERT INTO ukraine_alarm_regions (
            region_id, region_type, region_name, region_eng_name,
            oblast_key, last_update, active_alerts_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(region_id) DO UPDATE SET
            region_type = excluded.region_type,
            region_name = excluded.region_name,
            region_eng_name = excluded.region_eng_name,
            oblast_key = excluded.oblast_key,
            last_update = excluded.last_update,
            active_alerts_json = excluded.active_alerts_json,
            updated_at = excluded.updated_at
        """,
        (
            rid,
            region.get("regionType") or "Null",
            region.get("regionName") or rid,
            region.get("regionEngName") or "",
            oblast_key,
            region.get("lastUpdate"),
            json.dumps(active, ensure_ascii=False),
            _now(),
        ),
    )
    conn.commit()
    set_ukraine_alarm_meta("updated_at", _now())
    set_ukraine_alarm_meta("source", "webhook")


def delete_ukraine_alarm_region(region_id: str) -> None:
    cursor.execute(
        "DELETE FROM ukraine_alarm_regions WHERE region_id = ?",
        (str(region_id),),
    )
    conn.commit()
    set_ukraine_alarm_meta("updated_at", _now())
    set_ukraine_alarm_meta("source", "webhook")


def replace_ukraine_alarm_snapshot(alerts: list, *, source: str = "api") -> None:
    """Повна заміна знімка (після успішного GET /alerts)."""
    cursor.execute("DELETE FROM ukraine_alarm_regions")
    ts = _now()
    rows = []
    from content.alert_regions import OBLAST_ID_TO_KEY, REGION_ID_TO_OBLAST

    for region in alerts or []:
        if not isinstance(region, dict):
            continue
        rid = str(region.get("regionId") or "")
        active = region.get("activeAlerts") or []
        if not rid or not active:
            continue
        oblast_key = REGION_ID_TO_OBLAST.get(rid) or OBLAST_ID_TO_KEY.get(rid)
        rows.append(
            (
                rid,
                region.get("regionType") or "Null",
                region.get("regionName") or rid,
                region.get("regionEngName") or "",
                oblast_key,
                region.get("lastUpdate"),
                json.dumps(active, ensure_ascii=False),
                ts,
            )
        )
    if rows:
        cursor.executemany(
            """
            INSERT INTO ukraine_alarm_regions (
                region_id, region_type, region_name, region_eng_name,
                oblast_key, last_update, active_alerts_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    conn.commit()
    set_ukraine_alarm_meta("updated_at", ts)
    set_ukraine_alarm_meta("source", source)


def list_ukraine_alarm_regions() -> list[dict]:
    """Активні регіони для карти/статусу (формат як AlertRegionModel)."""
    cursor.execute(
        """
        SELECT region_id, region_type, region_name, region_eng_name,
               last_update, active_alerts_json
        FROM ukraine_alarm_regions
        ORDER BY region_name COLLATE NOCASE
        """
    )
    out: list[dict] = []
    for row in cursor.fetchall():
        try:
            active = json.loads(row[5] or "[]")
        except Exception:
            active = []
        if not isinstance(active, list):
            active = []
        out.append(
            {
                "regionId": row[0],
                "regionType": row[1],
                "regionName": row[2],
                "regionEngName": row[3] or "",
                "lastUpdate": row[4],
                "activeAlerts": active,
            }
        )
    return out


def append_ukraine_alarm_event(
    *,
    event_type: str,
    region_id: str,
    region_name: str | None = None,
    region_type: str | None = None,
    danger_level: str | None = None,
    prev_danger: str | None = None,
    alert_types: list | None = None,
    source: str = "webhook",
) -> None:
    cursor.execute(
        """
        INSERT INTO ukraine_alarm_events (
            event_type, region_id, region_name, region_type,
            danger_level, prev_danger, alert_types_json, source, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_type,
            str(region_id),
            region_name or str(region_id),
            region_type or "",
            danger_level,
            prev_danger,
            json.dumps(alert_types or [], ensure_ascii=False),
            source,
            _now(),
        ),
    )
    conn.commit()
    # тримаємо стрічку компактною
    cursor.execute(
        """
        DELETE FROM ukraine_alarm_events
        WHERE id NOT IN (
            SELECT id FROM ukraine_alarm_events
            ORDER BY id DESC LIMIT 500
        )
        """
    )
    conn.commit()


def list_ukraine_alarm_events(limit: int = 40) -> list[dict]:
    lim = max(1, min(int(limit), 200))
    cursor.execute(
        """
        SELECT id, event_type, region_id, region_name, region_type,
               danger_level, prev_danger, alert_types_json, source, created_at
        FROM ukraine_alarm_events
        ORDER BY id DESC
        LIMIT ?
        """,
        (lim,),
    )
    out: list[dict] = []
    for row in cursor.fetchall():
        try:
            types = json.loads(row[7] or "[]")
        except Exception:
            types = []
        out.append(
            {
                "id": row[0],
                "event_type": row[1],
                "region_id": row[2],
                "region_name": row[3],
                "region_type": row[4],
                "danger_level": row[5],
                "prev_danger": row[6],
                "alert_types": types if isinstance(types, list) else [],
                "source": row[8],
                "created_at": row[9],
            }
        )
    return out