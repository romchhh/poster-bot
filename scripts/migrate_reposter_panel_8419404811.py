#!/usr/bin/env python3
"""Перенос усіх папок спільної панелі 8419404811 / 8422571001 у SkyPost."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
OLD_DB = Path(os.getenv("REPOSTER_DB", "/root/ReposterBot/data/data.db"))
OLD_WM_DIR = Path(os.getenv("REPOSTER_WM_DIR", "/root/ReposterBot/data/watermarks"))
NEW_DB = Path(os.getenv("SKYPOST_DB", str(ROOT / "database" / "data.db")))
NEW_WM_DIR = Path(os.getenv("SKYPOST_WM_DIR", str(ROOT / "database" / "watermarks")))

CLIENT_ID = 8419404811
LINKED_ID = 8422571001
PANEL_IDS = (CLIENT_ID, LINKED_ID)


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def resolve_wm(path: str) -> Path | None:
    raw = (path or "").strip()
    if not raw:
        return None
    candidates = [
        Path(raw),
        OLD_WM_DIR / Path(raw).name,
        Path("/root/ReposterBot") / raw,
        NEW_WM_DIR / Path(raw).name,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def ensure_folder(cur: sqlite3.Cursor, name: str) -> int:
    row = cur.execute(
        "SELECT id FROM folders WHERE user_id=? AND folder_name=? ORDER BY id DESC LIMIT 1",
        (CLIENT_ID, name),
    ).fetchone()
    if row:
        cur.execute("UPDATE folders SET is_active=1 WHERE id=?", (int(row[0]),))
        return int(row[0])
    cur.execute(
        """
        INSERT INTO folders (folder_name, user_id, created_date, is_active, channels_count)
        VALUES (?, ?, ?, 1, 0)
        """,
        (name, CLIENT_ID, now()),
    )
    return int(cur.lastrowid)


def upsert_destination(cur: sqlite3.Cursor, scope_id: int, chat_id: int, title: str) -> None:
    cur.execute(
        """
        INSERT INTO copy_mirror_destinations
            (user_id, scope_type, scope_id, destination_group_id, destination_title, updated_at)
        VALUES (?, 'folder', ?, ?, ?, ?)
        ON CONFLICT(user_id, scope_type, scope_id) DO UPDATE SET
            destination_group_id=excluded.destination_group_id,
            destination_title=excluded.destination_title,
            updated_at=excluded.updated_at
        """,
        (CLIENT_ID, scope_id, chat_id, title, now()),
    )


def upsert_donor(cur: sqlite3.Cursor, scope_id: int, donor_id: int, title: str) -> None:
    cur.execute(
        """
        INSERT INTO copy_mirror_donors
            (user_id, scope_type, scope_id, donor_channel_id, donor_title, added_at, is_active, status)
        VALUES (?, 'folder', ?, ?, ?, ?, 1, 'active')
        ON CONFLICT(user_id, scope_type, scope_id, donor_channel_id) DO UPDATE SET
            donor_title=excluded.donor_title,
            is_active=1,
            status='active'
        """,
        (CLIENT_ID, scope_id, donor_id, title, now()),
    )


def upsert_scope(cur: sqlite3.Cursor, scope_id: int, *, bell: int, ai: int) -> None:
    cur.execute(
        """
        INSERT INTO copy_scope_settings (scope_type, scope_id, paused, bell, ai_rewrite, updated_at)
        VALUES ('folder', ?, 0, ?, ?, ?)
        ON CONFLICT(scope_type, scope_id) DO UPDATE SET
            paused=0, bell=excluded.bell, ai_rewrite=excluded.ai_rewrite, updated_at=excluded.updated_at
        """,
        (str(scope_id), int(bell), int(ai), now()),
    )


def parse_emoji_ids(raw) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return [text]
        if isinstance(data, list):
            return [str(item) for item in data if str(item).strip()]
    return [text]


def main() -> None:
    if not OLD_DB.is_file():
        raise SystemExit(f"Немає старої БД: {OLD_DB}")
    if not NEW_DB.is_file():
        raise SystemExit(f"Немає БД SkyPost: {NEW_DB}")

    backup = NEW_DB.with_suffix(".db.bak-panel-migrate")
    shutil.copy2(NEW_DB, backup)

    old = sqlite3.connect(f"file:{OLD_DB}?mode=ro", uri=True)
    old.row_factory = sqlite3.Row
    new = sqlite3.connect(NEW_DB)
    new.row_factory = sqlite3.Row
    cur = new.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS folder_channels (
            folder_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            PRIMARY KEY (folder_id, channel_id)
        );
        CREATE TABLE IF NOT EXISTS copy_donor_blacklist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            donor_id TEXT NOT NULL,
            word TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (user_id, scope_type, scope_id, donor_id, word)
        );
        """
    )
    cur.execute(
        """
        INSERT OR IGNORE INTO folder_channels (folder_id, channel_id)
        SELECT folder_id, channel_id FROM channels WHERE folder_id IS NOT NULL
        """
    )

    folders = list(
        old.execute(
            f"SELECT * FROM clone_folders WHERE user_id IN ({','.join('?' * len(PANEL_IDS))}) AND status='active' ORDER BY id",
            PANEL_IDS,
        )
    )
    folder_map: dict[int, int] = {}
    for folder in folders:
        new_id = ensure_folder(cur, folder["folder_name"])
        folder_map[int(folder["id"])] = new_id
        upsert_destination(
            cur,
            new_id,
            int(folder["chat_id"]),
            f"Апрув {folder['folder_name']}",
        )

    posts = list(
        old.execute(
            f"SELECT * FROM clone_posts WHERE user_id IN ({','.join('?' * len(PANEL_IDS))})",
            PANEL_IDS,
        )
    )

    channels_meta: dict[int, sqlite3.Row] = {}
    folder_channels: dict[int, set[int]] = {fid: set() for fid in folder_map}
    folder_donors: dict[int, dict[int, str]] = {fid: {} for fid in folder_map}
    folder_ai: dict[int, int] = {fid: 0 for fid in folder_map}
    folder_bell: dict[int, int] = {fid: 0 for fid in folder_map}

    for post in posts:
        old_folder = int(post["folder_id"])
        if old_folder not in folder_map:
            continue
        donor_id = int(post["donor_id"])
        folder_donors[old_folder][donor_id] = post["donor_title"] or str(donor_id)
        folder_bell[old_folder] = max(folder_bell[old_folder], int(post["bell"] or 0))
        channel_raw = str(post["channel_id"] or "").strip()
        if not channel_raw:
            continue
        channel_id = int(channel_raw)
        folder_channels[old_folder].add(channel_id)
        folder_ai[old_folder] = max(folder_ai[old_folder], int(post["ai_rewrite"] or 0))
        channels_meta[channel_id] = post

    NEW_WM_DIR.mkdir(parents=True, exist_ok=True)
    wm_count = 0
    bl_count = 0
    sig_count = 0
    emoji_count = 0

    for channel_id, meta in channels_meta.items():
        title = meta["channel_title"] or str(channel_id)
        link = meta["channel_link"] or ""
        existing = cur.execute(
            "SELECT channel_id, folder_id FROM channels WHERE channel_id=?",
            (channel_id,),
        ).fetchone()
        if existing:
            cur.execute(
                """
                UPDATE channels
                SET channel_title=?, channel_link=CASE WHEN ?!='' THEN ? ELSE channel_link END,
                    is_active=1
                WHERE channel_id=?
                """,
                (title, link, link, channel_id),
            )
        else:
            cur.execute(
                """
                INSERT INTO channels
                    (channel_id, channel_title, channel_username, channel_link, channel_type,
                     added_by_user_id, added_date, is_active, folder_id)
                VALUES (?, ?, '', ?, 'channel', ?, ?, 1, NULL)
                """,
                (channel_id, title, link, CLIENT_ID, now()),
            )
        cur.execute(
            """
            INSERT OR IGNORE INTO channel_memberships (channel_id, user_id, role, joined_date)
            VALUES (?, ?, 'owner', ?)
            """,
            (channel_id, CLIENT_ID, now()),
        )
        cur.execute(
            """
            INSERT OR IGNORE INTO channel_memberships (channel_id, user_id, role, joined_date)
            VALUES (?, ?, 'admin', ?)
            """,
            (channel_id, LINKED_ID, now()),
        )

    for old_folder, new_folder in folder_map.items():
        for donor_id, title in folder_donors[old_folder].items():
            upsert_donor(cur, new_folder, donor_id, title)
        upsert_scope(
            cur,
            new_folder,
            bell=1 if folder_bell[old_folder] else 1,
            ai=folder_ai[old_folder],
        )
        for channel_id in folder_channels[old_folder]:
            cur.execute(
                "INSERT OR IGNORE INTO folder_channels (folder_id, channel_id) VALUES (?, ?)",
                (new_folder, channel_id),
            )
            cur.execute(
                "UPDATE channels SET folder_id=COALESCE(folder_id, ?) WHERE channel_id=?",
                (new_folder, channel_id),
            )

        words = old.execute(
            f"""
            SELECT DISTINCT word FROM blacklist_words
            WHERE user_id IN ({",".join("?" * len(PANEL_IDS))})
              AND donor_id IN ({",".join("?" * len(folder_donors[old_folder])) or "NULL"})
              AND (
                channel_id='' OR channel_id IS NULL
                OR channel_id IN ({",".join("?" * len(folder_channels[old_folder])) or "NULL"})
              )
            """,
            (
                *PANEL_IDS,
                *[str(d) for d in folder_donors[old_folder]],
                *[str(c) for c in folder_channels[old_folder]],
            ),
        ).fetchall() if folder_donors[old_folder] else []
        for donor_id in folder_donors[old_folder]:
            donor_words = old.execute(
                f"""
                SELECT DISTINCT word FROM blacklist_words
                WHERE user_id IN ({",".join("?" * len(PANEL_IDS))})
                  AND donor_id=?
                  AND (
                    channel_id='' OR channel_id IS NULL
                    OR channel_id IN ({",".join("?" * max(len(folder_channels[old_folder]), 1))})
                  )
                """,
                (
                    *PANEL_IDS,
                    str(donor_id),
                    *([str(c) for c in folder_channels[old_folder]] or [""]),
                ),
            ).fetchall()
            for row in donor_words:
                word = str(row["word"] or "").strip()
                if not word:
                    continue
                cur.execute(
                    """
                    INSERT OR IGNORE INTO copy_donor_blacklist
                        (user_id, scope_type, scope_id, donor_id, word, created_at)
                    VALUES (?, 'folder', ?, ?, ?, ?)
                    """,
                    (CLIENT_ID, str(new_folder), str(donor_id), word, now()),
                )
                bl_count += 1
        del words

        for editor in old.execute(
            "SELECT user_id FROM folder_editors WHERE folder_id=? AND user_id!=?",
            (old_folder, CLIENT_ID),
        ):
            cur.execute(
                """
                INSERT OR IGNORE INTO folder_editors (folder_id, editor_user_id, added_at)
                VALUES (?, ?, ?)
                """,
                (new_folder, int(editor["user_id"]), now()),
            )
        if int(old.execute("SELECT user_id FROM clone_folders WHERE id=?", (old_folder,)).fetchone()[0]) != CLIENT_ID:
            cur.execute(
                """
                INSERT OR IGNORE INTO folder_editors (folder_id, editor_user_id, added_at)
                VALUES (?, ?, ?)
                """,
                (new_folder, LINKED_ID, now()),
            )

    for channel_id in channels_meta:
        pair_rows = [
            p for p in posts
            if str(p["channel_id"] or "") == str(channel_id) and (p["auto_sub"] or "").strip()
        ]
        signatures = []
        seen_sig = set()
        for row in pair_rows:
            from utils.premium_emoji_html import premium_emoji_canonical_to_html

            sig = premium_emoji_canonical_to_html((row["auto_sub"] or "").strip())
            if sig and sig not in seen_sig:
                seen_sig.add(sig)
                signatures.append(sig)
        if signatures:
            counts = Counter((p["auto_sub"] or "").strip() for p in pair_rows)
            default_sig = counts.most_common(1)[0][0]
            cur.execute("UPDATE auto_signatures SET is_default=0 WHERE channel_id=?", (channel_id,))
            for sig in signatures:
                existing = cur.execute(
                    "SELECT id FROM auto_signatures WHERE channel_id=? AND signature_text=?",
                    (channel_id, sig),
                ).fetchone()
                is_default = 1 if sig == default_sig else 0
                if existing:
                    cur.execute(
                        "UPDATE auto_signatures SET is_enabled=1, is_default=? WHERE id=?",
                        (is_default, int(existing["id"])),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO auto_signatures
                            (channel_id, signature_name, signature_text, is_enabled, is_default, created_date)
                        VALUES (?, ?, ?, 1, ?, ?)
                        """,
                        (channel_id, "Підпис каналу", sig, is_default, now()),
                    )
                sig_count += 1

        emoji_rows = old.execute(
            "SELECT emoji_id, emoji_text FROM start_emoji_pool WHERE channel_id=? ORDER BY id",
            (str(channel_id),),
        ).fetchall()
        seen_emoji: set[str] = set()
        for er in emoji_rows:
            for eid in parse_emoji_ids(er["emoji_id"]):
                if eid in seen_emoji:
                    continue
                seen_emoji.add(eid)
                cur.execute(
                    """
                    INSERT OR IGNORE INTO channel_start_emoji_pool (channel_id, emoji_id, emoji_text)
                    VALUES (?, ?, ?)
                    """,
                    (channel_id, eid, er["emoji_text"] or ""),
                )
                emoji_count += 1
        if not seen_emoji:
            for post in posts:
                if str(post["channel_id"] or "") != str(channel_id):
                    continue
                for eid in parse_emoji_ids(post["emoji_id"]):
                    if eid in seen_emoji:
                        continue
                    seen_emoji.add(eid)
                    cur.execute(
                        """
                        INSERT OR IGNORE INTO channel_start_emoji_pool (channel_id, emoji_id, emoji_text)
                        VALUES (?, ?, ?)
                        """,
                        (channel_id, eid, ""),
                    )
                    emoji_count += 1
        if seen_emoji:
            first = next(iter(seen_emoji))
            first_txt = ""
            for er in emoji_rows:
                if first in parse_emoji_ids(er["emoji_id"]):
                    first_txt = er["emoji_text"] or ""
                    break
            cur.execute(
                """
                INSERT INTO channel_start_emoji (channel_id, emoji_id, emoji_text)
                VALUES (?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET emoji_id=excluded.emoji_id, emoji_text=excluded.emoji_text
                """,
                (channel_id, first, first_txt),
            )

        current_donors = {
            str(p["donor_id"])
            for p in posts
            if str(p["channel_id"] or "") == str(channel_id)
        }
        wm_rows = old.execute(
            f"""
            SELECT * FROM watermarks
            WHERE channel_id=? AND user_id IN ({",".join("?" * len(PANEL_IDS))})
            """,
            (str(channel_id), *PANEL_IDS),
        ).fetchall()
        manual_src = None
        manual_meta = None
        for wm in wm_rows:
            donor_id = str(wm["donor_id"])
            if donor_id not in current_donors:
                continue
            src = resolve_wm(wm["watermark_file_path"])
            if not src:
                print("WM missing", channel_id, donor_id, wm["watermark_file_path"])
                continue
            dest_name = f"watermark_{CLIENT_ID}_{channel_id}_{donor_id}.png"
            dest = NEW_WM_DIR / dest_name
            shutil.copy2(src, dest)
            cur.execute(
                """
                INSERT INTO watermarks
                    (user_id, channel_id, donor_id, watermark_file_path, position,
                     size_percent, opacity, indent, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, channel_id, donor_id) DO UPDATE SET
                    watermark_file_path=excluded.watermark_file_path,
                    position=excluded.position,
                    size_percent=excluded.size_percent,
                    opacity=excluded.opacity,
                    indent=excluded.indent,
                    updated_at=excluded.updated_at
                """,
                (
                    CLIENT_ID,
                    str(channel_id),
                    donor_id,
                    f"database/watermarks/{dest_name}",
                    wm["position"] or "bottom-right",
                    int(wm["size_percent"] or 50),
                    int(wm["opacity"] or 100),
                    int(wm["indent"] or 0),
                    now(),
                    now(),
                ),
            )
            wm_count += 1
            if manual_src is None:
                manual_src = dest
                manual_meta = wm
        if manual_src and manual_meta:
            manual_name = f"watermark_{CLIENT_ID}_{channel_id}_manual.png"
            shutil.copy2(manual_src, NEW_WM_DIR / manual_name)
            cur.execute(
                """
                INSERT INTO watermarks
                    (user_id, channel_id, donor_id, watermark_file_path, position,
                     size_percent, opacity, indent, created_at, updated_at)
                VALUES (?, ?, 'manual', ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, channel_id, donor_id) DO UPDATE SET
                    watermark_file_path=excluded.watermark_file_path,
                    position=excluded.position,
                    size_percent=excluded.size_percent,
                    opacity=excluded.opacity,
                    indent=excluded.indent,
                    updated_at=excluded.updated_at
                """,
                (
                    CLIENT_ID,
                    str(channel_id),
                    f"database/watermarks/{manual_name}",
                    manual_meta["position"] or "bottom-right",
                    int(manual_meta["size_percent"] or 50),
                    int(manual_meta["opacity"] or 100),
                    int(manual_meta["indent"] or 0),
                    now(),
                    now(),
                ),
            )

    news_rows = old.execute(
        f"SELECT * FROM folder_news_api WHERE user_id IN ({','.join('?' * len(PANEL_IDS))})",
        PANEL_IDS,
    ).fetchall()
    folder_chat = {int(f["id"]): int(f["chat_id"]) for f in folders}
    for news in news_rows:
        old_folder = int(news["folder_id"])
        if old_folder not in folder_map:
            continue
        chat_raw = news["news_api_chat_id"] or folder_chat.get(old_folder)
        if not chat_raw:
            continue
        chat_id = int(chat_raw)
        title = "БАЗА NEWS" if chat_id == -5537025511 else str(chat_id)
        cur.execute(
            """
            INSERT INTO copy_mirror_news_api
                (user_id, scope_type, scope_id, selected_geos, news_chat_id, news_chat_title,
                 last_checked_at, status, created_at, updated_at)
            VALUES (?, 'folder', ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, scope_type, scope_id) DO UPDATE SET
                selected_geos=excluded.selected_geos,
                news_chat_id=excluded.news_chat_id,
                news_chat_title=excluded.news_chat_title,
                last_checked_at=excluded.last_checked_at,
                status=excluded.status,
                updated_at=excluded.updated_at
            """,
            (
                CLIENT_ID,
                folder_map[old_folder],
                news["selected_geos"],
                chat_id,
                title,
                news["last_checked_at"] or now(),
                "active" if news["status"] == "active" else "inactive",
                now(),
                now(),
            ),
        )

    for new_folder in folder_map.values():
        cur.execute(
            """
            UPDATE folders SET channels_count=(
                SELECT COUNT(*) FROM channels
                WHERE is_active=1 AND (
                    folder_id=folders.id
                    OR channel_id IN (SELECT channel_id FROM folder_channels WHERE folder_id=folders.id)
                )
            )
            WHERE id=?
            """,
            (new_folder,),
        )

    new.commit()
    print("backup", backup)
    print("folders", sorted(folder_map.items()))
    print("channels", len(channels_meta))
    print("watermarks", wm_count)
    print("blacklist inserts", bl_count)
    print("signatures", sig_count)
    print("emojis", emoji_count)
    old.close()
    new.close()


if __name__ == "__main__":
    main()
