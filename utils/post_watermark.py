"""Per-post watermark override (approve / create-post), like ReposterBot."""

from __future__ import annotations

from typing import Optional

from database_functions.watermark_db import get_any_watermark_for_channel, get_watermark

DEFAULT_LAYOUT = {
    "position": "bottom-right",
    "size_percent": 50,
    "opacity": 100,
    "indent": 0,
    "disabled": False,
    "video_enabled": True,
}

VIDEO_WATERMARK_MEDIA_TYPES = frozenset({"video", "animation"})
WATERMARKABLE_MEDIA_TYPES = frozenset({"photo", "video", "animation"})


def get_watermark_override(settings_or_extras: dict | None) -> dict:
    data = settings_or_extras or {}
    override = data.get("watermark_override")
    return override if isinstance(override, dict) else {}


def merge_watermark_layout(override: Optional[dict]) -> dict:
    layout = dict(DEFAULT_LAYOUT)
    if override:
        for key in ("position", "size_percent", "opacity", "indent", "disabled", "video_enabled"):
            if key in override and override[key] is not None:
                layout[key] = override[key]
    return layout


def apply_layout_to_watermark(base: dict, layout: dict) -> dict:
    if not base:
        return {}
    merged = dict(base)
    for key in ("position", "size_percent", "opacity", "indent"):
        if key in layout:
            merged[key] = layout[key]
    return merged


def _donor_id_from_extras(extras: dict | None) -> str | None:
    if not extras:
        return None
    raw = extras.get("_donor_channel_id") or extras.get("donor_channel_id")
    if raw is None or str(raw).strip() == "":
        return None
    return str(raw).strip()


def resolve_channel_watermark(
    user_id: int,
    channel_id: int | str,
    *,
    extras: dict | None = None,
    media_type: str | None = None,
) -> dict | None:
    """Channel watermark + optional per-post override from extras/settings.

    Donor-specific watermark wins when the copied post has a donor id.
    """
    override = get_watermark_override(extras)
    layout = merge_watermark_layout(override)
    if layout.get("disabled"):
        return None
    mt = (media_type or "").lower()
    if mt in VIDEO_WATERMARK_MEDIA_TYPES and not layout.get("video_enabled"):
        return None
    cid = str(channel_id)
    donor_id = _donor_id_from_extras(extras)
    base = None
    if donor_id:
        base = get_watermark(user_id, cid, donor_id)
    if not base:
        base = get_watermark(user_id, cid, "manual") or get_any_watermark_for_channel(
            user_id, cid
        )
    if not base:
        return None
    if not override:
        return base
    return apply_layout_to_watermark(base, layout)


def post_has_watermarkable_media(post_data: dict | None) -> bool:
    if not post_data:
        return False
    settings = post_data.get("settings") or {}
    if settings.get("strip_media") or settings.get("media_removed"):
        return False
    for item in post_data.get("media_files") or []:
        if (item.get("type") or "").lower() in WATERMARKABLE_MEDIA_TYPES and item.get(
            "file_id"
        ):
            return True
    media_type = (post_data.get("media_type") or "").lower()
    if media_type in WATERMARKABLE_MEDIA_TYPES and post_data.get("media_file_id"):
        return True
    return False


def preview_source_for_owner(user_id: int, channel_ids: list[int | str]) -> dict | None:
    for cid in channel_ids:
        wm = get_watermark(user_id, str(cid), "manual") or get_any_watermark_for_channel(
            user_id, str(cid)
        )
        if wm and wm.get("watermark_data"):
            return wm
    return None


async def prepare_post_data_for_channel_publish(
    bot, user_id: int, channel_id: int, post_data: dict
) -> dict:
    """Copy post_data and apply channel + per-post watermark before publish.

    Re-upload goes to the owner's private chat (not the target channel) to avoid flashes.
    """
    import copy

    from utils.watermark_utils import (
        apply_watermark_to_telegram_photo,
        apply_watermark_to_telegram_video,
    )

    out = copy.deepcopy(post_data)
    settings = out.get("settings") or {}
    media_files = list(out.get("media_files") or [])
    changed = False
    for index, item in enumerate(media_files):
        mt = (item.get("type") or "").lower()
        fid = item.get("file_id")
        if not fid:
            continue
        new_fid = None
        if mt == "photo":
            new_fid = await apply_watermark_to_telegram_photo(
                bot,
                user_id,  # upload chat = private
                user_id,
                channel_id,
                fid,
                extras=settings,
            )
        elif mt in VIDEO_WATERMARK_MEDIA_TYPES:
            new_fid = await apply_watermark_to_telegram_video(
                bot,
                user_id,
                user_id,
                channel_id,
                fid,
                extras=settings,
                media_type=mt,
            )
        if new_fid:
            media_files[index] = {**item, "file_id": new_fid}
            changed = True
    if changed:
        out["media_files"] = media_files
    return out
