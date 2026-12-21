"""Shared photo library: Telegram file_id + searchable description."""

from __future__ import annotations

import re
from datetime import datetime

from database_functions.connection import conn, cursor

_STOP = {
    "а",
    "і",
    "й",
    "та",
    "або",
    "для",
    "про",
    "від",
    "по",
    "на",
    "у",
    "в",
    "з",
    "із",
    "це",
    "цей",
    "ця",
    "ці",
    "що",
    "як",
    "the",
    "a",
    "an",
    "and",
    "or",
    "of",
    "to",
    "in",
    "on",
    "for",
    "with",
    "from",
}


def create_image_library_tables() -> None:
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS image_library (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            file_id TEXT NOT NULL,
            file_unique_id TEXT,
            description TEXT NOT NULL DEFAULT '',
            search_blob TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'unknown',
            source_url TEXT,
            query_text TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_image_library_unique "
        "ON image_library(file_unique_id) WHERE file_unique_id IS NOT NULL AND file_unique_id != ''"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_image_library_search ON image_library(search_blob)"
    )
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_image_library_user ON image_library(user_id, created_at DESC)"
    )
    conn.commit()
    _migrate_from_copy_mirror_ai_images()


def tokenize_for_search(text: str) -> list[str]:
    words = [
        w.lower()
        for w in re.findall(r"[A-Za-zА-Яа-яЇїІіЄєҐґ0-9]+", text or "")
    ]
    out: list[str] = []
    seen: set[str] = set()
    for w in words:
        if len(w) < 2 or w in _STOP or w in seen:
            continue
        seen.add(w)
        out.append(w)
    return out[:100]


def build_search_blob(*parts: str) -> str:
    joined = " ".join(p for p in parts if p)
    return " ".join(tokenize_for_search(joined))


def save_image(
    *,
    file_id: str,
    description: str = "",
    user_id: int | None = None,
    file_unique_id: str | None = None,
    source: str = "unknown",
    source_url: str | None = None,
    query_text: str | None = None,
) -> int | None:
    fid = (file_id or "").strip()
    if not fid:
        return None
    desc = (description or "").strip()[:800]
    query = (query_text or "").strip()[:400]
    unique = (file_unique_id or "").strip() or None
    blob = build_search_blob(desc, query)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    existing = None
    if unique:
        cursor.execute(
            "SELECT id, description, search_blob FROM image_library WHERE file_unique_id = ?",
            (unique,),
        )
        existing = cursor.fetchone()
    if existing is None:
        cursor.execute(
            "SELECT id, description, search_blob FROM image_library WHERE file_id = ?",
            (fid,),
        )
        existing = cursor.fetchone()
    if existing:
        row_id = int(existing[0])
        # Enrich description / blob if we got better text later.
        new_desc = desc or (existing[1] or "")
        new_blob = build_search_blob(new_desc, query, existing[2] or "")
        cursor.execute(
            """
            UPDATE image_library
            SET file_id = ?,
                file_unique_id = COALESCE(NULLIF(?, ''), file_unique_id),
                description = ?,
                search_blob = ?,
                source = COALESCE(NULLIF(?, ''), source),
                source_url = COALESCE(?, source_url),
                query_text = COALESCE(NULLIF(?, ''), query_text),
                user_id = COALESCE(?, user_id)
            WHERE id = ?
            """,
            (
                fid,
                unique or "",
                new_desc[:800],
                new_blob,
                source,
                source_url,
                query,
                int(user_id) if user_id is not None else None,
                row_id,
            ),
        )
        conn.commit()
        return row_id

    cursor.execute(
        """
        INSERT INTO image_library
            (user_id, file_id, file_unique_id, description, search_blob,
             source, source_url, query_text, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(user_id) if user_id is not None else None,
            fid,
            unique or "",
            desc,
            blob,
            source or "unknown",
            source_url,
            query,
            now,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def search_images(
    query: str,
    *,
    limit: int = 5,
    user_id: int | None = None,
) -> list[dict]:
    """Ranked local search by description / search_blob tokens."""
    tokens = tokenize_for_search(query)
    if not tokens:
        return []
    n = max(1, min(int(limit), 10))

    # Pull a bounded candidate set; prefer same-user hits, then recent.
    params: list = []
    where_bits = []
    for tok in tokens[:6]:
        where_bits.append("(search_blob LIKE ? OR description LIKE ? OR query_text LIKE ?)")
        like = f"%{tok}%"
        params.extend([like, like, like])
    where_sql = " OR ".join(where_bits)

    order_user = ""
    if user_id is not None:
        order_user = "CASE WHEN user_id = ? THEN 0 ELSE 1 END,"
        params.append(int(user_id))

    sql = f"""
        SELECT id, user_id, file_id, file_unique_id, description, search_blob,
               source, source_url, query_text, created_at
        FROM image_library
        WHERE {where_sql}
        ORDER BY {order_user} id DESC
        LIMIT 120
    """
    cursor.execute(sql, params)
    rows = cursor.fetchall()

    scored: list[tuple[float, dict]] = []
    token_set = set(tokens)
    for r in rows:
        desc = r[4] or ""
        blob = r[5] or ""
        qtxt = r[8] or ""
        hay_tokens = set(tokenize_for_search(f"{desc} {blob} {qtxt}"))
        hit = token_set & hay_tokens
        if not hit:
            # Fallback substring hits for short tokens / stems
            hit = {t for t in token_set if t in blob or t in desc.lower() or t in qtxt.lower()}
        if not hit:
            continue
        score = len(hit) / max(len(token_set), 1)
        if user_id is not None and r[1] == int(user_id):
            score += 0.15
        # Prefer denser descriptions
        if len(desc) >= 40:
            score += 0.05
        scored.append(
            (
                score,
                {
                    "id": int(r[0]),
                    "user_id": r[1],
                    "file_id": r[2],
                    "file_unique_id": r[3] or "",
                    "description": desc,
                    "title": (desc or qtxt or "З бібліотеки")[:120],
                    "source": r[6] or "library",
                    "source_url": r[7] or "",
                    "query_text": qtxt,
                    "created_at": r[9],
                    "from_library": True,
                    "score": round(score, 3),
                },
            )
        )

    scored.sort(key=lambda x: (-x[0], -(x[1]["id"])))
    # Dedupe by file_unique_id / file_id
    out: list[dict] = []
    seen: set[str] = set()
    for _, item in scored:
        key = item.get("file_unique_id") or item["file_id"]
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
        if len(out) >= n:
            break
    return out


def _migrate_from_copy_mirror_ai_images() -> None:
    """One-time import of older mirror AI photos into the shared library."""
    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='copy_mirror_ai_images'"
    )
    if not cursor.fetchone():
        return
    cursor.execute("SELECT COUNT(*) FROM image_library")
    if int(cursor.fetchone()[0] or 0) > 0:
        return
    cursor.execute(
        """
        SELECT user_id, telegram_file_id, telegram_file_unique_id,
               summary_text, search_blob, source, created_at
        FROM copy_mirror_ai_images
        ORDER BY id
        """
    )
    rows = cursor.fetchall()
    if not rows:
        return
    for r in rows:
        cursor.execute(
            """
            INSERT OR IGNORE INTO image_library
                (user_id, file_id, file_unique_id, description, search_blob,
                 source, source_url, query_text, created_at)
            VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?)
            """,
            (
                r[0],
                r[1],
                r[2] or "",
                r[3] or "",
                r[4] or build_search_blob(r[3] or ""),
                r[5] or "ai_generate",
                r[6] or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            ),
        )
    conn.commit()
