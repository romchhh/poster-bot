"""Copy/mirror: RSS (news_pool) + Threads — окремі чати апруву на папку."""

from __future__ import annotations

import html
import logging
import re

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.types import ChatShared, InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove
from texts.buttons import Copy as CopyBtn

from database_functions.copy_mirror_db import SCOPE_CHANNEL, SCOPE_FOLDER
from database_functions.copy_mirror_feeds_db import (
    RSS_DEFAULT_SETTINGS,
    THREADS_DEFAULT_SETTINGS,
    activate_scope_rss,
    activate_scope_threads,
    cycle_rss_setting,
    cycle_threads_setting,
    deactivate_scope_rss,
    deactivate_scope_threads,
    get_scope_rss,
    get_scope_threads,
    set_scope_rss_chat,
    set_scope_threads_chat,
    update_scope_threads_settings,
    upsert_scope_rss,
    upsert_scope_threads,
)
from keyboards.client_keyboards.client_keyboards import get_start_keyboard
from keyboards.client_keyboards.copy_mirror_keyboards import (
    COPY_RSS_CHAT_REQUEST_ID,
    COPY_THREADS_CHAT_REQUEST_ID,
    get_copy_manage_keyboard,
    get_copy_rss_chat_reply_keyboard,
    get_copy_threads_chat_reply_keyboard,
    get_rss_filters_keyboard,
    get_rss_sources_keyboard,
    get_threads_filters_keyboard,
    get_threads_settings_keyboard,
)
from states.client_states import CopySetup
from texts import Settings
from utils.copy_utils.copy_mirror_format import format_manage_html
from utils.copy_utils.copy_news_pool_poll import ensure_rss_subscriber
from utils.copy_utils.copy_threads_poll import threads_runtime_status, threads_session_ready
from utils.safe_telegram import safe_edit_text
from utils.ui_emoji import E

logger = logging.getLogger(__name__)
router = Router()

_SPLIT_RE = re.compile(r"[,;\n]+")


def _is_scope_id(raw: str) -> bool:
    """Telegram channel scope ids are negative; folders are positive."""
    if not raw:
        return False
    if raw[0] == "-":
        return raw[1:].isdigit()
    return raw.isdigit()


def _feed_uid(actor_id: int, scope_type: str, scope_id: int) -> int | None:
    from utils.folder_access import scope_data_user_id

    uid = scope_data_user_id(int(actor_id), str(scope_type), int(scope_id))
    return int(uid) if uid is not None else None


async def _deny_feed_cb(callback: types.CallbackQuery) -> None:
    await callback.answer("❌ Немає доступу", show_alert=True)


def _parse_st_sid(data: str, prefix: str) -> tuple[str, int] | None:
    raw = data.removeprefix(prefix)
    parts = raw.split("_", 1)
    if len(parts) != 2:
        return None
    st, sid = parts[0], parts[1]
    if st not in ("f", "c") or not _is_scope_id(sid):
        return None
    return (SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL), int(sid)


def _catalog_sources() -> list[dict]:
    try:
        from news_pool.sources import SOURCES

        return [
            {
                "id": s.id,
                "name": s.name,
                "group": s.group,
                "note": s.note or "",
            }
            for s in SOURCES
            if s.enabled
        ]
    except Exception:
        return []


def _rss_conf(info: dict | None) -> dict:
    return {**RSS_DEFAULT_SETTINGS, **((info or {}).get("settings") or {})}


def _thr_conf(info: dict | None) -> dict:
    return {**THREADS_DEFAULT_SETTINGS, **((info or {}).get("settings") or {})}


def _rss_screen_text(user_id: int, scope_type: str, scope_id: int, selected: list[str]) -> str:
    info = get_scope_rss(user_id, scope_type, scope_id)
    catalog = {s["id"]: s for s in _catalog_sources()}
    if selected:
        names = [catalog.get(sid, {}).get("name") or sid for sid in selected[:8]]
        more = f" +{len(selected) - 8}" if len(selected) > 8 else ""
        src_line = f"\n✅ <b>Джерела ({len(selected)}):</b> {html.escape(', '.join(names))}{more}"
    else:
        src_line = "\n❌ <b>Джерела не обрані</b>"

    if info and info.get("news_chat_id"):
        title = html.escape(info.get("news_chat_title") or "чат")
        chat_line = f"\n{E.chat} <b>Чат:</b> {title}"
    else:
        chat_line = f"\n{E.warn} <b>Чат для новин не заданий</b>"

    status = "✅ увімкнено" if info and info.get("active") else "вимкнено"
    return (
        f"{E.news} <b>RSS / сайти</b> · {status}"
        f"{src_line}{chat_line}\n\n"
        "Оберіть джерела → чат → увімкніть. Фільтри — у «⚙️».\n"
        "<i>«▶️ Зараз» підтягне свіжі одразу.</i>"
    )


def _rss_filters_text(user_id: int, scope_type: str, scope_id: int) -> str:
    conf = _rss_conf(get_scope_rss(user_id, scope_type, scope_id))
    return (
        f"{E.settings} <b>Фільтри RSS</b>\n\n"
        f"За раз: <b>{conf.get('max_per_poll', 5)}</b> · "
        f"старт: <b>{conf.get('seed_on_enable', 3)}</b> · "
        f"мін.текст: <b>{conf.get('min_body_chars', 0)}</b>\n"
        f"Світ→UA: <b>{'так' if conf.get('ukraine_only_world') else 'ні'}</b> · "
        f"анонси: <b>{'так' if conf.get('include_partial') else 'ні'}</b> · "
        f"лише фото: <b>{'так' if conf.get('require_image') else 'ні'}</b>\n\n"
        "<i>Натискайте, щоб перемикати значення.</i>"
    )


def _threads_screen_text(user_id: int, scope_type: str, scope_id: int) -> str:
    info = get_scope_threads(user_id, scope_type, scope_id)
    conf = _thr_conf(info)
    kws = (info or {}).get("keywords") or []
    topics = (info or {}).get("topics") or []
    profiles = (info or {}).get("profiles") or []
    stops = conf.get("stop_words") or []

    def _line(label: str, items: list[str]) -> str:
        if not items:
            return f"\n❌ <b>{label}:</b> —"
        shown = ", ".join(items[:8])
        more = f" +{len(items) - 8}" if len(items) > 8 else ""
        return f"\n✅ <b>{label} ({len(items)}):</b> {html.escape(shown)}{more}"

    if info and info.get("news_chat_id"):
        title = html.escape(info.get("news_chat_title") or "чат")
        chat_line = f"\n{E.chat} <b>Чат:</b> {title}"
    else:
        chat_line = f"\n{E.warn} <b>Чат для Threads не заданий</b>"

    status = "✅ увімкнено" if info and info.get("active") else "вимкнено"
    runtime = threads_runtime_status()
    runtime_mark = "✅" if runtime == "готово" else "⚠️"
    return (
        f"🧵 <b>Threads</b> · {status} · {runtime_mark} {html.escape(runtime)}"
        f"{_line('Ключі', kws)}"
        f"{_line('Теми', topics)}"
        f"{_line('Профілі', profiles)}"
        f"{_line('Стоп-слова', [str(x) for x in stops])}"
        f"{chat_line}\n\n"
        "Джерела → чат → увімкніть. Фільтри — у «⚙️».\n"
        "<i>«▶️ Зараз» збере пости одразу.</i>"
    )


def _threads_filters_text(user_id: int, scope_type: str, scope_id: int) -> str:
    conf = _thr_conf(get_scope_threads(user_id, scope_type, scope_id))
    age = conf.get("max_age_hours", 48)
    age_s = "∞" if not age else f"{age}г"
    return (
        f"{E.settings} <b>Фільтри Threads</b>\n\n"
        f"Вік: <b>{age_s}</b> · мін.симв: <b>{conf.get('min_length', 40)}</b> · "
        f"лайки: <b>≥{conf.get('min_likes', 0)}</b>\n"
        f"За раз: <b>{conf.get('max_per_poll', 5)}</b> · збір: <b>{conf.get('collect_limit', 15)}</b>\n"
        f"без reply: <b>{'так' if conf.get('skip_replies') else 'ні'}</b> · "
        f"медіа: <b>{'так' if conf.get('require_media') else 'ні'}</b> · "
        f"verified: <b>{'так' if conf.get('verified_only') else 'ні'}</b>\n\n"
        "<i>Натискайте, щоб перемикати значення.</i>"
    )


async def _show_rss_screen(
    callback: types.CallbackQuery,
    state: FSMContext,
    scope_type: str,
    scope_id: int,
    selected: list[str] | None = None,
) -> None:
    uid = _feed_uid(callback.from_user.id, scope_type, scope_id)
    if uid is None:
        await _deny_feed_cb(callback)
        return
    info = get_scope_rss(uid, scope_type, scope_id)
    sources = (
        list(selected)
        if selected is not None
        else (info["selected_sources"] if info else [])
    )
    await state.set_state(CopySetup.rss_sources)
    await state.update_data(
        rss_scope_type=scope_type,
        rss_scope_id=scope_id,
        selected_rss_sources=sources,
        rss_ui="main",
    )
    await safe_edit_text(
        callback.message,
        text=_rss_screen_text(uid, scope_type, scope_id, sources),
        parse_mode="HTML",
        reply_markup=get_rss_sources_keyboard(
            scope_type,
            scope_id,
            sources,
            catalog=_catalog_sources(),
            rss_active=bool(info and info.get("active")),
            settings=_rss_conf(info),
        ),
    )


async def _show_rss_filters(
    callback: types.CallbackQuery,
    state: FSMContext,
    scope_type: str,
    scope_id: int,
) -> None:
    uid = _feed_uid(callback.from_user.id, scope_type, scope_id)
    if uid is None:
        await _deny_feed_cb(callback)
        return
    info = get_scope_rss(uid, scope_type, scope_id)
    await state.update_data(
        rss_scope_type=scope_type,
        rss_scope_id=scope_id,
        rss_ui="filters",
    )
    await safe_edit_text(
        callback.message,
        text=_rss_filters_text(uid, scope_type, scope_id),
        parse_mode="HTML",
        reply_markup=get_rss_filters_keyboard(
            scope_type, scope_id, settings=_rss_conf(info)
        ),
    )


async def _show_threads_screen(
    callback: types.CallbackQuery,
    state: FSMContext,
    scope_type: str,
    scope_id: int,
) -> None:
    uid = _feed_uid(callback.from_user.id, scope_type, scope_id)
    if uid is None:
        await _deny_feed_cb(callback)
        return
    info = get_scope_threads(uid, scope_type, scope_id)
    await state.set_state(CopySetup.threads_config)
    await state.update_data(
        threads_scope_type=scope_type,
        threads_scope_id=scope_id,
        threads_ui="main",
    )
    await safe_edit_text(
        callback.message,
        text=_threads_screen_text(uid, scope_type, scope_id),
        parse_mode="HTML",
        reply_markup=get_threads_settings_keyboard(
            scope_type,
            scope_id,
            threads_active=bool(info and info.get("active")),
            settings=_thr_conf(info),
        ),
    )


async def _show_threads_filters(
    callback: types.CallbackQuery,
    state: FSMContext,
    scope_type: str,
    scope_id: int,
) -> None:
    uid = _feed_uid(callback.from_user.id, scope_type, scope_id)
    if uid is None:
        await _deny_feed_cb(callback)
        return
    info = get_scope_threads(uid, scope_type, scope_id)
    await state.update_data(
        threads_scope_type=scope_type,
        threads_scope_id=scope_id,
        threads_ui="filters",
    )
    await safe_edit_text(
        callback.message,
        text=_threads_filters_text(uid, scope_type, scope_id),
        parse_mode="HTML",
        reply_markup=get_threads_filters_keyboard(
            scope_type, scope_id, settings=_thr_conf(info)
        ),
    )


async def _back_to_manage(
    callback: types.CallbackQuery, state: FSMContext, scope_type: str, scope_id: int
) -> None:
    user_id = _feed_uid(callback.from_user.id, scope_type, scope_id)
    if user_id is None:
        await _deny_feed_cb(callback)
        return
    data = await state.get_data()
    back_callback = data.get("copy_manage_back") or "cpy_back_scopes"
    if not isinstance(back_callback, str) or not back_callback.strip():
        back_callback = "cpy_back_scopes"
    await state.update_data(
        copy_scope_type=scope_type,
        copy_scope_id=scope_id,
        copy_manage_back=back_callback,
    )
    await state.set_state(CopySetup.managing)
    await callback.message.edit_text(
        format_manage_html(user_id, scope_type, scope_id),
        parse_mode="HTML",
        disable_web_page_preview=True,
        reply_markup=get_copy_manage_keyboard(
            scope_type,
            scope_id,
            user_id=user_id,
            back_callback=back_callback,
        ),
    )


# ── RSS open / toggle ─────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^cpy_rss_[fc]_-?\d+$"))
async def open_rss_settings(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_rss_")
    if not parsed:
        await callback.answer()
        return
    if _feed_uid(callback.from_user.id, parsed[0], parsed[1]) is None:
        await _deny_feed_cb(callback)
        return
    await callback.answer()
    await _show_rss_screen(callback, state, parsed[0], parsed[1])


@router.callback_query(F.data.startswith("cpy_rss_noop_"))
async def rss_noop(callback: types.CallbackQuery):
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_rss_src_"))
async def rss_toggle_source(callback: types.CallbackQuery, state: FSMContext):
    # cpy_rss_src_{f|c}_{sid}_{source_id}
    raw = callback.data.removeprefix("cpy_rss_src_")
    parts = raw.split("_", 2)
    if len(parts) != 3 or parts[0] not in ("f", "c") or not _is_scope_id(parts[1]):
        await callback.answer()
        return
    await callback.answer()
    scope_type = SCOPE_FOLDER if parts[0] == "f" else SCOPE_CHANNEL
    scope_id = int(parts[1])
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    source_id = parts[2].strip()
    data = await state.get_data()
    selected = set(data.get("selected_rss_sources") or [])
    if source_id in selected:
        selected.discard(source_id)
    else:
        selected.add(source_id)
    sources = sorted(selected)
    info = get_scope_rss(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    if info and info.get("active") and sources:
        status = "active"
    elif info and info.get("active") and not sources:
        status = "inactive"
    else:
        status = (info.get("status") if info else None) or "inactive"
    upsert_scope_rss(
        _feed_uid(callback.from_user.id, scope_type, scope_id),
        scope_type,
        scope_id,
        selected_sources=sources,
        status=status,
    )
    await _show_rss_screen(callback, state, scope_type, scope_id, sources)


@router.callback_query(F.data.startswith("cpy_rss_save_"))
async def rss_save_sources(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_rss_save_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    data = await state.get_data()
    sources = list(data.get("selected_rss_sources") or [])
    info = get_scope_rss(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    status = (
        "active"
        if info and info.get("active") and sources
        else (info["status"] if info else "inactive")
    )
    if status == "active" and not sources:
        status = "inactive"
    upsert_scope_rss(
        _feed_uid(callback.from_user.id, scope_type, scope_id),
        scope_type,
        scope_id,
        selected_sources=sources,
        status=status,
    )
    await _show_rss_screen(callback, state, scope_type, scope_id, sources)
    await callback.answer("Джерела збережено")


@router.callback_query(F.data.startswith("cpy_rss_on_"))
async def rss_enable(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_rss_on_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    data = await state.get_data()
    sources = list(data.get("selected_rss_sources") or [])
    err = activate_scope_rss(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id, sources)
    if err:
        await callback.answer(err, show_alert=True)
        return
    info = get_scope_rss(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    try:
        await ensure_rss_subscriber(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    except Exception:
        logger.exception("ensure_rss_subscriber failed")
    seeded = 0
    seed_err = None
    if info and info.get("news_chat_id"):
        try:
            from utils.copy_utils.copy_news_pool_poll import seed_rss_scope_recent

            seeded = await seed_rss_scope_recent(
                callback.bot,
                user_id=_feed_uid(callback.from_user.id, scope_type, scope_id),
                scope_type=scope_type,
                scope_id=scope_id,
                news_chat_id=int(info["news_chat_id"]),
                selected_sources=sources,
                limit=int(_rss_conf(info).get("seed_on_enable", 3)),
            )
        except Exception as e:
            seed_err = str(e)[:80]
            logger.exception("RSS seed failed")
    await _show_rss_screen(callback, state, scope_type, scope_id, sources)
    if seeded:
        await callback.answer(f"RSS увімкнено · надіслано {seeded}")
    elif seed_err:
        await callback.answer(
            f"Увімкнено, але старт не вдався: {seed_err}", show_alert=True
        )
    else:
        await callback.answer("RSS увімкнено")


@router.callback_query(F.data.startswith("cpy_rss_off_"))
async def rss_disable(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_rss_off_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    deactivate_scope_rss(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    data = await state.get_data()
    sources = list(data.get("selected_rss_sources") or [])
    await _show_rss_screen(callback, state, scope_type, scope_id, sources)
    await callback.answer("RSS вимкнено")


@router.callback_query(F.data.startswith("cpy_rss_chat_"))
async def rss_set_chat_start(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_rss_chat_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    await state.set_state(CopySetup.waiting_for_rss_chat)
    await state.update_data(rss_scope_type=scope_type, rss_scope_id=scope_id)
    await callback.message.answer(
        f"{E.news} <b>Чат для RSS-новин</b>\n\n"
        "1. Додайте бота адміном у групу.\n"
        "2. Натисніть «Оберіть чат для RSS».\n\n"
        "Сюди падатимуть новини з сайтів на апрув — <b>окремо</b> від Threads і донорів.",
        parse_mode="HTML",
        reply_markup=get_copy_rss_chat_reply_keyboard(),
    )
    await callback.answer()


@router.message(CopySetup.waiting_for_rss_chat, F.chat_shared)
async def rss_chat_shared(message: types.Message, state: FSMContext):
    shared: ChatShared | None = message.chat_shared
    if not shared or int(shared.request_id) != COPY_RSS_CHAT_REQUEST_ID:
        return
    data = await state.get_data()
    scope_type = data.get("rss_scope_type")
    scope_id = data.get("rss_scope_id")
    if not scope_type or scope_id is None:
        await message.answer("Сесію втрачено. Відкрийте «Копіювання» знову.")
        await state.clear()
        return
    if _feed_uid(message.from_user.id, str(scope_type), int(scope_id)) is None:
        await message.answer("❌ Немає доступу.")
        await state.clear()
        return

    chat_id = int(shared.chat_id)
    title = None
    try:
        chat = await message.bot.get_chat(chat_id)
        title = getattr(chat, "title", None) or str(chat_id)
        member = await message.bot.get_chat_member(chat_id, message.bot.id)
        if getattr(member, "status", None) not in ("administrator", "creator"):
            await message.answer(
                "❌ Додайте бота <b>адміністратором</b> у цю групу.",
                parse_mode="HTML",
                reply_markup=get_copy_rss_chat_reply_keyboard(),
            )
            return
    except Exception:
        await message.answer(
            "❌ Не вдалося перевірити чат. Переконайтесь, що бот у групі.",
            reply_markup=get_copy_rss_chat_reply_keyboard(),
        )
        return

    set_scope_rss_chat(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id), chat_id, title)
    await state.set_state(CopySetup.rss_sources)
    info = get_scope_rss(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id))
    sources = info["selected_sources"] if info else list(data.get("selected_rss_sources") or [])
    await state.update_data(selected_rss_sources=sources)
    strip = await message.answer("·", reply_markup=ReplyKeyboardRemove())
    try:
        await strip.delete()
    except Exception:
        pass
    await message.answer(
        _rss_screen_text(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id), sources),
        parse_mode="HTML",
        reply_markup=get_rss_sources_keyboard(
            scope_type,
            int(scope_id),
            sources,
            catalog=_catalog_sources(),
            rss_active=bool(info and info.get("active")),
            settings=_rss_conf(info),
        ),
    )
    restore = await message.answer("·", reply_markup=get_start_keyboard(message.from_user.id))
    try:
        await restore.delete()
    except Exception:
        pass


@router.callback_query(F.data.startswith("cpy_rss_back_"))
async def rss_back(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_rss_back_")
    if not parsed:
        await callback.answer()
        return
    await _back_to_manage(callback, state, parsed[0], parsed[1])
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_rss_grp_"))
async def rss_group_select(callback: types.CallbackQuery, state: FSMContext):
    # cpy_rss_grp_{ua|world|clear}_{f|c}_{sid}
    raw = callback.data.removeprefix("cpy_rss_grp_")
    parts = raw.split("_", 2)
    if len(parts) != 3 or parts[1] not in ("f", "c") or not _is_scope_id(parts[2]):
        await callback.answer()
        return
    mode, st, sid = parts[0], parts[1], parts[2]
    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    scope_id = int(sid)
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    catalog = _catalog_sources()
    if mode == "ua":
        sources = sorted(s["id"] for s in catalog if s.get("group") != "world")
    elif mode == "world":
        sources = sorted(s["id"] for s in catalog if s.get("group") == "world")
    else:
        sources = []
    info = get_scope_rss(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    status = "active" if info and info.get("active") and sources else (
        "inactive" if info and info.get("active") and not sources else ((info or {}).get("status") or "inactive")
    )
    upsert_scope_rss(
        _feed_uid(callback.from_user.id, scope_type, scope_id),
        scope_type,
        scope_id,
        selected_sources=sources,
        status=status,
    )
    await _show_rss_screen(callback, state, scope_type, scope_id, sources)
    await callback.answer(f"Обрано: {len(sources)}")


@router.callback_query(F.data.startswith("cpy_rss_filt_"))
async def rss_open_filters(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_rss_filt_")
    if not parsed:
        await callback.answer()
        return
    await _show_rss_filters(callback, state, parsed[0], parsed[1])
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_rss_opt_"))
async def rss_cycle_opt(callback: types.CallbackQuery, state: FSMContext):
    # cpy_rss_opt_{key}_{f|c}_{sid}
    raw = callback.data.removeprefix("cpy_rss_opt_")
    parts = raw.rsplit("_", 2)
    if len(parts) != 3 or parts[1] not in ("f", "c") or not _is_scope_id(parts[2]):
        await callback.answer()
        return
    key, st, sid = parts[0], parts[1], parts[2]
    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    scope_id = int(sid)
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    await callback.answer("Оновлено")
    cycle_rss_setting(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id, key)
    data = await state.get_data()
    if data.get("rss_ui") == "filters":
        await _show_rss_filters(callback, state, scope_type, scope_id)
    else:
        sources = list(data.get("selected_rss_sources") or [])
        await _show_rss_screen(callback, state, scope_type, scope_id, sources)


@router.callback_query(F.data.startswith("cpy_rss_now_"))
async def rss_fetch_now(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_rss_now_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    info = get_scope_rss(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    if not info or not info.get("news_chat_id"):
        await callback.answer("Спочатку оберіть чат для RSS", show_alert=True)
        return
    sources = info.get("selected_sources") or []
    if not sources:
        await callback.answer("Оберіть хоча б одне джерело", show_alert=True)
        return
    await callback.answer("Збираю…")
    try:
        from utils.copy_utils.copy_news_pool_poll import seed_rss_scope_recent

        n = await seed_rss_scope_recent(
            callback.bot,
            user_id=_feed_uid(callback.from_user.id, scope_type, scope_id),
            scope_type=scope_type,
            scope_id=scope_id,
            news_chat_id=int(info["news_chat_id"]),
            selected_sources=sources,
            limit=int(_rss_conf(info).get("max_per_poll", 5)),
        )
        await state.update_data(rss_last_fetch_n=n)
        await _show_rss_screen(callback, state, scope_type, scope_id, sources)
        if n:
            await callback.message.answer(
                f"{E.news} На апрув: <b>{n}</b>",
                parse_mode="HTML",
            )
    except Exception:
        logger.exception("RSS fetch now failed")
        await callback.message.answer("❌ Не вдалося зібрати RSS зараз.")


# ── Threads ───────────────────────────────────────────────────────────────────


@router.callback_query(F.data.regexp(r"^cpy_thr_[fc]_-?\d+$"))
async def open_threads_settings(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_")
    if not parsed:
        await callback.answer()
        return
    if _feed_uid(callback.from_user.id, parsed[0], parsed[1]) is None:
        await _deny_feed_cb(callback)
        return
    await callback.answer()
    # Leaving a text-prompt state (keywords/topics/…) returns here via cancel.
    await state.set_state(CopySetup.threads_config)
    await _show_threads_screen(callback, state, parsed[0], parsed[1])


@router.callback_query(F.data.startswith("cpy_thr_kw_"))
async def threads_ask_keywords(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_kw_")
    if not parsed:
        await callback.answer()
        return
    await callback.answer()
    scope_type, scope_id = parsed
    await state.set_state(CopySetup.waiting_for_threads_keywords)
    await state.update_data(threads_scope_type=scope_type, threads_scope_id=scope_id)
    await callback.message.answer(
        "🧵 Надішліть ключові слова через кому (або <code>-</code> щоб очистити):\n"
        "<i>приклад: Україна, ЗСУ, Київ</i>",
        parse_mode="HTML",
        reply_markup=_threads_prompt_cancel_kb(scope_type, scope_id),
    )


@router.callback_query(F.data.startswith("cpy_thr_tp_"))
async def threads_ask_topics(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_tp_")
    if not parsed:
        await callback.answer()
        return
    await callback.answer()
    scope_type, scope_id = parsed
    await state.set_state(CopySetup.waiting_for_threads_topics)
    await state.update_data(threads_scope_type=scope_type, threads_scope_id=scope_id)
    await callback.message.answer(
        "🧵 Надішліть теми/хештеги через кому (або <code>-</code> щоб очистити):\n"
        "<i>приклад: ukraine, news</i>",
        parse_mode="HTML",
        reply_markup=_threads_prompt_cancel_kb(scope_type, scope_id),
    )


@router.callback_query(F.data.startswith("cpy_thr_pr_"))
async def threads_ask_profiles(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_pr_")
    if not parsed:
        await callback.answer()
        return
    await callback.answer()
    scope_type, scope_id = parsed
    await state.set_state(CopySetup.waiting_for_threads_profiles)
    await state.update_data(threads_scope_type=scope_type, threads_scope_id=scope_id)
    await callback.message.answer(
        "🧵 Надішліть @профілі через кому (або <code>-</code> щоб очистити):\n"
        "<i>приклад: reuters, bbcnews</i>",
        parse_mode="HTML",
        reply_markup=_threads_prompt_cancel_kb(scope_type, scope_id),
    )


def _threads_prompt_cancel_kb(scope_type: str, scope_id: int) -> InlineKeyboardMarkup:
    st = "f" if scope_type == SCOPE_FOLDER else "c"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=CopyBtn.chat_pick_back,
                    callback_data=f"cpy_thr_{st}_{scope_id}",
                )
            ]
        ]
    )


def _parse_list_message(text: str) -> list[str]:
    raw = (text or "").strip()
    if not raw or raw == "-":
        return []
    parts = [p.strip().lstrip("#").lstrip("@") for p in _SPLIT_RE.split(raw)]
    return [p for p in parts if p]


async def _threads_list_saved(
    message: types.Message, state: FSMContext, field: str, items: list[str]
) -> None:
    data = await state.get_data()
    scope_type = data.get("threads_scope_type")
    scope_id = data.get("threads_scope_id")
    if not scope_type or scope_id is None:
        await message.answer("Сесію втрачено.")
        await state.clear()
        return
    if _feed_uid(message.from_user.id, str(scope_type), int(scope_id)) is None:
        await message.answer("❌ Немає доступу.")
        await state.clear()
        return
    kwargs = {field: items}
    upsert_scope_threads(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id), **kwargs)
    await state.set_state(CopySetup.threads_config)
    info = get_scope_threads(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id))
    await message.answer(
        _threads_screen_text(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id)),
        parse_mode="HTML",
        reply_markup=get_threads_settings_keyboard(
            scope_type,
            int(scope_id),
            threads_active=bool(info and info.get("active")),
            settings=_thr_conf(info),
        ),
    )


@router.message(CopySetup.waiting_for_threads_keywords, F.text)
async def threads_save_keywords(message: types.Message, state: FSMContext):
    await _threads_list_saved(
        message, state, "keywords", _parse_list_message(message.text or "")
    )


@router.message(CopySetup.waiting_for_threads_topics, F.text)
async def threads_save_topics(message: types.Message, state: FSMContext):
    await _threads_list_saved(
        message, state, "topics", _parse_list_message(message.text or "")
    )


@router.message(CopySetup.waiting_for_threads_profiles, F.text)
async def threads_save_profiles(message: types.Message, state: FSMContext):
    await _threads_list_saved(
        message, state, "profiles", _parse_list_message(message.text or "")
    )


@router.callback_query(F.data.startswith("cpy_thr_on_"))
async def threads_enable(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_on_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    if not threads_session_ready():
        await callback.answer(
            "Немає сесії Threads. Спочатку виконайте login на сервері.",
            show_alert=True,
        )
        return
    err = activate_scope_threads(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    if err:
        await callback.answer(err, show_alert=True)
        return
    await _show_threads_screen(callback, state, scope_type, scope_id)
    await callback.answer("Threads увімкнено")


@router.callback_query(F.data.startswith("cpy_thr_off_"))
async def threads_disable(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_off_")
    if not parsed:
        await callback.answer()
        return
    if _feed_uid(callback.from_user.id, parsed[0], parsed[1]) is None:
        await _deny_feed_cb(callback)
        return
    deactivate_scope_threads(_feed_uid(callback.from_user.id, parsed[0], parsed[1]), parsed[0], parsed[1])
    await _show_threads_screen(callback, state, parsed[0], parsed[1])
    await callback.answer("Threads вимкнено")


@router.callback_query(F.data.startswith("cpy_thr_chat_"))
async def threads_set_chat_start(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_chat_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    await state.set_state(CopySetup.waiting_for_threads_chat)
    await state.update_data(threads_scope_type=scope_type, threads_scope_id=scope_id)
    await callback.message.answer(
        "🧵 <b>Чат для Threads</b>\n\n"
        "1. Додайте бота адміном у групу.\n"
        "2. Натисніть «Оберіть чат для Threads».\n\n"
        "Сюди падатимуть пости — <b>окремо</b> від RSS і донорів.",
        parse_mode="HTML",
        reply_markup=get_copy_threads_chat_reply_keyboard(),
    )
    await callback.answer()


@router.message(CopySetup.waiting_for_threads_chat, F.chat_shared)
async def threads_chat_shared(message: types.Message, state: FSMContext):
    shared: ChatShared | None = message.chat_shared
    if not shared or int(shared.request_id) != COPY_THREADS_CHAT_REQUEST_ID:
        return
    data = await state.get_data()
    scope_type = data.get("threads_scope_type")
    scope_id = data.get("threads_scope_id")
    if not scope_type or scope_id is None:
        await message.answer("Сесію втрачено. Відкрийте «Копіювання» знову.")
        await state.clear()
        return
    if _feed_uid(message.from_user.id, str(scope_type), int(scope_id)) is None:
        await message.answer("❌ Немає доступу.")
        await state.clear()
        return

    chat_id = int(shared.chat_id)
    title = None
    try:
        chat = await message.bot.get_chat(chat_id)
        title = getattr(chat, "title", None) or str(chat_id)
        member = await message.bot.get_chat_member(chat_id, message.bot.id)
        if getattr(member, "status", None) not in ("administrator", "creator"):
            await message.answer(
                "❌ Додайте бота <b>адміністратором</b> у цю групу.",
                parse_mode="HTML",
                reply_markup=get_copy_threads_chat_reply_keyboard(),
            )
            return
    except Exception:
        await message.answer(
            "❌ Не вдалося перевірити чат. Переконайтесь, що бот у групі.",
            reply_markup=get_copy_threads_chat_reply_keyboard(),
        )
        return

    set_scope_threads_chat(
        _feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id), chat_id, title
    )
    await state.set_state(CopySetup.threads_config)
    info = get_scope_threads(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id))
    strip = await message.answer("·", reply_markup=ReplyKeyboardRemove())
    try:
        await strip.delete()
    except Exception:
        pass
    await message.answer(
        _threads_screen_text(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id)),
        parse_mode="HTML",
        reply_markup=get_threads_settings_keyboard(
            scope_type,
            int(scope_id),
            threads_active=bool(info and info.get("active")),
            settings=_thr_conf(info),
        ),
    )
    restore = await message.answer("·", reply_markup=get_start_keyboard(message.from_user.id))
    try:
        await restore.delete()
    except Exception:
        pass


@router.callback_query(F.data.startswith("cpy_thr_back_"))
async def threads_back(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_back_")
    if not parsed:
        await callback.answer()
        return
    await _back_to_manage(callback, state, parsed[0], parsed[1])
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_thr_filt_"))
async def threads_open_filters(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_filt_")
    if not parsed:
        await callback.answer()
        return
    await _show_threads_filters(callback, state, parsed[0], parsed[1])
    await callback.answer()


@router.callback_query(F.data.startswith("cpy_thr_opt_"))
async def threads_cycle_opt(callback: types.CallbackQuery, state: FSMContext):
    # cpy_thr_opt_{key}_{f|c}_{sid}
    raw = callback.data.removeprefix("cpy_thr_opt_")
    parts = raw.rsplit("_", 2)
    if len(parts) != 3 or parts[1] not in ("f", "c") or not _is_scope_id(parts[2]):
        await callback.answer()
        return
    key, st, sid = parts[0], parts[1], parts[2]
    scope_type = SCOPE_FOLDER if st == "f" else SCOPE_CHANNEL
    scope_id = int(sid)
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    await callback.answer("Оновлено")
    cycle_threads_setting(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id, key)
    data = await state.get_data()
    if data.get("threads_ui") == "filters":
        await _show_threads_filters(callback, state, scope_type, scope_id)
    else:
        await _show_threads_screen(callback, state, scope_type, scope_id)


@router.callback_query(F.data.startswith("cpy_thr_sw_"))
async def threads_ask_stopwords(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_sw_")
    if not parsed:
        await callback.answer()
        return
    await callback.answer()
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    await state.set_state(CopySetup.waiting_for_threads_stopwords)
    await state.update_data(threads_scope_type=scope_type, threads_scope_id=scope_id)
    await callback.message.answer(
        "🧵 Надішліть стоп-слова через кому (пости з ними пропускаються).\n"
        "Або <code>-</code> щоб очистити.\n"
        "<i>приклад: реклама, розыгрыш, giveaway</i>",
        parse_mode="HTML",
        reply_markup=_threads_prompt_cancel_kb(scope_type, scope_id),
    )


@router.message(CopySetup.waiting_for_threads_stopwords, F.text)
async def threads_save_stopwords(message: types.Message, state: FSMContext):
    data = await state.get_data()
    scope_type = data.get("threads_scope_type")
    scope_id = data.get("threads_scope_id")
    if not scope_type or scope_id is None:
        await message.answer("Сесію втрачено.")
        await state.clear()
        return
    if _feed_uid(message.from_user.id, str(scope_type), int(scope_id)) is None:
        await message.answer("❌ Немає доступу.")
        await state.clear()
        return
    words = _parse_list_message(message.text or "")
    update_scope_threads_settings(
        _feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id), stop_words=words
    )
    await state.set_state(CopySetup.threads_config)
    info = get_scope_threads(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id))
    await message.answer(
        _threads_screen_text(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id)),
        parse_mode="HTML",
        reply_markup=get_threads_settings_keyboard(
            scope_type,
            int(scope_id),
            threads_active=bool(info and info.get("active")),
            settings=_thr_conf(info),
        ),
    )


@router.callback_query(F.data.startswith("cpy_thr_now_"))
async def threads_fetch_now(callback: types.CallbackQuery, state: FSMContext):
    parsed = _parse_st_sid(callback.data, "cpy_thr_now_")
    if not parsed:
        await callback.answer()
        return
    scope_type, scope_id = parsed
    if _feed_uid(callback.from_user.id, scope_type, scope_id) is None:
        await _deny_feed_cb(callback)
        return
    if not threads_session_ready():
        await callback.answer("Немає сесії Threads (login)", show_alert=True)
        return
    info = get_scope_threads(_feed_uid(callback.from_user.id, scope_type, scope_id), scope_type, scope_id)
    if not info or not info.get("news_chat_id"):
        await callback.answer("Спочатку оберіть чат для Threads", show_alert=True)
        return
    if not (info.get("keywords") or info.get("topics") or info.get("profiles")):
        await callback.answer("Додайте ключові слова / теми / профілі", show_alert=True)
        return
    await callback.answer("Збираю…")
    try:
        from utils.copy_utils.copy_threads_poll import fetch_threads_scope_now

        n = await fetch_threads_scope_now(
            callback.bot,
            user_id=_feed_uid(callback.from_user.id, scope_type, scope_id),
            scope_type=scope_type,
            scope_id=scope_id,
        )
        await _show_threads_screen(callback, state, scope_type, scope_id)
        if n:
            await callback.message.answer(
                f"🧵 На апрув: <b>{n}</b>",
                parse_mode="HTML",
            )
    except Exception:
        logger.exception("Threads fetch now failed")
        await callback.message.answer("❌ Не вдалося зібрати Threads зараз.")


@router.message(
    CopySetup.waiting_for_rss_chat,
    F.text.in_([CopyBtn.chat_pick_back, "⬅️ Назад", "Назад"]),
)
async def rss_chat_back(message: types.Message, state: FSMContext):
    data = await state.get_data()
    scope_type = data.get("rss_scope_type")
    scope_id = data.get("rss_scope_id")
    strip = await message.answer("·", reply_markup=ReplyKeyboardRemove())
    try:
        await strip.delete()
    except Exception:
        pass
    if scope_type and scope_id is not None:
        if _feed_uid(message.from_user.id, str(scope_type), int(scope_id)) is None:
            await message.answer("❌ Немає доступу.")
            return
        await state.set_state(CopySetup.rss_sources)
        info = get_scope_rss(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id))
        sources = info["selected_sources"] if info else list(data.get("selected_rss_sources") or [])
        await message.answer(
            _rss_screen_text(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id), sources),
            parse_mode="HTML",
            reply_markup=get_rss_sources_keyboard(
                scope_type,
                int(scope_id),
                sources,
                catalog=_catalog_sources(),
                rss_active=bool(info and info.get("active")),
                settings=_rss_conf(info),
            ),
        )
        restore = await message.answer("·", reply_markup=get_start_keyboard(message.from_user.id))
        try:
            await restore.delete()
        except Exception:
            pass
        return
    await state.clear()
    await message.answer("Скасовано.", reply_markup=get_start_keyboard(message.from_user.id))


@router.message(
    CopySetup.waiting_for_threads_chat,
    F.text.in_([CopyBtn.chat_pick_back, "⬅️ Назад", "Назад"]),
)
async def threads_chat_back(message: types.Message, state: FSMContext):
    data = await state.get_data()
    scope_type = data.get("threads_scope_type")
    scope_id = data.get("threads_scope_id")
    strip = await message.answer("·", reply_markup=ReplyKeyboardRemove())
    try:
        await strip.delete()
    except Exception:
        pass
    if scope_type and scope_id is not None:
        if _feed_uid(message.from_user.id, str(scope_type), int(scope_id)) is None:
            await message.answer("❌ Немає доступу.")
            return
        await state.set_state(CopySetup.threads_config)
        info = get_scope_threads(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id))
        await message.answer(
            _threads_screen_text(_feed_uid(message.from_user.id, scope_type, int(scope_id)), scope_type, int(scope_id)),
            parse_mode="HTML",
            reply_markup=get_threads_settings_keyboard(
                scope_type,
                int(scope_id),
                threads_active=bool(info and info.get("active")),
                settings=_thr_conf(info),
            ),
        )
        restore = await message.answer("·", reply_markup=get_start_keyboard(message.from_user.id))
        try:
            await restore.delete()
        except Exception:
            pass
        return
    await state.clear()
    await message.answer("Скасовано.", reply_markup=get_start_keyboard(message.from_user.id))


@router.message(
    CopySetup.waiting_for_rss_chat,
    F.text.in_([Settings.to_main, "У головне меню", "Головне меню"]),
)
@router.message(
    CopySetup.waiting_for_threads_chat,
    F.text.in_([Settings.to_main, "У головне меню", "Головне меню"]),
)
async def feeds_chat_cancel_to_main(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Скасовано.",
        reply_markup=get_start_keyboard(message.from_user.id),
    )
