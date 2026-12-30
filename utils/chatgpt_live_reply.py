"""Live Telegram streaming UI for AI chat turns."""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any

from aiogram import Bot
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, Message

from keyboards.client_keyboards.chatgpt_keyboards import (
    get_assistant_actions_keyboard,
    get_assistant_stop_keyboard,
)
from utils.chatgpt_service import format_assistant_html
from utils.ui_emoji import E

logger = logging.getLogger(__name__)

_TG_MAX = 3900
_CURSOR = "▍"

# user_id -> Event used by stop button
_active_cancel: dict[int, asyncio.Event] = {}


def get_cancel_event(user_id: int) -> asyncio.Event:
    ev = asyncio.Event()
    _active_cancel[user_id] = ev
    return ev


def clear_cancel_event(user_id: int, event: asyncio.Event | None = None) -> None:
    cur = _active_cancel.get(user_id)
    if event is None or cur is event:
        _active_cancel.pop(user_id, None)


def request_cancel(user_id: int) -> bool:
    ev = _active_cancel.get(user_id)
    if not ev:
        return False
    ev.set()
    return True


def _clip(text: str, limit: int = _TG_MAX) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


async def _typing_loop(bot: Bot, chat_id: int, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=4.0)
        except asyncio.TimeoutError:
            continue


class LiveAssistantReply:
    """One placeholder message that grows as the model streams."""

    def __init__(
        self,
        bot: Bot,
        *,
        chat_id: int,
        message_id: int,
        session_id: int,
        show_apply: bool = False,
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.message_id = message_id
        self.session_id = session_id
        self.show_apply = show_apply
        self._last_html = ""
        self._mode = "status"  # status | partial | done
        self._lock = asyncio.Lock()

    @classmethod
    async def start(
        cls,
        anchor: Message,
        *,
        session_id: int,
        show_apply: bool = False,
        reply_to: Message | None = None,
    ) -> LiveAssistantReply:
        target = reply_to or anchor
        msg = await anchor.answer(
            f"{E.spark} <i>Пишу…</i> {_CURSOR}",
            parse_mode="HTML",
            reply_to_message_id=target.message_id,
            reply_markup=get_assistant_stop_keyboard(),
            allow_sending_without_reply=True,
        )
        return cls(
            anchor.bot,
            chat_id=msg.chat.id,
            message_id=msg.message_id,
            session_id=session_id,
            show_apply=show_apply,
        )

    async def _edit(
        self,
        text: str,
        *,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        clipped = _clip(text)
        if clipped == self._last_html and reply_markup is None:
            return
        try:
            await self.bot.edit_message_text(
                chat_id=self.chat_id,
                message_id=self.message_id,
                text=clipped,
                parse_mode="HTML",
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
            self._last_html = clipped
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                logger.debug("live reply edit failed: %s", exc)
        except Exception:
            logger.debug("live reply edit failed", exc_info=True)

    async def set_status(self, label: str) -> None:
        async with self._lock:
            self._mode = "status"
            await self._edit(
                f"{E.spark} <i>{html.escape(label)}</i> {_CURSOR}",
                reply_markup=get_assistant_stop_keyboard(),
            )

    async def set_partial(self, raw: str) -> None:
        body = format_assistant_html(raw)
        if not body:
            return
        async with self._lock:
            self._mode = "partial"
            await self._edit(
                f"{body}{_CURSOR}",
                reply_markup=get_assistant_stop_keyboard(),
            )

    def _footer(self, meta: dict[str, Any], *, cancelled: bool = False) -> str:
        cost = meta.get("cost", 0.1)
        left = meta.get("tokens_left")
        bits = [f"−{cost:g} ток."]
        if left is not None:
            bits.append(f"баланс {float(left):g}")
        model = meta.get("model")
        if model:
            bits.append(html.escape(str(model)))
        if cancelled or meta.get("partial") or meta.get("cancelled"):
            bits.append("зупинено")
        return "\n\n<i>" + " · ".join(bits) + "</i>"

    async def finish(self, answer: str, meta: dict[str, Any]) -> None:
        cancelled = bool(meta.get("cancelled") or meta.get("partial"))
        body = format_assistant_html(answer)
        cont = "\n\n<i>Можете писати далі — діалог триває.</i>"
        text = body + self._footer(meta, cancelled=cancelled) + cont
        if cancelled and not body:
            text = (
                f"{E.warn} <b>Зупинено</b>"
                + self._footer(meta, cancelled=True)
                + cont
            )
        kb = get_assistant_actions_keyboard(
            self.session_id, show_apply_pending=self.show_apply
        )
        async with self._lock:
            self._mode = "done"
            await self._edit(text, reply_markup=kb)

    async def fail(self, err: str) -> None:
        async with self._lock:
            self._mode = "done"
            await self._edit(
                f"❌ {html.escape(err)}",
                reply_markup=None,
            )


async def run_live_chat_turn(
    *,
    anchor: Message,
    user_id: int,
    session_id: int,
    user_text: str,
    show_apply: bool = False,
    reply_to: Message | None = None,
    billing_user_id: int | None = None,
) -> tuple[str | None, str | None, dict[str, Any]]:
    """Send a live streamed assistant reply. Returns same tuple as send_chat_turn."""
    from utils.chatgpt_service import send_chat_turn

    # New turn supersedes any in-flight generation for this user
    request_cancel(user_id)
    clear_cancel_event(user_id)

    live = await LiveAssistantReply.start(
        anchor,
        session_id=session_id,
        show_apply=show_apply,
        reply_to=reply_to,
    )
    cancel_event = get_cancel_event(user_id)
    typing_stop = asyncio.Event()
    typing_task = asyncio.create_task(
        _typing_loop(anchor.bot, live.chat_id, typing_stop)
    )

    async def on_status(label: str) -> None:
        await live.set_status(label)

    async def on_partial(text: str) -> None:
        await live.set_partial(text)

    try:
        answer, err, meta = await send_chat_turn(
            user_id,
            session_id,
            user_text,
            on_status=on_status,
            on_partial=on_partial,
            cancel_event=cancel_event,
            billing_user_id=billing_user_id,
        )
    finally:
        typing_stop.set()
        typing_task.cancel()
        clear_cancel_event(user_id, cancel_event)
        try:
            await typing_task
        except asyncio.CancelledError:
            pass

    if err:
        await live.fail(err)
        return None, err, meta
    await live.finish(answer or "", meta)
    return answer, None, meta
