"""OpenAI tools for SkyPost ChatGPT: account read/write + in-app help."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from database_functions.alerts_db import (
    get_channel_alerts_settings,
    update_channel_alerts_status,
)
from database_functions.billing_db import snapshot
from database_functions.channels_db import (
    get_all_channels,
    get_channel_by_id,
    get_user_channel_role,
)
from database_functions.chatgpt_db import (
    count_user_prompts,
    list_sessions,
    list_user_prompts,
    prompt_limit_for_user,
    save_user_prompt,
)
from database_functions.connection import cursor
from database_functions.folders_db import add_folder, get_folder_by_id, get_user_folders
from database_functions.posts_db import (
    add_scheduled_post,
    delete_scheduled_post,
    get_scheduled_post_by_id,
)

logger = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 4

APP_HELP: dict[str, str] = {
    "overview": (
        "SkyPost — бот для сітки Telegram-каналів: постинг, контент-план, копії з донорів, "
        "AI-асистент, тривоги, підписи, водяні знаки.\n"
        "Головне меню: Створити пост · Контент-план · Копії · AI-асистент · Налаштування · Підтримка.\n"
        "Підтримка: @SkyPostHelp · новини: @SkyPost_News."
    ),
    "channels": (
        "Канали: Налаштування → Канали/чати.\n"
        "1) Додайте бота адміном у канал (постинг).\n"
        "2) Надішліть боту будь-який пост з каналу або додайте через меню.\n"
        "3) Канал з’явиться у списку; можна призначити папку, редакторів, підпис, емодзі, тривоги.\n"
        "Ролі: owner (власник у боті) і admin (редактор)."
    ),
    "folders": (
        "Папки: Налаштування → Папки.\n"
        "Папка групує канали для масового постингу й налаштувань копій на всю сітку.\n"
        "Створення / перейменування / перенесення каналів — у меню папок. "
        "Один пост можна розіслати в усі канали папки."
    ),
    "posts": (
        "Ручний пост: «Створити пост» → текст/медіа → канали або папка → "
        "опублікувати зараз або запланувати.\n"
        "Можна додати URL-кнопки, підпис, авто-видалення, преміум-емодзі на початку.\n"
        "Через AI-чат можна запланувати текстовий пост інструментом schedule_text_post "
        "(час у форматі YYYY-MM-DD HH:MM)."
    ),
    "content_plan": (
        "Контент-план: календар запланованих і опублікованих постів по каналах.\n"
        "Можна відкрити день, відредагувати/скасувати/опублікувати зараз.\n"
        "У чаті AI: list_scheduled_posts / schedule_text_post / cancel_scheduled_post."
    ),
    "copy": (
        "Копії (дзеркало): підключіть групу-отримувач (approve) і донорів.\n"
        "Нові пости з донора → прев’ю в approve → Так / Ні / редагувати / AI / розклад / cross-post.\n"
        "Налаштування scope (канал/папка): пауза, дзвіночок, AI-рерайт, чорний список слів.\n"
        "Шлях: Копії в головному меню або налаштування каналу/папки."
    ),
    "alerts": (
        "Тривоги (Ukraine Alarm): Налаштування каналу → Тривоги → кнопка «Інструкція».\n"
        "1) Області або «Парсити всі». 2) Тексти: жовта / червона / відбій / збір / напрямок.\n"
        "3) Увімкнути статус. 4) Опційно: «Напрями з @povitryanatrivogaaa» (ракети/БПЛА).\n"
        "Плейсхолдери в текстах:\n"
        "  {region_name} — зона (район/громада/область)\n"
        "  {oblast_name} — область підписки\n"
        "  {region_type} — область|район|громада\n"
        "  {alert_types} — Повітряна, Артилерія…\n"
        "  {danger_level} — жовта|червона\n"
        "  {source_text} — лише шаблон напрямку: текст з каналу напрямів\n"
        "Приклад жовтої: «⚠️ Жовта\\n{region_name}\\n{oblast_name} · {alert_types}»\n"
        "Приклад відбою: «✅ Відбій\\n{region_name}»\n"
        "Приклад напрямку: «🛰 Напрямок\\n{source_text}»\n"
        "Жовта↔червона = окремі шаблони й окремий пост при зміні рівня.\n"
        "Без тексту/медіа для старту пост не піде. Статус можна паузити.\n"
        "У чаті: get_channel_status, set_alerts_status."
    ),
    "chatgpt": (
        "AI-асистент: окремий розділ у меню (PRO/ULTRA/бета).\n"
        "Новий чат, сценарії (рерайт, заголовки, пост…), бібліотека промптів, історія сесій.\n"
        "Запит ≈ 0.1 токена. Асистент бачить ваші канали/розклад через інструменти й може "
        "планувати текстові пости та зберігати промпти."
    ),
    "billing": (
        "Тариф і токени: у профілі / AI-хабі.\n"
        "AI-чат і AI-рерайт списують токени. Немає доступу — потрібен PRO, ULTRA або бета.\n"
        "Питання по оплаті — @SkyPostHelp."
    ),
}


OPENAI_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_account_info",
            "description": "Тариф, баланс токенів, кількість каналів/папок/чатів AI користувача.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_my_channels",
            "description": (
                "Список каналів/чатів користувача в SkyPost: назва, telegram id, "
                "папка, роль, тип, посилання."
            ),
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_my_folders",
            "description": "Список папок користувача з кількістю каналів.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_channel_status",
            "description": "Короткий статус каналу: роль, папка, тривоги, наявність у акаунті.",
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {
                        "type": "integer",
                        "description": "Telegram channel_id (від’ємний, напр. -100…)",
                    }
                },
                "required": ["channel_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_scheduled_posts",
            "description": "Заплановані (pending) пости користувача. Можна відфільтрувати по каналу.",
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {
                        "type": "integer",
                        "description": "Опційно: лише цей канал",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Макс. кількість (1–30), за замовчуванням 15",
                    },
                },
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_text_post",
            "description": (
                "Створити запланований текстовий пост у канал користувача (запис у контент-план). "
                "Час локальний бота: YYYY-MM-DD HH:MM або YYYY-MM-DD HH:MM:SS."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {"type": "integer"},
                    "text": {"type": "string", "description": "Текст поста"},
                    "scheduled_time": {
                        "type": "string",
                        "description": "YYYY-MM-DD HH:MM[:SS]",
                    },
                },
                "required": ["channel_id", "text", "scheduled_time"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_scheduled_post",
            "description": "Скасувати свій запланований пост за id із list_scheduled_posts.",
            "parameters": {
                "type": "object",
                "properties": {"post_id": {"type": "integer"}},
                "required": ["post_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_prompt",
            "description": "Зберегти промпт у бібліотеку AI користувача.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "body": {"type": "string", "description": "Інструкція для моделі"},
                },
                "required": ["title", "body"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_folder",
            "description": "Створити нову папку каналів у акаунті користувача.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_alerts_status",
            "description": "Увімкнути (active) або призупинити (paused) постинг тривог для каналу.",
            "parameters": {
                "type": "object",
                "properties": {
                    "channel_id": {"type": "integer"},
                    "status": {"type": "string", "enum": ["active", "paused"]},
                },
                "required": ["channel_id", "status"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_app_help",
            "description": (
                "Інструкції по SkyPost. topic: overview|channels|folders|posts|"
                "content_plan|copy|alerts|chatgpt|billing"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "enum": list(APP_HELP.keys()),
                    }
                },
                "required": ["topic"],
                "additionalProperties": False,
            },
        },
    },
]


def tools_system_addon() -> str:
    topics = ", ".join(APP_HELP.keys())
    return (
        "\n\nДоступ до акаунта користувача:\n"
        "- У тебе є інструменти (tools). Для фактів про канали, папки, розклад, тариф — "
        "ОБОВ’ЯЗКОВО викликай відповідний tool, не кажи що «немає доступу».\n"
        "- Питання «які в мене канали» → list_my_channels.\n"
        "- Інструкції по боту / «як зробити…» → get_app_help "
        f"(topic один з: {topics}).\n"
        "- Записи в контент-план: schedule_text_post / list_scheduled_posts / cancel_scheduled_post.\n"
        "- Перед записом у канал перевіряй, що channel_id з list_my_channels.\n"
        "- Після tool коротко підтвердь результат українською; не вигадуй id і назви."
    )


def _ok(data: Any) -> str:
    return json.dumps({"ok": True, "data": data}, ensure_ascii=False)


def _err(message: str) -> str:
    return json.dumps({"ok": False, "error": message}, ensure_ascii=False)


def _parse_scheduled_time(raw: str) -> tuple[str | None, str | None]:
    text = (raw or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(text, fmt)
            return dt.strftime("%Y-%m-%d %H:%M:%S"), None
        except ValueError:
            continue
    return None, "Невірний час. Використовуйте YYYY-MM-DD HH:MM"


def _folder_name(folder_id: int | None) -> str | None:
    if not folder_id:
        return None
    row = get_folder_by_id(int(folder_id))
    return row[1] if row else None


def _tool_get_account_info(user_id: int) -> str:
    info = snapshot(user_id)
    channels = get_all_channels(user_id) or []
    folders = get_user_folders(user_id) or []
    return _ok(
        {
            "plan": info.get("plan"),
            "plan_title": info.get("title"),
            "tokens": info.get("tokens"),
            "ai_enabled": bool(info.get("ai")),
            "channels_count": len(channels),
            "folders_count": len(folders),
            "ai_sessions": len(list_sessions(user_id) or []),
            "ai_prompts": count_user_prompts(user_id),
            "ai_prompt_limit": prompt_limit_for_user(user_id),
        }
    )


def _tool_list_channels(user_id: int) -> str:
    rows = get_all_channels(user_id) or []
    items = []
    for row in rows:
        channel_id = int(row[1])
        folder_id = row[11] if len(row) > 11 else None
        role = row[12] if len(row) > 12 else None
        items.append(
            {
                "channel_id": channel_id,
                "title": row[2],
                "username": row[3],
                "link": row[4],
                "type": row[5],
                "folder_id": folder_id,
                "folder_name": _folder_name(folder_id),
                "role": role,
            }
        )
    return _ok({"count": len(items), "channels": items})


def _tool_list_folders(user_id: int) -> str:
    rows = get_user_folders(user_id) or []
    items = [
        {
            "folder_id": int(r[0]),
            "name": r[1],
            "channels_count": int(r[5] or 0) if len(r) > 5 else 0,
        }
        for r in rows
    ]
    return _ok({"count": len(items), "folders": items})


def _tool_channel_status(user_id: int, channel_id: int) -> str:
    role = get_user_channel_role(user_id, channel_id)
    if not role:
        return _err("Канал не знайдено у вашому акаунті SkyPost.")
    row = get_channel_by_id(channel_id, user_id)
    if not row:
        return _err("Канал не знайдено.")
    folder_id = row[11] if len(row) > 11 else None
    alerts = get_channel_alerts_settings(user_id, channel_id)
    alerts_view = None
    if alerts:
        alerts_view = {
            "status": alerts.get("status"),
            "parse_all": bool(alerts.get("parse_all")),
            "regions": alerts.get("regions") or [],
            "has_yellow_text": bool(alerts.get("yellow_alert_text") or alerts.get("start_alert_text")),
            "has_red_text": bool(alerts.get("red_alert_text") or alerts.get("start_alert_text")),
            "has_end_text": bool(alerts.get("end_alert_text")),
        }
    return _ok(
        {
            "channel_id": channel_id,
            "title": row[2],
            "role": role,
            "folder_id": folder_id,
            "folder_name": _folder_name(folder_id),
            "link": row[4],
            "alerts": alerts_view,
        }
    )


def _tool_list_scheduled(user_id: int, channel_id: int | None, limit: int) -> str:
    limit = max(1, min(int(limit or 15), 30))
    if channel_id is not None:
        if not get_user_channel_role(user_id, int(channel_id)):
            return _err("Немає доступу до цього каналу.")
        cursor.execute(
            """
            SELECT id, channel_id, post_text, scheduled_time, status
            FROM scheduled_posts
            WHERE user_id = ? AND channel_id = ? AND status = 'pending'
            ORDER BY scheduled_time ASC
            LIMIT ?
            """,
            (int(user_id), int(channel_id), limit),
        )
    else:
        cursor.execute(
            """
            SELECT id, channel_id, post_text, scheduled_time, status
            FROM scheduled_posts
            WHERE user_id = ? AND status = 'pending'
            ORDER BY scheduled_time ASC
            LIMIT ?
            """,
            (int(user_id), limit),
        )
    rows = cursor.fetchall() or []
    items = []
    for r in rows:
        ch = get_channel_by_id(int(r[1]), user_id)
        preview = (r[2] or "").strip().replace("\n", " ")
        if len(preview) > 120:
            preview = preview[:117] + "…"
        items.append(
            {
                "post_id": int(r[0]),
                "channel_id": int(r[1]),
                "channel_title": ch[2] if ch else None,
                "scheduled_time": r[3],
                "preview": preview,
                "status": r[4],
            }
        )
    return _ok({"count": len(items), "posts": items})


def _tool_schedule(user_id: int, channel_id: int, text: str, scheduled_time: str) -> str:
    if not get_user_channel_role(user_id, int(channel_id)):
        return _err("Немає доступу до цього каналу.")
    body = (text or "").strip()
    if len(body) < 1:
        return _err("Порожній текст поста.")
    if len(body) > 4000:
        return _err("Текст задовгий (макс. 4000 символів для цього інструмента).")
    normalized, err = _parse_scheduled_time(scheduled_time)
    if err or not normalized:
        return _err(err or "Невірний час")
    post_id = add_scheduled_post(user_id, int(channel_id), normalized, body)
    ch = get_channel_by_id(int(channel_id), user_id)
    return _ok(
        {
            "post_id": post_id,
            "channel_id": int(channel_id),
            "channel_title": ch[2] if ch else None,
            "scheduled_time": normalized,
            "preview": body[:120],
        }
    )


def _tool_cancel_scheduled(user_id: int, post_id: int) -> str:
    row = get_scheduled_post_by_id(int(post_id))
    if not row:
        return _err("Пост не знайдено.")
    if int(row.get("user_id") or 0) != int(user_id):
        return _err("Це не ваш запланований пост.")
    if (row.get("status") or "") != "pending":
        return _err("Скасувати можна лише pending-пост.")
    if not get_user_channel_role(user_id, int(row["channel_id"])):
        return _err("Немає доступу до каналу цього поста.")
    ok = delete_scheduled_post(int(post_id))
    return _ok({"deleted": bool(ok), "post_id": int(post_id)}) if ok else _err("Не вдалося видалити.")


def _tool_save_prompt(user_id: int, title: str, body: str) -> str:
    pid, err = save_user_prompt(user_id, title, body)
    if err:
        return _err(err)
    return _ok({"prompt_id": pid, "title": (title or "").strip()[:80]})


def _tool_create_folder(user_id: int, name: str) -> str:
    clean = " ".join((name or "").strip().split())
    if len(clean) < 2:
        return _err("Назва папки занадто коротка.")
    if len(clean) > 64:
        return _err("Назва папки задовга (макс. 64).")
    fid = add_folder(clean, user_id)
    if not fid:
        return _err("Папка з такою назвою вже існує.")
    return _ok({"folder_id": int(fid), "name": clean})


def _tool_set_alerts_status(user_id: int, channel_id: int, status: str) -> str:
    if status not in ("active", "paused"):
        return _err("status має бути active або paused.")
    if not get_user_channel_role(user_id, int(channel_id)):
        return _err("Немає доступу до цього каналу.")
    settings = get_channel_alerts_settings(user_id, channel_id)
    if not settings:
        return _err("Для каналу ще немає налаштувань тривог. Увімкніть їх у меню каналу → Тривоги.")
    if not update_channel_alerts_status(user_id, channel_id, status):
        return _err("Не вдалося оновити статус.")
    return _ok({"channel_id": int(channel_id), "status": status})


def _tool_help(topic: str) -> str:
    key = (topic or "overview").strip().lower()
    if key not in APP_HELP:
        return _err(f"Невідомий topic. Доступні: {', '.join(APP_HELP)}")
    return _ok({"topic": key, "guide": APP_HELP[key]})


def execute_tool(user_id: int, name: str, arguments_json: str | None) -> str:
    try:
        args = json.loads(arguments_json or "{}")
        if not isinstance(args, dict):
            args = {}
    except json.JSONDecodeError:
        return _err("Невалідний JSON аргументів.")

    try:
        if name == "get_account_info":
            return _tool_get_account_info(user_id)
        if name == "list_my_channels":
            return _tool_list_channels(user_id)
        if name == "list_my_folders":
            return _tool_list_folders(user_id)
        if name == "get_channel_status":
            return _tool_channel_status(user_id, int(args["channel_id"]))
        if name == "list_scheduled_posts":
            cid = args.get("channel_id")
            return _tool_list_scheduled(
                user_id,
                int(cid) if cid is not None else None,
                int(args.get("limit") or 15),
            )
        if name == "schedule_text_post":
            return _tool_schedule(
                user_id,
                int(args["channel_id"]),
                str(args.get("text") or ""),
                str(args.get("scheduled_time") or ""),
            )
        if name == "cancel_scheduled_post":
            return _tool_cancel_scheduled(user_id, int(args["post_id"]))
        if name == "save_prompt":
            return _tool_save_prompt(
                user_id,
                str(args.get("title") or ""),
                str(args.get("body") or ""),
            )
        if name == "create_folder":
            return _tool_create_folder(user_id, str(args.get("name") or ""))
        if name == "set_alerts_status":
            return _tool_set_alerts_status(
                user_id,
                int(args["channel_id"]),
                str(args.get("status") or ""),
            )
        if name == "get_app_help":
            return _tool_help(str(args.get("topic") or "overview"))
        return _err(f"Невідомий інструмент: {name}")
    except KeyError as exc:
        return _err(f"Бракує аргументу: {exc}")
    except (TypeError, ValueError) as exc:
        return _err(f"Помилка аргументів: {exc}")
    except Exception:
        logger.exception("chatgpt tool %s failed", name)
        return _err("Внутрішня помилка інструмента.")
