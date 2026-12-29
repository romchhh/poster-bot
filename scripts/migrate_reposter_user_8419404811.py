#!/usr/bin/env python3
"""Перенос налаштувань Reposter user 8419404811 у локальну БД SkyPost."""

from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
OLD_DB = Path(
    os.getenv(
        "REPOSTER_DB",
        "/Users/nowayrm/Desktop/Projects/TeleBots/Done/ReposterBot/data/data.db",
    )
)
OLD_WM_DIR = Path(
    os.getenv(
        "REPOSTER_WM_DIR",
        "/Users/nowayrm/Desktop/Projects/TeleBots/Done/ReposterBot/data/watermarks",
    )
)
NEW_DB = Path(os.getenv("SKYPOST_DB", str(ROOT / "database" / "data.db")))
NEW_WM_DIR = Path(os.getenv("SKYPOST_WM_DIR", str(ROOT / "database" / "watermarks")))
USER_ID = 8419404811
SHABLYA = -1001438194508

# Донори, які в старому боті реально публікувались у «Шабля».
SHABLYA_DONORS = {
    -1002193553709: "Bankova Mail",
    -1001233777422: "Україна Online: Новини | Політика",
    -1001372862774: "Про Бізнес, стартапи, IT",
}


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def resolve_wm(path: str) -> Path | None:
    raw = (path or "").strip()
    if not raw:
        return None
    candidates = [
        Path(raw),
        OLD_WM_DIR / Path(raw).name,
        NEW_WM_DIR / Path(raw).name,
        ROOT / "database" / "watermarks" / Path(raw).name,
        Path("/Users/nowayrm/Desktop/Projects/TeleBots/Done/ReposterBot") / raw,
        Path("/root/ReposterBot") / raw,
    ]
    for c in candidates:
        if c.is_file():
            return c
    return None


def ensure_folder(cur: sqlite3.Cursor, name: str) -> int:
    row = cur.execute(
        "SELECT id FROM folders WHERE user_id=? AND folder_name=? ORDER BY id DESC LIMIT 1",
        (USER_ID, name),
    ).fetchone()
    if row:
        cur.execute("UPDATE folders SET is_active=1 WHERE id=?", (int(row[0]),))
        return int(row[0])
    cur.execute(
        """
        INSERT INTO folders (folder_name, user_id, created_date, is_active, channels_count)
        VALUES (?, ?, ?, 1, 0)
        """,
        (name, USER_ID, now()),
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
        (USER_ID, scope_id, chat_id, title, now()),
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
        (USER_ID, scope_id, donor_id, title, now()),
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


def main() -> None:
    if not OLD_DB.is_file():
        raise SystemExit(f"Немає старої БД: {OLD_DB}")
    if not NEW_DB.is_file():
        raise SystemExit(f"Немає БД SkyPost: {NEW_DB}")

    backup = NEW_DB.with_suffix(".db.bak-reposter-migrate")
    shutil.copy2(NEW_DB, backup)

    old = sqlite3.connect(f"file:{OLD_DB}?mode=ro", uri=True)
    old.row_factory = sqlite3.Row
    new = sqlite3.connect(NEW_DB)
    new.row_factory = sqlite3.Row
    cur = new.cursor()

    cur.executescript(
        """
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

    folders = {
        int(r["id"]): r
        for r in old.execute(
            "SELECT * FROM clone_folders WHERE user_id=?", (USER_ID,)
        )
    }
    big = folders[60]
    alert = folders[61]
    big_id = ensure_folder(cur, big["folder_name"])
    alert_id = ensure_folder(cur, alert["folder_name"])

    upsert_destination(cur, big_id, int(big["chat_id"]), f"Апрув {big['folder_name']}")
    upsert_destination(cur, alert_id, int(alert["chat_id"]), f"Апрув {alert['folder_name']}")

    pair = old.execute(
        """
        SELECT * FROM clone_posts
        WHERE user_id=? AND folder_id=60 AND channel_id=?
        """,
        (USER_ID, str(SHABLYA)),
    ).fetchone()
    if not pair:
        raise SystemExit("Немає пари Bankova Mail → Шабля")

    cur.execute(
        """
        UPDATE channels
        SET is_active=1, folder_id=?, channel_title=?, channel_link=?
        WHERE channel_id=? AND added_by_user_id=?
        """,
        (
            big_id,
            pair["channel_title"] or "Шабля!",
            pair["channel_link"] or "",
            SHABLYA,
            USER_ID,
        ),
    )
    cur.execute(
        """
        INSERT OR IGNORE INTO channel_memberships (channel_id, user_id, role, joined_date)
        VALUES (?, ?, 'owner', ?)
        """,
        (SHABLYA, USER_ID, now()),
    )

    for donor_id, title in SHABLYA_DONORS.items():
        upsert_donor(cur, big_id, donor_id, title)
    alert_donor = old.execute(
        "SELECT donor_id, donor_title FROM clone_posts WHERE user_id=? AND folder_id=61 LIMIT 1",
        (USER_ID,),
    ).fetchone()
    if alert_donor:
        upsert_donor(
            cur,
            alert_id,
            int(alert_donor["donor_id"]),
            alert_donor["donor_title"] or str(alert_donor["donor_id"]),
        )

    upsert_scope(cur, big_id, bell=int(pair["bell"] or 1), ai=int(pair["ai_rewrite"] or 0))
    upsert_scope(cur, alert_id, bell=1, ai=0)

    # Автопідпис каналу «Шабля»
    from utils.premium_emoji_html import premium_emoji_canonical_to_html

    sig = premium_emoji_canonical_to_html((pair["auto_sub"] or "").strip())
    if sig:
        existing = cur.execute(
            "SELECT id FROM auto_signatures WHERE channel_id=? AND signature_text=?",
            (SHABLYA, sig),
        ).fetchone()
        if not existing:
            cur.execute("UPDATE auto_signatures SET is_default=0 WHERE channel_id=?", (SHABLYA,))
            cur.execute(
                """
                INSERT INTO auto_signatures
                    (channel_id, signature_name, signature_text, is_enabled, is_default, created_date)
                VALUES (?, ?, ?, 1, 1, ?)
                """,
                (SHABLYA, "Підпис Шабля", sig, now()),
            )
        else:
            cur.execute(
                "UPDATE auto_signatures SET is_enabled=1, is_default=1 WHERE id=?",
                (int(existing["id"]),),
            )

    # Стартові емодзі з пулів донорів, які йдуть у «Шабля»
    emoji_rows = old.execute(
        f"""
        SELECT emoji_id, emoji_text FROM start_emoji_pool
        WHERE channel_id=? AND donor_id IN ({",".join("?" * len(SHABLYA_DONORS))})
        ORDER BY id
        """,
        (str(SHABLYA), *[str(d) for d in SHABLYA_DONORS]),
    ).fetchall()
    seen_emoji: set[str] = set()
    for er in emoji_rows:
        eid, etxt = str(er["emoji_id"]), str(er["emoji_text"])
        if eid in seen_emoji:
            continue
        seen_emoji.add(eid)
        cur.execute(
            """
            INSERT OR IGNORE INTO channel_start_emoji_pool (channel_id, emoji_id, emoji_text)
            VALUES (?, ?, ?)
            """,
            (SHABLYA, eid, etxt),
        )
    if seen_emoji:
        first = next(iter(seen_emoji))
        first_txt = next(str(r["emoji_text"]) for r in emoji_rows if str(r["emoji_id"]) == first)
        cur.execute(
            """
            INSERT INTO channel_start_emoji (channel_id, emoji_id, emoji_text)
            VALUES (?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET emoji_id=excluded.emoji_id, emoji_text=excluded.emoji_text
            """,
            (SHABLYA, first, first_txt),
        )

    # Чорний список по донору для каналу «Шабля» + слова донора ALERT SOS, якщо є
    bl_rows = old.execute(
        """
        SELECT channel_id, donor_id, word FROM blacklist_words
        WHERE user_id=? AND (channel_id=? OR donor_id=?)
        """,
        (USER_ID, str(SHABLYA), str(alert_donor["donor_id"]) if alert_donor else ""),
    ).fetchall()
    bl_count = 0
    for row in bl_rows:
        donor_id = str(row["donor_id"])
        word = str(row["word"] or "").strip()
        if not word:
            continue
        if str(row["channel_id"]) == str(SHABLYA) and int(donor_id) in SHABLYA_DONORS:
            scope_id = big_id
        elif alert_donor and donor_id == str(alert_donor["donor_id"]):
            scope_id = alert_id
        else:
            continue
        cur.execute(
            """
            INSERT OR IGNORE INTO copy_donor_blacklist
                (user_id, scope_type, scope_id, donor_id, word, created_at)
            VALUES (?, 'folder', ?, ?, ?, ?)
            """,
            (USER_ID, str(scope_id), donor_id, word, now()),
        )
        bl_count += 1

    # Водяні знаки «Шабля» по донорах
    NEW_WM_DIR.mkdir(parents=True, exist_ok=True)
    wm_count = 0
    wm_rows = old.execute(
        "SELECT * FROM watermarks WHERE user_id=? AND channel_id=?",
        (USER_ID, str(SHABLYA)),
    ).fetchall()
    manual_src = None
    for wm in wm_rows:
        donor_id = str(wm["donor_id"])
        if int(donor_id) not in SHABLYA_DONORS:
            continue
        src = resolve_wm(wm["watermark_file_path"])
        if not src:
            print("WM missing", wm["watermark_file_path"])
            continue
        dest_name = f"watermark_{USER_ID}_{SHABLYA}_{donor_id}.png"
        dest = NEW_WM_DIR / dest_name
        shutil.copy2(src, dest)
        rel = f"database/watermarks/{dest_name}"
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
                USER_ID,
                str(SHABLYA),
                donor_id,
                rel,
                wm["position"] or "bottom-right",
                int(wm["size_percent"] or 50),
                int(wm["opacity"] or 100),
                int(wm["indent"] or 0),
                now(),
                now(),
            ),
        )
        wm_count += 1
        if donor_id == str(pair["donor_id"]):
            manual_src = dest

    if manual_src:
        manual_name = f"watermark_{USER_ID}_{SHABLYA}_manual.png"
        shutil.copy2(manual_src, NEW_WM_DIR / manual_name)
        bankova = next(w for w in wm_rows if str(w["donor_id"]) == str(pair["donor_id"]))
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
                USER_ID,
                str(SHABLYA),
                f"database/watermarks/{manual_name}",
                bankova["position"] or "top-right",
                int(bankova["size_percent"] or 50),
                int(bankova["opacity"] or 100),
                int(bankova["indent"] or 0),
                now(),
                now(),
            ),
        )

    # GEO news для BIG CHANNEL
    news = old.execute(
        "SELECT * FROM folder_news_api WHERE user_id=? AND folder_id=60",
        (USER_ID,),
    ).fetchone()
    if news:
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
                USER_ID,
                big_id,
                news["selected_geos"],
                int(news["news_api_chat_id"]) if news["news_api_chat_id"] else None,
                str(news["news_api_chat_id"] or ""),
                (news["last_checked_at"] or now()),
                "active" if news["status"] == "active" else "inactive",
                now(),
                now(),
            ),
        )

    # Редактори папки BIG CHANNEL
    for ed in old.execute(
        "SELECT user_id FROM folder_editors WHERE folder_id=60 AND user_id!=?",
        (USER_ID,),
    ):
        cur.execute(
            """
            INSERT OR IGNORE INTO folder_editors (folder_id, editor_user_id, added_at)
            VALUES (?, ?, ?)
            """,
            (big_id, int(ed["user_id"]), now()),
        )
    for ed in old.execute(
        "SELECT user_id FROM folder_editors WHERE folder_id=61 AND user_id!=?",
        (USER_ID,),
    ):
        cur.execute(
            """
            INSERT OR IGNORE INTO folder_editors (folder_id, editor_user_id, added_at)
            VALUES (?, ?, ?)
            """,
            (alert_id, int(ed["user_id"]), now()),
        )

    cur.execute(
        """
        UPDATE folders SET channels_count=(
            SELECT COUNT(*) FROM channels WHERE folder_id=folders.id AND is_active=1
        )
        WHERE id IN (?, ?)
        """,
        (big_id, alert_id),
    )

    new.commit()
    print("backup", backup)
    print("BIG CHANNEL folder", big_id)
    print("ALERT SOS folder", alert_id)
    print("blacklists inserted attempts", bl_count)
    print("watermarks", wm_count)
    print("emojis", len(seen_emoji))
    old.close()
    new.close()


if __name__ == "__main__":
    main()
