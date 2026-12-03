"""AI-асистент / ChatGPT: хаб, сесії, сценарії, бібліотека промптів."""

from __future__ import annotations

import html
import logging

from aiogram import F, Router, types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext

from config import DEFAULT_OPENAI_MODEL
from database_functions.billing_db import denial, snapshot
from database_functions.chatgpt_db import (
    archive_session,
    count_user_prompts,
    delete_user_prompt,
    get_latest_session,
    get_prompt,
    get_session,
    list_builtin_prompts,
    list_messages,
    list_sessions,
    list_user_prompts,
    prompt_limit_for_user,
    save_user_prompt,
    toggle_favorite_prompt,
)
from keyboards.client_keyboards.chatgpt_keyboards import (
    get_assistant_actions_keyboard,
    get_chat_reply_keyboard,
    get_chatgpt_hub_keyboard,
    get_prompt_detail_keyboard,
    get_prompts_keyboard,
    get_scenarios_keyboard,
    get_sessions_keyboard,
)
from keyboards.client_keyboards.client_keyboards import get_start_keyboard
from states.client_states import ChatGPTStates
from texts import ChatGPT, Main, Settings
from texts.messages import chatgpt as cgpt_msg
from utils.chatgpt_service import (
    SCENARIOS,
    format_assistant_html,
    send_chat_turn,
    start_chat_session,
)
from utils.ui_emoji import E

logger = logging.getLogger(__name__)
router = Router()

_SCENARIO_TITLES = {v["title"]: k for k, v in SCENARIOS.items()}


async def _hub_payload(user_id: int) -> tuple[str, types.InlineKeyboardMarkup] | tuple[str, None]:
    reason = denial(user_id, "ai")
    if reason:
        return cgpt_msg.ACCESS_DENIED, None
    info = snapshot(user_id)
    sessions = list_sessions(user_id)
    customs = list_user_prompts(user_id)
    text = cgpt_msg.hub_html(
        plan_title=info.get("title") or "—",
        tokens=float(info.get("tokens") or 0),
        sessions_n=len(sessions),
        prompts_n=len(customs),
        prompt_limit=prompt_limit_for_user(user_id),
        model=DEFAULT_OPENAI_MODEL,
    )
    kb = get_chatgpt_hub_keyboard(has_last=bool(get_latest_session(user_id)))
    return text, kb


async def _enter_chat(
    target: types.Message,
    state: FSMContext,
    session: dict,
    *,
    intro: str | None = None,
) -> None:
    await state.set_state(ChatGPTStates.chatting)
    await state.update_data(
        chatgpt_session_id=int(session["id"]),
        chatgpt_last_user=None,
        chatgpt_last_assistant=None,
        chatgpt_apply_pending_id=None,
    )
    hint = intro
    if not hint and session.get("scenario_key") in SCENARIOS:
        hint = SCENARIOS[session["scenario_key"]]["hint"]
    body = hint or cgpt_msg.CHAT_INTRO
    title = html.escape(session.get("title") or "Чат")
    await target.answer(
        f"{E.spark} <b>{title}</b>\n\n{body}",
        parse_mode="HTML",
        reply_markup=get_chat_reply_keyboard(),
    )


@router.message(F.text == Main.ai_assistant)
async def chatgpt_open(message: types.Message, state: FSMContext):
    await state.set_state(ChatGPTStates.hub)
    text, kb = await _hub_payload(message.from_user.id)
    await message.answer(text, parse_mode="HTML", reply_markup=kb or get_start_keyboard(message.from_user.id))


@router.callback_query(F.data == "cgpt_hub")
async def chatgpt_hub_cb(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(ChatGPTStates.hub)
    text, kb = await _hub_payload(callback.from_user.id)
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception:
        await callback.message.answer(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "cgpt_main")
async def chatgpt_to_main(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.answer(
        "Головне меню:",
        reply_markup=get_start_keyboard(callback.from_user.id),
    )
    await callback.answer()


@router.callback_query(F.data == "cgpt_noop")
async def chatgpt_noop(callback: types.CallbackQuery):
    await callback.answer()


@router.callback_query(F.data == "cgpt_new")
async def chatgpt_new(callback: types.CallbackQuery, state: FSMContext):
    session, err = await start_chat_session(callback.from_user.id)
    if err or not session:
        await callback.answer(err or "Помилка", show_alert=True)
        return
    await callback.answer()
    await _enter_chat(callback.message, state, session)


@router.callback_query(F.data == "cgpt_continue")
async def chatgpt_continue(callback: types.CallbackQuery, state: FSMContext):
    latest = get_latest_session(callback.from_user.id)
    if not latest:
        await callback.answer("Немає чатів", show_alert=True)
        return
    session = get_session(int(latest["id"]), callback.from_user.id)
    if not session:
        await callback.answer("Сесію втрачено", show_alert=True)
        return
    await callback.answer()
    await _enter_chat(
        callback.message,
        state,
        session,
        intro="Продовжуємо попередній діалог. Контекст збережено.",
    )


@router.callback_query(F.data == "cgpt_scen")
async def chatgpt_scenarios_menu(callback: types.CallbackQuery, state: FSMContext):
    if denial(callback.from_user.id, "ai"):
        await callback.answer("AI недоступний", show_alert=True)
        return
    await state.set_state(ChatGPTStates.hub)
    await callback.message.edit_text(
        cgpt_msg.scenario_pick_html(),
        parse_mode="HTML",
        reply_markup=get_scenarios_keyboard(),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cgpt_scen_"))
async def chatgpt_scenario_start(callback: types.CallbackQuery, state: FSMContext):
    key = callback.data.removeprefix("cgpt_scen_")
    if key not in SCENARIOS:
        await callback.answer()
        return
    session, err = await start_chat_session(callback.from_user.id, scenario_key=key)
    if err or not session:
        await callback.answer(err or "Помилка", show_alert=True)
        return
    await callback.answer()
    await _enter_chat(callback.message, state, session)


@router.callback_query(F.data == "cgpt_sessions")
async def chatgpt_sessions(callback: types.CallbackQuery, state: FSMContext):
    if denial(callback.from_user.id, "ai"):
        await callback.answer("AI недоступний", show_alert=True)
        return
    sessions = list_sessions(callback.from_user.id)
    await state.set_state(ChatGPTStates.hub)
    if not sessions:
        text = cgpt_msg.SESSIONS_EMPTY
    else:
        text = cgpt_msg.sessions_html(len(sessions))
    await callback.message.edit_text(
        text,
        parse_mode="HTML",
        reply_markup=get_sessions_keyboard(sessions),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("cgpt_open_"))
async def chatgpt_open_session(callback: types.CallbackQuery, state: FSMContext):
    try:
        sid = int(callback.data.removeprefix("cgpt_open_"))
    except ValueError:
        await callback.answer()
        return
    session = get_session(sid, callback.from_user.id)
    if not session:
        await callback.answer("Немає доступу", show_alert=True)
        return
    await callback.answer()
    await _enter_chat(
        callback.message,
        state,
        session,
        intro="Сесію відкрито. Можете продовжити діалог.",
    )


@router.callback_query(F.data == "cgpt_prompts")
async def chatgpt_prompts(callback: types.CallbackQuery, state: FSMContext):
    if denial(callback.from_user.id, "ai"):
        await callback.answer("AI недоступний", show_alert=True)
        return
    uid = callback.from_user.id
    limit = prompt_limit_for_user(uid)
    used = count_user_prompts(uid)
    builtins = list_builtin_prompts()
    customs = list_user_prompts(uid)
    await state.set_state(ChatGPTStates.hub)
    await callback.message.edit_text(
        cgpt_msg.prompts_hub_html(used=used, limit=limit),
        parse_mode="HTML",
        reply_markup=get_prompts_keyboard(builtins, customs, can_add=limit > 0),
    )
    await callback.answer()


@router.callback_query(F.data.regexp(r"^cgpt_pr_\d+$"))
async def chatgpt_prompt_detail(callback: types.CallbackQuery, state: FSMContext):
    raw = callback.data.removeprefix("cgpt_pr_")
    if not raw.isdigit():
        await callback.answer()
        return
    prompt = get_prompt(int(raw), callback.from_user.id)
    if not prompt:
        await callback.answer("Не знайдено", show_alert=True)
        return
    body = html.escape((prompt["body"] or "")[:1200])
    await callback.message.edit_text(
        f"{E.list} <b>{html.escape(prompt['title'])}</b>\n\n"
        f"<i>{body}</i>\n\n"
        f"{'✨ Пресет' if prompt.get('builtin') else '👤 Ваш промпт'}"
        f" · використано: {prompt.get('uses_count') or 0}",
        parse_mode="HTML",
        reply_markup=get_prompt_detail_keyboard(
            int(prompt["id"]), builtin=bool(prompt.get("builtin"))
        ),
    )
    await callback.answer()


@router.callback_query(F.data == "cgpt_pr_add")
async def chatgpt_prompt_add_start(callback: types.CallbackQuery, state: FSMContext):
    if prompt_limit_for_user(callback.from_user.id) <= 0:
        await callback.answer("Недоступно на вашому тарифі", show_alert=True)
        return
    await state.set_state(ChatGPTStates.waiting_prompt_title)
    await callback.message.answer(
        f"{E.list} <b>Новий промпт</b>\n\nНадішліть <b>назву</b> (до 80 символів):",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(ChatGPTStates.waiting_prompt_title, F.text)
async def chatgpt_prompt_title(message: types.Message, state: FSMContext):
    title = (message.text or "").strip()
    if title in (Settings.to_main, ChatGPT.hub, ChatGPT.end_chat, Main.ai_assistant):
        await state.clear()
        await message.answer("Скасовано.", reply_markup=get_start_keyboard(message.from_user.id))
        return
    if len(title) < 2:
        await message.answer("Занадто коротка назва. Спробуйте ще:")
        return
    await state.update_data(chatgpt_new_prompt_title=title[:80])
    await state.set_state(ChatGPTStates.waiting_prompt_body)
    await message.answer(
        "Тепер надішліть <b>текст системного промпта</b> (інструкцію для моделі):",
        parse_mode="HTML",
    )


@router.message(ChatGPTStates.waiting_prompt_body, F.text)
async def chatgpt_prompt_body(message: types.Message, state: FSMContext):
    body = (message.text or "").strip()
    data = await state.get_data()
    title = data.get("chatgpt_new_prompt_title") or "Промпт"
    pid, err = save_user_prompt(message.from_user.id, title, body)
    if err:
        await message.answer(f"❌ {err}")
        return
    await state.set_state(ChatGPTStates.hub)
    await message.answer(
        f"✅ Промпт збережено (id <code>{pid}</code>).",
        parse_mode="HTML",
        reply_markup=get_start_keyboard(message.from_user.id),
    )
    text, kb = await _hub_payload(message.from_user.id)
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("cgpt_prrun_"))
async def chatgpt_prompt_run(callback: types.CallbackQuery, state: FSMContext):
    try:
        pid = int(callback.data.removeprefix("cgpt_prrun_"))
    except ValueError:
        await callback.answer()
        return
    session, err = await start_chat_session(callback.from_user.id, prompt_id=pid)
    if err or not session:
        await callback.answer(err or "Помилка", show_alert=True)
        return
    await callback.answer()
    await _enter_chat(
        callback.message,
        state,
        session,
        intro="Промпт активовано. Надішліть матеріал або задачу.",
    )


@router.callback_query(F.data.startswith("cgpt_prd_"))
async def chatgpt_prompt_delete(callback: types.CallbackQuery, state: FSMContext):
    try:
        pid = int(callback.data.removeprefix("cgpt_prd_"))
    except ValueError:
        await callback.answer()
        return
    ok = delete_user_prompt(pid, callback.from_user.id)
    await callback.answer("Видалено" if ok else "Не вдалося", show_alert=not ok)
    if ok:
        await chatgpt_prompts(callback, state)


@router.callback_query(F.data.startswith("cgpt_prf_"))
async def chatgpt_prompt_fav(callback: types.CallbackQuery):
    try:
        pid = int(callback.data.removeprefix("cgpt_prf_"))
    except ValueError:
        await callback.answer()
        return
    val = toggle_favorite_prompt(pid, callback.from_user.id)
    if val is None:
        await callback.answer("Лише власні промпти", show_alert=True)
        return
    await callback.answer("В обраному" if val else "Прибрано з обраного")


async def _reply_assistant(
    message: types.Message,
    state: FSMContext,
    session_id: int,
    answer: str,
    meta: dict,
) -> None:
    await state.update_data(chatgpt_last_assistant=answer)
    cost = meta.get("cost", 0.1)
    left = meta.get("tokens_left")
    footer = f"\n\n<i>−{cost:g} ток."
    if left is not None:
        footer += f" · баланс {float(left):g}"
    footer += f" · {html.escape(str(meta.get('model') or ''))}</i>"
    data = await state.get_data()
    show_apply = bool(data.get("chatgpt_apply_pending_id"))
    await message.answer(
        format_assistant_html(answer) + footer,
        parse_mode="HTML",
        reply_markup=get_assistant_actions_keyboard(
            session_id, show_apply_pending=show_apply
        ),
    )


@router.message(ChatGPTStates.chatting, F.text.in_([Settings.to_main, "Головне меню", "У головне меню"]))
async def chatgpt_chat_to_main(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer("Головне меню:", reply_markup=get_start_keyboard(message.from_user.id))


@router.message(ChatGPTStates.chatting, F.text == ChatGPT.end_chat)
async def chatgpt_end_chat(message: types.Message, state: FSMContext):
    data = await state.get_data()
    sid = data.get("chatgpt_session_id")
    if sid:
        archive_session(int(sid), message.from_user.id)
    await state.set_state(ChatGPTStates.hub)
    await message.answer(
        "Чат завершено й прибрано з активних.",
        reply_markup=get_start_keyboard(message.from_user.id),
    )
    text, kb = await _hub_payload(message.from_user.id)
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.message(ChatGPTStates.chatting, F.text == ChatGPT.hub)
async def chatgpt_back_hub(message: types.Message, state: FSMContext):
    await state.set_state(ChatGPTStates.hub)
    await message.answer(
        "Повернулись до AI-меню. Сесію можна продовжити пізніше.",
        reply_markup=get_start_keyboard(message.from_user.id),
    )
    text, kb = await _hub_payload(message.from_user.id)
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.message(ChatGPTStates.chatting, F.text.in_(list(_SCENARIO_TITLES.keys())))
async def chatgpt_switch_scenario(message: types.Message, state: FSMContext):
    key = _SCENARIO_TITLES.get((message.text or "").strip())
    if not key:
        return
    session, err = await start_chat_session(message.from_user.id, scenario_key=key)
    if err or not session:
        await message.answer(err or "Помилка")
        return
    await _enter_chat(message, state, session)


@router.message(ChatGPTStates.chatting, F.text)
async def chatgpt_user_message(message: types.Message, state: FSMContext):
    data = await state.get_data()
    sid = data.get("chatgpt_session_id")
    if not sid:
        await message.answer("Сесію втрачено. Відкрийте AI-асистент знову.")
        await state.clear()
        return
    status = await message.answer(f"{E.spark} Думаю…")
    answer, err, meta = await send_chat_turn(message.from_user.id, int(sid), message.text or "")
    try:
        await status.delete()
    except Exception:
        pass
    if err:
        await message.answer(f"❌ {html.escape(err)}", parse_mode="HTML")
        return
    await state.update_data(chatgpt_last_user=message.text)
    await _reply_assistant(message, state, int(sid), answer or "", meta)


@router.callback_query(F.data.startswith("cgpt_regen_"))
async def chatgpt_regen(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last_user = data.get("chatgpt_last_user")
    sid = data.get("chatgpt_session_id")
    try:
        sid_from_cb = int(callback.data.removeprefix("cgpt_regen_"))
    except ValueError:
        sid_from_cb = None
    if sid_from_cb:
        sid = sid_from_cb
    if not last_user and sid:
        for m in reversed(list_messages(int(sid), limit=12)):
            if m.get("role") == "user" and (m.get("content") or "").strip():
                last_user = m["content"]
                break
    if not last_user or not sid:
        await callback.answer("Немає попереднього запиту", show_alert=True)
        return
    session = get_session(int(sid), callback.from_user.id)
    if not session or session.get("archived"):
        await callback.answer("Сесію завершено. Відкрийте новий чат.", show_alert=True)
        return
    await state.set_state(ChatGPTStates.chatting)
    await state.update_data(chatgpt_session_id=int(sid), chatgpt_last_user=last_user)
    await callback.answer("Генерую…")
    status = await callback.message.answer(f"{E.spark} Ще раз…")
    answer, err, meta = await send_chat_turn(callback.from_user.id, int(sid), str(last_user))
    try:
        await status.delete()
    except Exception:
        pass
    if err:
        await callback.message.answer(f"❌ {html.escape(err)}", parse_mode="HTML")
        return
    await _reply_assistant(callback.message, state, int(sid), answer or "", meta)


@router.callback_query(F.data.startswith("cgpt_save_"))
async def chatgpt_save_reply_as_prompt(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    last = data.get("chatgpt_last_assistant")
    if not last:
        # try last assistant message from session
        try:
            sid = int(callback.data.removeprefix("cgpt_save_"))
        except ValueError:
            sid = data.get("chatgpt_session_id")
        msgs = list_messages(int(sid), limit=6) if sid else []
        for m in reversed(msgs):
            if m.get("role") == "assistant":
                last = m.get("content")
                break
    if not last:
        await callback.answer("Немає відповіді для збереження", show_alert=True)
        return
    await state.set_state(ChatGPTStates.waiting_save_from_reply)
    await state.update_data(chatgpt_save_body=str(last)[:4000])
    await callback.message.answer(
        f"{E.list} Надішліть <b>назву</b> для промпта (інструкція = остання відповідь асистента):\n"
        "<i>Або краще збережіть свій системний промпт через бібліотеку.</i>",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(ChatGPTStates.waiting_save_from_reply, F.text)
async def chatgpt_save_from_reply_title(message: types.Message, state: FSMContext):
    title = (message.text or "").strip()
    data = await state.get_data()
    body = data.get("chatgpt_save_body") or ""
    # Prefer saving as a reusable instruction: wrap assistant text as example-driven prompt
    prompt_body = (
        "Використовуй цей стиль і структуру як орієнтир для наступних відповідей:\n\n"
        f"{body}"
    )
    pid, err = save_user_prompt(message.from_user.id, title, prompt_body)
    if err:
        await message.answer(f"❌ {err}")
        await state.set_state(ChatGPTStates.chatting)
        return
    sid = data.get("chatgpt_session_id")
    await state.set_state(ChatGPTStates.chatting if sid else ChatGPTStates.hub)
    await message.answer(
        f"✅ Збережено в бібліотеку (id <code>{pid}</code>).",
        parse_mode="HTML",
        reply_markup=get_chat_reply_keyboard() if sid else get_start_keyboard(message.from_user.id),
    )


@router.callback_query(F.data.startswith("cgpt_apply_"))
async def chatgpt_apply_to_pending(callback: types.CallbackQuery, state: FSMContext):
    """Вставка останньої відповіді в pending approve (якщо відкрито з апруву)."""
    from database_functions.copy_mirror_db import (
        get_copy_mirror_pending_extras,
        get_copy_mirror_pending_publish,
        merge_copy_mirror_pending_extras,
    )
    from utils.chatgpt_service import mirror_improve_result_to_html
    from utils.copy_utils.mirror_flow import extras_is_news_api

    data = await state.get_data()
    pk = data.get("chatgpt_apply_pending_id")
    text = data.get("chatgpt_last_assistant")
    if not pk or not text:
        await callback.answer("Немає прив’язки до апруву або тексту", show_alert=True)
        return
    row = get_copy_mirror_pending_publish(int(pk))
    if not row or str(row[8]) != "pending":
        await callback.answer("Запис апруву вже недійсний", show_alert=True)
        return
    if int(row[1]) != int(callback.from_user.id):
        await callback.answer("Лише власник копії", show_alert=True)
        return

    extras = get_copy_mirror_pending_extras(int(pk))
    source_html = str(extras.get("_ai_improve_source_html") or "").strip()
    safe_html = mirror_improve_result_to_html(source_html, str(text).strip())
    if extras_is_news_api(extras):
        merge_copy_mirror_pending_extras(int(pk), {"news_text": safe_html, "replaced_text_html": safe_html})
    else:
        merge_copy_mirror_pending_extras(int(pk), {"replaced_text_html": safe_html})

    # Оновити прев’ю в групі якщо можливо
    dest = int(row[7])
    preview_ids = extras.get("preview_message_ids") or []
    photo_mid = extras.get("preview_photo_message_id")
    try:
        if photo_mid:
            await callback.bot.edit_message_caption(
                chat_id=dest,
                message_id=int(photo_mid),
                caption=safe_html[:1024],
                parse_mode="HTML",
            )
        elif preview_ids:
            await callback.bot.edit_message_text(
                chat_id=dest,
                message_id=int(preview_ids[0]),
                text=safe_html,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
    except Exception:
        logger.debug("preview update after chatgpt apply failed", exc_info=True)

    await callback.answer("Текст вставлено в апрув ✓", show_alert=True)
    await callback.message.answer(
        f"{E.ok} Текст оновлено в чаті апруву. Можете повернутись і натиснути «Так, опублікувати»."
    )
