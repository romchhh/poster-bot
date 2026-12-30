"""SkyPost ChatGPT product layer: multi-turn chat, scenarios, billing."""

from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import Any, Awaitable, Callable

from config import (
    DEFAULT_OPENAI_MODEL,
    OPENAI_FREQUENCY_PENALTY,
    OPENAI_MAX_COMPLETION_TOKENS,
    OPENAI_PRESENCE_PENALTY,
    OPENAI_RETRIES,
    OPENAI_SEED,
    OPENAI_TEMPERATURE,
    OPENAI_TIMEOUT,
    OPENAI_TOP_P,
)
from database_functions.billing_db import refund_tokens, spend_tokens, snapshot
from database_functions.chatgpt_db import (
    CONTEXT_MESSAGE_LIMIT,
    add_message,
    bump_prompt_use,
    count_messages,
    create_session,
    get_prompt,
    get_session,
    list_messages,
    touch_session,
)
from utils.chatgpt_tools import (
    MAX_TOOL_ROUNDS,
    OPENAI_TOOLS,
    execute_tool,
    tools_system_addon,
)
from utils.copy_utils.ai import get_async_openai

logger = logging.getLogger(__name__)

StatusCallback = Callable[[str], Awaitable[None]]
PartialCallback = Callable[[str], Awaitable[None]]

TOOL_STATUS_UA: dict[str, str] = {
    "get_account_info": "Дивлюсь тариф і баланс…",
    "list_my_channels": "Збираю ваші канали…",
    "list_my_folders": "Дивлюсь папки…",
    "get_channel_status": "Перевіряю канал…",
    "list_scheduled_posts": "Дивлюсь розклад…",
    "schedule_text_post": "Планую пост…",
    "cancel_scheduled_post": "Скасовую запланований пост…",
    "save_prompt": "Зберігаю промпт…",
    "create_folder": "Створюю папку…",
    "set_alerts_status": "Оновлюю статус тривог…",
    "get_app_help": "Шукаю в довідці SkyPost…",
}

_TELEGRAM_HTML_TAG = re.compile(
    r"</?(?:b|i|u|s|a|code|pre|blockquote|tg-emoji|tg-spoiler)\b",
    re.IGNORECASE,
)

SKYPOST_SYSTEM = """Ти — AI-асистент SkyPost: newsroom-помічник для редакторів Telegram-каналів і сіток.

Правила:
- Відповідай українською, якщо користувач не просить інше.
- Пиши чітко, без води. Для постів — готовий текст без преамбул («Ось варіант:»).
- Не вигадуй фактів, цифр, цитат і посилань.
- HTML у відповіді не використовуй, якщо явно не попросили.
- Якщо просять кілька варіантів — нумеруй коротко або давай по одному на рядок.
- Тон: професійний редактор новин, коротко і по суті.
- Ти маєш доступ до акаунта цього користувача через tools (канали, папки, розклад, довідка).
  Ніколи не кажи, що «немає доступу до облікового запису» — спочатку виклич tool."""

SCENARIOS: dict[str, dict[str, str]] = {
    "rewrite": {
        "title": "Рерайт",
        "hint": "Надішліть текст — зроблю свіжий рерайт зі збереженням фактів.",
        "system": (
            "Ти редактор новин. Перепиши текст природно українською, збережи факти, "
            "прибери воду. Поверни лише готовий текст."
        ),
    },
    "heads": {
        "title": "Заголовки",
        "hint": "Надішліть матеріал — дам 5 сильних заголовків для Telegram.",
        "system": (
            "Дай рівно 5 заголовків для Telegram-каналу. Кожен з нового рядка, "
            "без нумерації й пояснень. Коротко, без клікбейту."
        ),
    },
    "post": {
        "title": "Telegram-пост",
        "hint": "Надішліть сирий матеріал — зберу готовий пост.",
        "system": (
            "Зроби готовий пост для Telegram: 1–3 абзаци, живий тон, без канцеляриту. "
            "За потреби додай короткий підзаголовок на початку. Лише текст поста."
        ),
    },
    "short": {
        "title": "Коротко",
        "hint": "Надішліть довгий текст — стисну до суті.",
        "system": "Стисни до 2–4 речень українською, збережи ключові факти. Лише вижимка.",
    },
    "uk": {
        "title": "→ UA",
        "hint": "Надішліть текст для перекладу українською.",
        "system": "Переклади українською літературно й природно. Лише переклад.",
    },
    "en": {
        "title": "→ EN",
        "hint": "Send text to translate into English.",
        "system": "Translate into clear natural English. Return only the translation.",
    },
    "proof": {
        "title": "Редактура",
        "hint": "Надішліть текст — виправлю мову без зміни сенсу.",
        "system": "Виправ мову й пунктуацію, не змінюй сенс. Лише виправлений текст.",
    },
    "ideas": {
        "title": "Ідеї",
        "hint": "Опишіть тему / нішу — запропоную ідеї постів.",
        "system": (
            "Запропонуй 5 ідей постів для новинної сітки. Кожна ідея — один рядок: "
            "заголовок + короткий кут. Без markdown."
        ),
    },
    "improve": {
        "title": "Покращити",
        "hint": "Надішліть пост — зроблю ясніше і сильніше.",
        "system": (
            "Покращ текст: ясніше, сильніше, без зміни сенсу. "
            "Не вигадуй HTML. Поверни лише готовий текст."
        ),
    },
}


def title_from_user_text(text: str) -> str:
    clean = " ".join((text or "").strip().split())
    if not clean:
        return "Новий чат"
    return (clean[:48] + ("…" if len(clean) > 48 else "")).strip()


def format_assistant_html(text: str) -> str:
    return html.escape((text or "").strip())


def text_looks_like_telegram_html(text: str) -> bool:
    if not (text or "").strip():
        return False
    return bool(_TELEGRAM_HTML_TAG.search(text) or "<tg-emoji" in text)


def mirror_improve_result_to_html(source_html: str | None, improved: str) -> str:
    """Зберегти Telegram HTML після AI, якщо у джерелі була розмітка."""
    improved = (improved or "").strip()
    if not improved:
        return (source_html or "").strip()[:4000]
    if text_looks_like_telegram_html(improved):
        try:
            from utils.channel_caption_format import normalize_caption_html
            from utils.copy_utils.copy_mirror_bot_delivery import fit_telegram_html

            return fit_telegram_html(normalize_caption_html(improved), 4000)
        except Exception:
            return improved[:4000]
    src = (source_html or "").strip()
    if text_looks_like_telegram_html(src):
        escaped = html.escape(improved)
        first_nl = escaped.find("\n")
        if first_nl > 0:
            return f"<b>{escaped[:first_nl]}</b>{escaped[first_nl:]}"[:4000]
        return f"<b>{escaped}</b>"[:4000]
    return html.escape(improved)[:4000]


def clean_model_text(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
    return text


def _completion_kwargs(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    stream: bool = False,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": DEFAULT_OPENAI_MODEL,
        "messages": messages,
        "max_tokens": OPENAI_MAX_COMPLETION_TOKENS,
        "temperature": OPENAI_TEMPERATURE,
        "top_p": OPENAI_TOP_P,
        "frequency_penalty": OPENAI_FREQUENCY_PENALTY,
        "presence_penalty": OPENAI_PRESENCE_PENALTY,
        "seed": OPENAI_SEED,
        "timeout": OPENAI_TIMEOUT,
        "stream": stream,
    }
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    return kwargs


def _cancelled(cancel_event: asyncio.Event | None) -> bool:
    return bool(cancel_event is not None and cancel_event.is_set())


class _StreamCancelled(Exception):
    """User stopped generation mid-stream."""

    def __init__(self, partial: str = "") -> None:
        super().__init__("cancelled")
        self.partial = partial or ""


async def _chat_completion_message(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
) -> Any:
    client = get_async_openai()
    last_exc: Exception | None = None
    for attempt in range(OPENAI_RETRIES):
        try:
            resp = await client.chat.completions.create(
                **_completion_kwargs(messages, tools=tools, stream=False)
            )
            return resp.choices[0].message
        except Exception as exc:
            last_exc = exc
            if attempt < OPENAI_RETRIES - 1:
                await asyncio.sleep(2 * (attempt + 1))
            else:
                logger.exception("chatgpt completion failed: %s", last_exc)
                raise
    raise RuntimeError("OpenAI недоступний")


async def _chat_completion(messages: list[dict[str, Any]]) -> str:
    msg = await _chat_completion_message(messages)
    return clean_model_text(msg.content or "")


def _assistant_message_dict(msg: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "role": "assistant",
        "content": msg.content or None,
    }
    tool_calls = getattr(msg, "tool_calls", None) or []
    if tool_calls:
        data["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.function.name,
                    "arguments": tc.function.arguments or "{}",
                },
            }
            for tc in tool_calls
        ]
    return data


class _ToolCallAcc:
    __slots__ = ("id", "name", "arguments")

    def __init__(self) -> None:
        self.id: str = ""
        self.name: str = ""
        self.arguments: str = ""


async def _chat_completion_stream(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    on_partial: PartialCallback | None = None,
    cancel_event: asyncio.Event | None = None,
) -> dict[str, Any]:
    """Stream one completion. Returns assistant message dict (content and/or tool_calls)."""
    client = get_async_openai()
    last_exc: Exception | None = None
    for attempt in range(OPENAI_RETRIES):
        content_parts: list[str] = []
        tool_acc: dict[int, _ToolCallAcc] = {}
        last_emit = 0.0
        saw_tools = False
        try:
            stream = await client.chat.completions.create(
                **_completion_kwargs(messages, tools=tools, stream=True)
            )
            async for chunk in stream:
                if _cancelled(cancel_event):
                    raise _StreamCancelled("".join(content_parts))
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if delta and delta.tool_calls:
                    saw_tools = True
                    for tc in delta.tool_calls:
                        idx = int(tc.index or 0)
                        slot = tool_acc.setdefault(idx, _ToolCallAcc())
                        if tc.id:
                            slot.id = tc.id
                        if tc.function:
                            if tc.function.name:
                                slot.name = tc.function.name
                            if tc.function.arguments:
                                slot.arguments += tc.function.arguments
                if delta and delta.content and not saw_tools:
                    content_parts.append(delta.content)
                    now = time.monotonic()
                    if on_partial and (now - last_emit) >= 0.28:
                        last_emit = now
                        await on_partial("".join(content_parts))
            text = "".join(content_parts)
            if on_partial and text and not tool_acc:
                await on_partial(text)
            out: dict[str, Any] = {
                "role": "assistant",
                "content": text or None,
            }
            if tool_acc:
                out["tool_calls"] = [
                    {
                        "id": tool_acc[i].id or f"call_{i}",
                        "type": "function",
                        "function": {
                            "name": tool_acc[i].name,
                            "arguments": tool_acc[i].arguments or "{}",
                        },
                    }
                    for i in sorted(tool_acc)
                ]
            return out
        except _StreamCancelled:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt < OPENAI_RETRIES - 1:
                await asyncio.sleep(2 * (attempt + 1))
            else:
                logger.exception("chatgpt stream failed: %s", last_exc)
                raise
    raise RuntimeError("OpenAI недоступний")


async def _chat_with_tools(
    *,
    user_id: int,
    messages: list[dict[str, Any]],
    enable_tools: bool = True,
    on_status: StatusCallback | None = None,
    on_partial: PartialCallback | None = None,
    cancel_event: asyncio.Event | None = None,
) -> str:
    tools = OPENAI_TOOLS if enable_tools else None
    api_messages = list(messages)
    rounds = MAX_TOOL_ROUNDS if enable_tools else 1
    partial_buf = ""

    async def _emit_status(text: str) -> None:
        if on_status:
            await on_status(text)

    async def _track_partial(text: str) -> None:
        nonlocal partial_buf
        partial_buf = text
        if on_partial:
            await on_partial(text)

    for round_i in range(rounds):
        if _cancelled(cancel_event):
            raise _StreamCancelled(partial_buf)
        if round_i == 0:
            await _emit_status("Пишу…")
        try:
            msg_dict = await _chat_completion_stream(
                api_messages,
                tools=tools,
                on_partial=_track_partial,
                cancel_event=cancel_event,
            )
        except _StreamCancelled as exc:
            raise _StreamCancelled(exc.partial or partial_buf) from exc

        tool_calls = msg_dict.get("tool_calls") or []
        if not tool_calls:
            return clean_model_text(msg_dict.get("content") or "")

        # Tool round — reset "writing" UI to action labels
        api_messages.append(msg_dict)
        for tc in tool_calls:
            if _cancelled(cancel_event):
                raise _StreamCancelled(partial_buf)
            fn = tc.get("function") or {}
            name = fn.get("name") or ""
            label = TOOL_STATUS_UA.get(name) or f"Виконую {name}…"
            await _emit_status(label)
            result = execute_tool(user_id, name, fn.get("arguments") or "{}")
            api_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.get("id"),
                    "content": result,
                }
            )

    await _emit_status("Пишу відповідь…")
    try:
        msg_dict = await _chat_completion_stream(
            api_messages,
            tools=None,
            on_partial=_track_partial,
            cancel_event=cancel_event,
        )
    except _StreamCancelled as exc:
        raise _StreamCancelled(exc.partial or partial_buf) from exc
    return clean_model_text(msg_dict.get("content") or "")


def _build_messages(
    *,
    system_prompt: str,
    history: list[dict],
    user_text: str,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for m in history:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            out.append({"role": role, "content": content})
    out.append({"role": "user", "content": user_text})
    return out


async def start_chat_session(
    user_id: int,
    *,
    scenario_key: str | None = None,
    prompt_id: int | None = None,
    title: str | None = None,
    billing_user_id: int | None = None,
) -> tuple[dict | None, str | None]:
    info = snapshot(int(billing_user_id or user_id))
    if not info.get("ai"):
        return None, "AI-асистент доступний на PRO, ULTRA і в беті."

    system = SKYPOST_SYSTEM + tools_system_addon()
    mode = "chat"
    scen = None
    if scenario_key and scenario_key in SCENARIOS:
        scen = scenario_key
        mode = "scenario"
        system = (
            f"{SKYPOST_SYSTEM}{tools_system_addon()}\n\n"
            f"Режим «{SCENARIOS[scenario_key]['title']}»:\n{SCENARIOS[scenario_key]['system']}"
        )
    elif prompt_id is not None:
        prompt = get_prompt(int(prompt_id), user_id)
        if not prompt:
            return None, "Промпт не знайдено."
        mode = "prompt"
        system = (
            f"{SKYPOST_SYSTEM}{tools_system_addon()}\n\n"
            f"Активний промпт «{prompt['title']}»:\n{prompt['body']}"
        )
        bump_prompt_use(int(prompt_id))
        title = title or prompt["title"]

    sid = create_session(
        user_id,
        title=title or (SCENARIOS[scen]["title"] if scen else "Новий чат"),
        mode=mode,
        scenario_key=scen,
        system_prompt=system,
    )
    return get_session(sid, user_id), None


async def send_chat_turn(
    user_id: int,
    session_id: int,
    user_text: str,
    *,
    on_status: StatusCallback | None = None,
    on_partial: PartialCallback | None = None,
    cancel_event: asyncio.Event | None = None,
    billing_user_id: int | None = None,
) -> tuple[str | None, str | None, dict[str, Any]]:
    """Returns (assistant_text, error, meta). Charges 0.1 token on success path start.

    Optional callbacks power live Telegram streaming:
    - on_status: tool / thinking labels
    - on_partial: growing assistant text
    - cancel_event: set to stop generation
    """
    meta: dict[str, Any] = {}
    session = get_session(session_id, user_id)
    if not session or session.get("archived"):
        return None, "Сесію не знайдено. Почніть новий чат.", meta

    text = (user_text or "").strip()
    if not text:
        return None, "Надішліть текстове повідомлення.", meta
    if len(text) > 7000:
        return None, "Занадто довге повідомлення (макс. ~7000 символів).", meta

    bill_uid = int(billing_user_id or user_id)
    token_err = spend_tokens(bill_uid, "ai_text")
    if token_err:
        return None, token_err, meta

    history = list_messages(session_id, limit=CONTEXT_MESSAGE_LIMIT)
    system = session.get("system_prompt") or (SKYPOST_SYSTEM + tools_system_addon())
    if "list_my_channels" not in system:
        system = f"{system}{tools_system_addon()}"
    api_messages = _build_messages(system_prompt=system, history=history, user_text=text)

    try:
        answer = await _chat_with_tools(
            user_id=user_id,
            messages=api_messages,
            enable_tools=True,
            on_status=on_status,
            on_partial=on_partial,
            cancel_event=cancel_event,
        )
    except _StreamCancelled as exc:
        partial = clean_model_text(exc.partial or "")
        meta["cancelled"] = True
        if partial:
            add_message(session_id, "user", text)
            add_message(
                session_id,
                "assistant",
                partial,
                meta={"model": DEFAULT_OPENAI_MODEL, "cancelled": True},
            )
            bal = snapshot(bill_uid)
            meta.update(
                {
                    "model": DEFAULT_OPENAI_MODEL,
                    "cost": 0.1,
                    "tokens_left": bal.get("tokens"),
                    "session_id": session_id,
                    "partial": True,
                }
            )
            return partial, None, meta
        refund_tokens(bill_uid, "ai_text")
        return None, "Зупинено.", meta
    except Exception as exc:
        refund_tokens(bill_uid, "ai_text")
        return None, f"Не вдалося отримати відповідь: {exc}"[:180], meta

    if not answer or answer == "Помилка API":
        refund_tokens(bill_uid, "ai_text")
        return None, "Модель повернула порожню відповідь.", meta

    add_message(session_id, "user", text)
    add_message(session_id, "assistant", answer, meta={"model": DEFAULT_OPENAI_MODEL})

    if count_messages(session_id) <= 2 and (session.get("title") in ("Новий чат", None) or session.get("mode") == "chat"):
        touch_session(session_id, title=title_from_user_text(text))

    bal = snapshot(bill_uid)
    meta = {
        "model": DEFAULT_OPENAI_MODEL,
        "cost": 0.1,
        "tokens_left": bal.get("tokens"),
        "session_id": session_id,
    }
    return answer, None, meta


async def one_shot_improve(
    user_id: int,
    source_text: str,
    *,
    source_html: str | None = None,
) -> tuple[str | None, str | None]:
    """Approve / quick improve: 0.1 token, no session persistence required."""
    plain = (source_text or "").strip()
    src_html = (source_html or "").strip()
    if not plain and not src_html:
        return None, "Немає тексту для покращення."
    token_err = spend_tokens(user_id, "ai_text")
    if token_err:
        return None, token_err
    preserve_html = text_looks_like_telegram_html(src_html)
    user_payload = (src_html if preserve_html else plain)[:7000]
    html_hint = ""
    if preserve_html:
        html_hint = (
            "\n\nУ тексті користувача є Telegram HTML (<b>, <a href>, <tg-emoji>). "
            "Збережи розмітку й посилання; поверни лише оновлений текст."
        )
    system = f"{SKYPOST_SYSTEM}\n\n{SCENARIOS['improve']['system']}{html_hint}"
    try:
        answer = await _chat_completion(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user_payload},
            ]
        )
    except Exception as exc:
        refund_tokens(user_id, "ai_text")
        return None, f"AI помилка: {exc}"[:160]
    if not answer:
        refund_tokens(user_id, "ai_text")
        return None, "Порожня відповідь моделі."
    return answer, None
