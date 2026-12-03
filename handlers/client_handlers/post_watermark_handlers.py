"""Per-post watermark for create-post and content-plan scheduled posts."""

from __future__ import annotations

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext

from app.runtime import bot
from database_functions.posts_db import (
    get_scheduled_post_by_id,
    merge_scheduled_post_settings,
)
from keyboards.client_keyboards.post_keyboards import get_post_editing_keyboard
from keyboards.client_keyboards.watermark_keyboards import (
    get_post_watermark_settings_keyboard,
)
from states.client_states import PostCreation
from texts.messages import post as post_msg
from utils.post_watermark import (
    get_watermark_override,
    merge_watermark_layout,
    post_has_watermarkable_media,
    preview_source_for_owner,
)
from utils.watermark_utils import create_preview_image

router = Router()


async def _load_post_bundle(
    user_id: int, post_id: int, state: FSMContext
) -> tuple[dict | None, list[int], int]:
    """post_data, channel ids for preview, effective wm post_id (0 = FSM only)."""
    if post_id > 0:
        row = get_scheduled_post_by_id(post_id)
        if not row or row.get("user_id") != user_id:
            return None, [], post_id
        post_data = {
            "media_files": row.get("media_files") or [],
            "media_type": row.get("media_type"),
            "media_file_id": row.get("media_file_id"),
            "settings": row.get("settings") or {},
            "text": row.get("post_text") or "",
        }
        return post_data, [int(row["channel_id"])], post_id
    data = await state.get_data()
    post_data = data.get("post_data") or {}
    channel_ids = [int(x) for x in (data.get("selected_channels") or [])[:1]]
    return post_data, channel_ids, 0


def _layout_for_post(post_data: dict, user_id: int, channel_ids: list[int]) -> dict:
    override = get_watermark_override(post_data.get("settings"))
    if override:
        return merge_watermark_layout(override)
    base = preview_source_for_owner(user_id, channel_ids) if channel_ids else None
    if base:
        return merge_watermark_layout(
            {
                "position": base.get("position"),
                "size_percent": base.get("size_percent"),
                "opacity": base.get("opacity"),
                "indent": base.get("indent", 0),
            }
        )
    return merge_watermark_layout({})


async def _persist_layout(
    post_id: int, layout: dict, state: FSMContext, user_id: int
) -> bool:
    if post_id > 0:
        return merge_scheduled_post_settings(
            post_id, {"watermark_override": layout}
        )
    data = await state.get_data()
    post_data = data.get("post_data") or {}
    settings = dict(post_data.get("settings") or {})
    settings["watermark_override"] = layout
    post_data["settings"] = settings
    await state.update_data(post_data=post_data)
    return True


def _status_text(layout: dict) -> str:
    if layout.get("disabled"):
        status = "❌ Вимкнено лише для цього поста"
    else:
        status = "✅ Активно для цього поста"
    return (
        "💧 <b>Водяний знак для цього поста</b>\n\n"
        f"{status}\n"
        "Налаштування <b>не зберігаються</b> у каналі — лише для публікації цього поста.\n\n"
        f"Позиція: <code>{layout.get('position')}</code>\n"
        f"Розмір: <code>{layout.get('size_percent')}%</code>\n"
        f"Прозорість: <code>{layout.get('opacity')}%</code>\n"
        f"Відступ: <code>{layout.get('indent')}px</code>\n"
        f"Водянка на відео: <code>{'увімкнено' if layout.get('video_enabled') else 'вимкнено'}</code>"
    )


async def _render_post_watermark_ui(
    callback: types.CallbackQuery,
    post_id: int,
    user_id: int,
    state: FSMContext,
):
    post_data, channel_ids, wm_id = await _load_post_bundle(user_id, post_id, state)
    if not post_data:
        await callback.answer("❌ Пост не знайдено")
        return
    if not post_has_watermarkable_media(post_data):
        await callback.answer(
            "❌ Водяний знак доступний для фото, відео або GIF",
            show_alert=True,
        )
        return
    base = preview_source_for_owner(user_id, channel_ids)
    if not base:
        await callback.answer(
            "❌ Для вибраних каналів немає збереженого водяного знаку. "
            "Додайте його в налаштуваннях каналу.",
            show_alert=True,
        )
        return

    layout = _layout_for_post(post_data, user_id, channel_ids)
    preview = create_preview_image(
        base["watermark_data"],
        layout["position"],
        layout["size_percent"],
        layout["opacity"],
        layout["indent"] if layout.get("indent") is not None else 0,
    )
    keyboard = get_post_watermark_settings_keyboard(
        wm_id,
        layout["position"],
        layout["size_percent"],
        layout["opacity"],
        layout.get("indent", 0),
        bool(layout.get("disabled")),
        bool(layout.get("video_enabled")),
    )
    text = _status_text(layout)
    if preview:
        await callback.message.answer_photo(
            photo=types.BufferedInputFile(preview, filename="post_wm_preview.jpg"),
            caption=text,
            parse_mode="HTML",
            reply_markup=keyboard,
        )
        try:
            await callback.message.delete()
        except Exception:
            pass
    else:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=keyboard)


@router.callback_query(F.data == "post_wm_open")
async def post_wm_open_fsm(callback: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    post_id = int(data.get("editing_scheduled_post_id") or 0)
    if not data.get("post_data") and not post_id:
        await callback.answer(
            "Сесію створення поста завершено. Почніть знову.",
            show_alert=True,
        )
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        return
    try:
        await _render_post_watermark_ui(callback, post_id, callback.from_user.id, state)
        await callback.answer()
    except Exception as e:
        print(f"Error in post_wm_open_fsm: {e}")
        await callback.answer("❌ Помилка")


@router.callback_query(F.data.startswith("post_wm_open_"))
async def post_wm_open_callback(callback: types.CallbackQuery, state: FSMContext):
    try:
        post_id = int(callback.data.split("_")[-1])
        await _render_post_watermark_ui(
            callback, post_id, callback.from_user.id, state
        )
        await callback.answer()
    except Exception as e:
        print(f"Error in post_wm_open_callback: {e}")
        await callback.answer("❌ Помилка")


async def _patch_layout(
    callback: types.CallbackQuery,
    post_id: int,
    user_id: int,
    state: FSMContext,
    patch: dict,
):
    post_data, channel_ids, wm_id = await _load_post_bundle(user_id, post_id, state)
    if not post_data:
        await callback.answer("❌ Пост не знайдено")
        return
    current = _layout_for_post(post_data, user_id, channel_ids)
    current.update(patch)
    effective_id = wm_id if wm_id > 0 else post_id
    if not await _persist_layout(effective_id, current, state, user_id):
        await callback.answer("❌ Не вдалося зберегти")
        return
    layout = current
    keyboard = get_post_watermark_settings_keyboard(
        effective_id if effective_id > 0 else 0,
        layout["position"],
        layout["size_percent"],
        layout["opacity"],
        layout.get("indent", 0),
        bool(layout.get("disabled")),
        bool(layout.get("video_enabled")),
    )
    try:
        if callback.message.photo:
            await callback.message.edit_caption(
                caption=_status_text(layout),
                parse_mode="HTML",
                reply_markup=keyboard,
            )
        else:
            await callback.message.edit_text(
                _status_text(layout),
                parse_mode="HTML",
                reply_markup=keyboard,
            )
    except Exception:
        await callback.message.edit_reply_markup(reply_markup=keyboard)
    await callback.answer()


@router.callback_query(F.data.startswith("post_wm_pos_"))
async def post_wm_pos_callback(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    position = parts[3]
    post_id = int(parts[4])
    await _patch_layout(
        callback, post_id, callback.from_user.id, state, {"position": position}
    )


@router.callback_query(F.data.startswith("post_wm_size_"))
async def post_wm_size_callback(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    size = int(parts[3])
    post_id = int(parts[4])
    await _patch_layout(
        callback, post_id, callback.from_user.id, state, {"size_percent": size}
    )


@router.callback_query(F.data.startswith("post_wm_opacity_"))
async def post_wm_opacity_callback(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    opacity = int(parts[3])
    post_id = int(parts[4])
    await _patch_layout(
        callback, post_id, callback.from_user.id, state, {"opacity": opacity}
    )


@router.callback_query(F.data.startswith("post_wm_indent_"))
async def post_wm_indent_callback(callback: types.CallbackQuery, state: FSMContext):
    parts = callback.data.split("_")
    indent = int(parts[3])
    post_id = int(parts[4])
    await _patch_layout(
        callback, post_id, callback.from_user.id, state, {"indent": indent}
    )


@router.callback_query(F.data.startswith("post_wm_vid_"))
async def post_wm_video_toggle_callback(callback: types.CallbackQuery, state: FSMContext):
    post_id = int(callback.data.split("_")[-1])
    post_data, channel_ids, _ = await _load_post_bundle(
        callback.from_user.id, post_id, state
    )
    layout = _layout_for_post(post_data or {}, callback.from_user.id, channel_ids)
    await _patch_layout(
        callback,
        post_id,
        callback.from_user.id,
        state,
        {"video_enabled": not bool(layout.get("video_enabled"))},
    )


@router.callback_query(F.data.startswith("post_wm_toggle_"))
async def post_wm_toggle_callback(callback: types.CallbackQuery, state: FSMContext):
    post_id = int(callback.data.split("_")[-1])
    post_data, channel_ids, _ = await _load_post_bundle(
        callback.from_user.id, post_id, state
    )
    layout = _layout_for_post(post_data or {}, callback.from_user.id, channel_ids)
    await _patch_layout(
        callback,
        post_id,
        callback.from_user.id,
        state,
        {"disabled": not bool(layout.get("disabled"))},
    )


@router.callback_query(F.data.startswith("post_wm_reset_"))
async def post_wm_reset_callback(callback: types.CallbackQuery, state: FSMContext):
    post_id = int(callback.data.split("_")[-1])
    if post_id > 0:
        merge_scheduled_post_settings(post_id, {"watermark_override": None})
    else:
        data = await state.get_data()
        post_data = data.get("post_data") or {}
        settings = dict(post_data.get("settings") or {})
        settings.pop("watermark_override", None)
        post_data["settings"] = settings
        await state.update_data(post_data=post_data)

    post_data, channel_ids, wm_id = await _load_post_bundle(
        callback.from_user.id, post_id, state
    )
    layout = _layout_for_post(post_data or {}, callback.from_user.id, channel_ids)
    effective_id = wm_id if wm_id > 0 else 0
    keyboard = get_post_watermark_settings_keyboard(
        effective_id,
        layout["position"],
        layout["size_percent"],
        layout["opacity"],
        layout.get("indent", 0),
        bool(layout.get("disabled")),
        bool(layout.get("video_enabled")),
    )
    caption = _status_text(layout) + "\n\n↩️ Використовуються налаштування каналу."
    try:
        if callback.message.photo:
            await callback.message.edit_caption(
                caption=caption, parse_mode="HTML", reply_markup=keyboard
            )
        else:
            await callback.message.edit_text(caption, parse_mode="HTML", reply_markup=keyboard)
    except Exception:
        await callback.message.edit_reply_markup(reply_markup=keyboard)
    await callback.answer("Стандарт каналу")


@router.callback_query(F.data.startswith("post_wm_back_"))
async def post_wm_back_callback(callback: types.CallbackQuery, state: FSMContext):
    post_id = int(callback.data.split("_")[-1])
    post_data, _, _ = await _load_post_bundle(callback.from_user.id, post_id, state)
    if not post_data and post_id == 0:
        data = await state.get_data()
        post_data = data.get("post_data") or {}
    try:
        await callback.message.delete()
    except Exception:
        pass
    await bot.send_message(
        callback.message.chat.id,
        post_msg.EDITOR_HINT,
        parse_mode="HTML",
        reply_markup=get_post_editing_keyboard(post_data or {}),
    )
    await callback.answer()