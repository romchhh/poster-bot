"""ChatGPT / AI-асистент: сесії, повідомлення, бібліотека промптів."""

from __future__ import annotations

import json
from datetime import datetime

from database_functions.billing_db import snapshot
from database_functions.connection import conn, cursor

# Ліміт збережених користувацьких промптів за тарифом (§5.2 / §5.5)
PROMPT_LIMITS = {
    "none": 0,
    "trial": 0,
    "start": 0,
    "beta": 40,
    "pro": 25,
    "ultra": 100,
}

# Скільки повідомлень історії віддаємо в модель
CONTEXT_MESSAGE_LIMIT = 24
MAX_SESSIONS_LIST = 20
MAX_TITLE_LEN = 64
MAX_PROMPT_TITLE = 80
MAX_PROMPT_BODY = 4000
MAX_MESSAGE_CHARS = 8000


def create_chatgpt_tables() -> None:
    cursor.executescript(
        """
        CREATE TABLE IF NOT EXISTS chatgpt_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            title TEXT NOT NULL DEFAULT 'Новий чат',
            mode TEXT NOT NULL DEFAULT 'chat',
            scenario_key TEXT,
            system_prompt TEXT,
            archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_chatgpt_sessions_user
            ON chatgpt_sessions(user_id, archived, updated_at DESC);

        CREATE TABLE IF NOT EXISTS chatgpt_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            meta_json TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(session_id) REFERENCES chatgpt_sessions(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_chatgpt_messages_session
            ON chatgpt_messages(session_id, id);

        CREATE TABLE IF NOT EXISTS chatgpt_prompts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'custom',
            is_favorite INTEGER NOT NULL DEFAULT 0,
            uses_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_chatgpt_prompts_user
            ON chatgpt_prompts(user_id, is_favorite DESC, uses_count DESC);
        """
    )
    conn.commit()
    _seed_builtin_prompts()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def prompt_limit_for_user(user_id: int) -> int:
    info = snapshot(user_id)
    if not info.get("ai"):
        return 0
    return int(PROMPT_LIMITS.get(info.get("plan") or "none", 0))


def count_user_prompts(user_id: int) -> int:
    cursor.execute(
        "SELECT COUNT(*) FROM chatgpt_prompts WHERE user_id = ?",
        (int(user_id),),
    )
    return int(cursor.fetchone()[0] or 0)


def _seed_builtin_prompts() -> None:
    cursor.execute("SELECT COUNT(*) FROM chatgpt_prompts WHERE user_id IS NULL")
    if int(cursor.fetchone()[0] or 0) > 0:
        return
    stamp = _now()
    builtins = [
        (
            "Рерайт новини",
            "Перепиши текст свіжо й природно українською. Збережи факти, прибери воду. "
            "Без вступів на кшталт «Ось переписаний варіант». Лише готовий текст.",
            "rewrite",
        ),
        (
            "Сильний заголовок",
            "Дай рівно 5 варіантів заголовка для Telegram-каналу. Кожен з нового рядка, "
            "без нумерації й пояснень. Коротко, чітко, без клікбейту.",
            "heads",
        ),
        (
            "Telegram-пост",
            "Зроби з матеріалу готовий пост для Telegram: 1–2 абзаци, живий тон, "
            "без канцеляриту. Якщо доречно — додай 1 короткий підзаголовок на початку. "
            "Лише текст поста.",
            "post",
        ),
        (
            "Коротко / TL;DR",
            "Стисни текст до 2–4 речень українською, збережи ключові факти. Лише вижимка.",
            "short",
        ),
        (
            "Переклад UA",
            "Переклади українською літературно й природно. Збережи тон. Лише переклад.",
            "translate",
        ),
        (
            "Переклад EN",
            "Translate into clear natural English. Keep the tone. Return only the translation.",
            "translate",
        ),
        (
            "Редактура",
            "Виправ мову, пунктуацію й стиль. Не змінюй сенс і факти. Поверни лише виправлений текст.",
            "proof",
        ),
        (
            "Ідеї для сітки",
            "Запропонуй 5 ідей постів для новинної сітки каналів на основі теми. "
            "Кожна ідея — один рядок: заголовок + короткий кут. Без нумерації в стилі markdown.",
            "ideas",
        ),
        (
            "Тон: діловий",
            "Перепиши в стриманому діловому тоні для серйозного новинного каналу. Лише текст.",
            "tone",
        ),
        (
            "Тон: емоційний",
            "Перепиши живіше й емоційніше, але без маніпуляцій і без фейкових фактів. Лише текст.",
            "tone",
        ),
    ]
    cursor.executemany(
        """
        INSERT INTO chatgpt_prompts
            (user_id, title, body, category, is_favorite, uses_count, created_at, updated_at)
        VALUES (NULL, ?, ?, ?, 0, 0, ?, ?)
        """,
        [(t, b, c, stamp, stamp) for t, b, c in builtins],
    )
    conn.commit()


def create_session(
    user_id: int,
    *,
    title: str = "Новий чат",
    mode: str = "chat",
    scenario_key: str | None = None,
    system_prompt: str | None = None,
) -> int:
    stamp = _now()
    cursor.execute(
        """
        INSERT INTO chatgpt_sessions
            (user_id, title, mode, scenario_key, system_prompt, archived, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 0, ?, ?)
        """,
        (
            int(user_id),
            (title or "Новий чат")[:MAX_TITLE_LEN],
            mode or "chat",
            scenario_key,
            system_prompt,
            stamp,
            stamp,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def get_session(session_id: int, user_id: int | None = None) -> dict | None:
    if user_id is None:
        cursor.execute(
            """
            SELECT id, user_id, title, mode, scenario_key, system_prompt, archived,
                   created_at, updated_at
            FROM chatgpt_sessions WHERE id = ?
            """,
            (int(session_id),),
        )
    else:
        cursor.execute(
            """
            SELECT id, user_id, title, mode, scenario_key, system_prompt, archived,
                   created_at, updated_at
            FROM chatgpt_sessions WHERE id = ? AND user_id = ?
            """,
            (int(session_id), int(user_id)),
        )
    row = cursor.fetchone()
    if not row:
        return None
    return {
        "id": int(row[0]),
        "user_id": int(row[1]),
        "title": row[2] or "Чат",
        "mode": row[3] or "chat",
        "scenario_key": row[4],
        "system_prompt": row[5],
        "archived": bool(row[6]),
        "created_at": row[7],
        "updated_at": row[8],
    }


def touch_session(session_id: int, *, title: str | None = None) -> None:
    if title:
        cursor.execute(
            "UPDATE chatgpt_sessions SET updated_at = ?, title = ? WHERE id = ?",
            (_now(), title[:MAX_TITLE_LEN], int(session_id)),
        )
    else:
        cursor.execute(
            "UPDATE chatgpt_sessions SET updated_at = ? WHERE id = ?",
            (_now(), int(session_id)),
        )
    conn.commit()


def archive_session(session_id: int, user_id: int) -> bool:
    cursor.execute(
        "UPDATE chatgpt_sessions SET archived = 1, updated_at = ? WHERE id = ? AND user_id = ?",
        (_now(), int(session_id), int(user_id)),
    )
    conn.commit()
    return cursor.rowcount > 0


def list_sessions(user_id: int, *, limit: int = MAX_SESSIONS_LIST) -> list[dict]:
    cursor.execute(
        """
        SELECT id, title, mode, scenario_key, updated_at,
               (SELECT COUNT(*) FROM chatgpt_messages m WHERE m.session_id = s.id)
        FROM chatgpt_sessions s
        WHERE user_id = ? AND archived = 0
        ORDER BY updated_at DESC
        LIMIT ?
        """,
        (int(user_id), int(limit)),
    )
    return [
        {
            "id": int(r[0]),
            "title": r[1] or "Чат",
            "mode": r[2],
            "scenario_key": r[3],
            "updated_at": r[4],
            "messages": int(r[5] or 0),
        }
        for r in cursor.fetchall()
    ]


def get_latest_session(user_id: int) -> dict | None:
    rows = list_sessions(user_id, limit=1)
    return rows[0] if rows else None


def add_message(
    session_id: int,
    role: str,
    content: str,
    *,
    meta: dict | None = None,
) -> int:
    stamp = _now()
    cursor.execute(
        """
        INSERT INTO chatgpt_messages (session_id, role, content, meta_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            int(session_id),
            role,
            (content or "")[:MAX_MESSAGE_CHARS],
            json.dumps(meta or {}, ensure_ascii=False),
            stamp,
        ),
    )
    conn.commit()
    touch_session(session_id)
    return int(cursor.lastrowid)


def list_messages(session_id: int, *, limit: int = CONTEXT_MESSAGE_LIMIT) -> list[dict]:
    cursor.execute(
        """
        SELECT id, role, content, meta_json, created_at
        FROM chatgpt_messages
        WHERE session_id = ?
        ORDER BY id DESC
        LIMIT ?
        """,
        (int(session_id), int(limit)),
    )
    rows = list(reversed(cursor.fetchall()))
    out = []
    for r in rows:
        try:
            meta = json.loads(r[3] or "{}")
        except json.JSONDecodeError:
            meta = {}
        out.append(
            {
                "id": int(r[0]),
                "role": r[1],
                "content": r[2] or "",
                "meta": meta if isinstance(meta, dict) else {},
                "created_at": r[4],
            }
        )
    return out


def count_messages(session_id: int) -> int:
    cursor.execute(
        "SELECT COUNT(*) FROM chatgpt_messages WHERE session_id = ?",
        (int(session_id),),
    )
    return int(cursor.fetchone()[0] or 0)


def list_builtin_prompts() -> list[dict]:
    cursor.execute(
        """
        SELECT id, title, body, category, uses_count
        FROM chatgpt_prompts
        WHERE user_id IS NULL
        ORDER BY id ASC
        """
    )
    return [
        {
            "id": int(r[0]),
            "title": r[1],
            "body": r[2],
            "category": r[3],
            "uses_count": int(r[4] or 0),
            "builtin": True,
            "is_favorite": False,
        }
        for r in cursor.fetchall()
    ]


def list_user_prompts(user_id: int) -> list[dict]:
    cursor.execute(
        """
        SELECT id, title, body, category, is_favorite, uses_count
        FROM chatgpt_prompts
        WHERE user_id = ?
        ORDER BY is_favorite DESC, uses_count DESC, updated_at DESC
        """,
        (int(user_id),),
    )
    return [
        {
            "id": int(r[0]),
            "title": r[1],
            "body": r[2],
            "category": r[3],
            "is_favorite": bool(r[4]),
            "uses_count": int(r[5] or 0),
            "builtin": False,
        }
        for r in cursor.fetchall()
    ]


def get_prompt(prompt_id: int, user_id: int | None = None) -> dict | None:
    cursor.execute(
        """
        SELECT id, user_id, title, body, category, is_favorite, uses_count
        FROM chatgpt_prompts WHERE id = ?
        """,
        (int(prompt_id),),
    )
    row = cursor.fetchone()
    if not row:
        return None
    owner = row[1]
    if owner is not None and user_id is not None and int(owner) != int(user_id):
        return None
    return {
        "id": int(row[0]),
        "user_id": int(owner) if owner is not None else None,
        "title": row[2],
        "body": row[3],
        "category": row[4],
        "is_favorite": bool(row[5]),
        "uses_count": int(row[6] or 0),
        "builtin": owner is None,
    }


def save_user_prompt(user_id: int, title: str, body: str, *, category: str = "custom") -> tuple[int | None, str | None]:
    limit = prompt_limit_for_user(user_id)
    if limit <= 0:
        return None, "Збереження промптів доступне на PRO / ULTRA / бета."
    if count_user_prompts(user_id) >= limit:
        return None, f"Ліміт бібліотеки: {limit} промптів для вашого тарифу."
    title = (title or "").strip()[:MAX_PROMPT_TITLE]
    body = (body or "").strip()[:MAX_PROMPT_BODY]
    if len(title) < 2 or len(body) < 8:
        return None, "Занадто короткий заголовок або текст промпта."
    stamp = _now()
    cursor.execute(
        """
        INSERT INTO chatgpt_prompts
            (user_id, title, body, category, is_favorite, uses_count, created_at, updated_at)
        VALUES (?, ?, ?, ?, 0, 0, ?, ?)
        """,
        (int(user_id), title, body, category or "custom", stamp, stamp),
    )
    conn.commit()
    return int(cursor.lastrowid), None


def delete_user_prompt(prompt_id: int, user_id: int) -> bool:
    cursor.execute(
        "DELETE FROM chatgpt_prompts WHERE id = ? AND user_id = ?",
        (int(prompt_id), int(user_id)),
    )
    conn.commit()
    return cursor.rowcount > 0


def toggle_favorite_prompt(prompt_id: int, user_id: int) -> bool | None:
    p = get_prompt(prompt_id, user_id)
    if not p or p["builtin"]:
        return None
    new_val = 0 if p["is_favorite"] else 1
    cursor.execute(
        "UPDATE chatgpt_prompts SET is_favorite = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (new_val, _now(), int(prompt_id), int(user_id)),
    )
    conn.commit()
    return bool(new_val)


def bump_prompt_use(prompt_id: int) -> None:
    cursor.execute(
        "UPDATE chatgpt_prompts SET uses_count = uses_count + 1, updated_at = ? WHERE id = ?",
        (_now(), int(prompt_id)),
    )
    conn.commit()
