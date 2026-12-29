from __future__ import annotations

import asyncio
import copy
import html as html_lib
import logging
import re

from aiogram import Bot
from aiogram.types import BufferedInputFile, InputMediaPhoto, InputMediaVideo, Message

from utils.telegram_link_preview import LINK_PREVIEW_DISABLED

from database_functions.auto_signatures_db import get_auto_signature
from database_functions.channel_start_emoji_db import pick_channel_start_emojis
from utils.watermark_utils import (
    apply_watermark_to_image_async,
    apply_watermark_to_video_async,
    watermark_publish_cache_key,
)

from .copy_mirror_bot_delivery import (
    TELEGRAM_BOT_UPLOAD_LIMIT,
    TELEGRAM_CAPTION_HTML_MAX,
    TELEGRAM_MESSAGE_HTML_MAX,
    VIDEO_SEND_TIMEOUT,
    _is_dest_or_caption_error,
    _is_transient_network_error,
    caption_html,
    donor_markup_only,
    download_bytes,
    fit_telegram_html,
    send_video_note_resilient,
    send_video_resilient,
    telethon_is_plain_video,
    telethon_is_video_note,
    telethon_video_meta,
    video_upload_filename,
)

logger = logging.getLogger(__name__)


TAG_RE = re.compile(r"<[^>]+>")


def mirror_plain_text_from_caption_html(caption_html: str) -> str:
    if not caption_html:
        return ""
    t = TAG_RE.sub(" ", caption_html)
    t = html_lib.unescape(t)
    return " ".join(t.split()).strip()


def _blacklist_scope_from_extras(
    extras: dict | None,
) -> tuple[str | None, int | str | None]:
    if not extras:
        return None, None
    st = extras.get("_blacklist_scope_type") or extras.get("scope_type")
    sid = extras.get("_blacklist_scope_id")
    if sid is None:
        sid = extras.get("scope_id")
    if st is None or sid is None:
        return None, None
    return str(st), sid


def mirror_strip_merge_captions(
    base_caption_html: str,
    channel_id: int,
    owner_user_id: int,
    *,
    extra_htmls: list[str] | None = None,
    scope_type: str | None = None,
    scope_id: int | str | None = None,
    extras: dict | None = None,
) -> str:
    """Чорний список на базу + підписи альбому, злити в один HTML. Без емодзі/автопідпису."""
    from services.posts.delivery import strip_copy_blacklist_html

    if scope_type is None or scope_id is None:
        st2, sid2 = _blacklist_scope_from_extras(extras)
        scope_type = scope_type or st2
        scope_id = scope_id if scope_id is not None else sid2

    uid = int(owner_user_id)
    cid = int(channel_id)
    donor_id = None
    if extras:
        donor_id = extras.get("_donor_channel_id") or extras.get("donor_channel_id")
    from utils.channel_caption_format import strip_foreign_premium_emoji_html

    body = strip_copy_blacklist_html(
        uid,
        cid,
        base_caption_html or "",
        scope_type=scope_type,
        scope_id=scope_id,
        donor_channel_id=donor_id,
    )
    body = strip_foreign_premium_emoji_html(body)
    for extra_html in extra_htmls or []:
        cleaned = strip_copy_blacklist_html(
            uid,
            cid,
            extra_html or "",
            scope_type=scope_type,
            scope_id=scope_id,
            donor_channel_id=donor_id,
        )
        cleaned = strip_foreign_premium_emoji_html(cleaned)
        plain = mirror_plain_text_from_caption_html(cleaned)
        if plain:
            esc = html_lib.escape(plain)
            body = f"{body}\n\n{esc}" if (body or "").strip() else esc
    return (body or "").strip()


def mirror_caption_for_target(
    base_caption_html: str,
    channel_id: int,
    owner_user_id: int,
    *,
    extra_htmls: list[str] | None = None,
    scope_type: str | None = None,
    scope_id: int | str | None = None,
    extras: dict | None = None,
) -> str:
    """Strip (+album extras) → емодзі/автопідпис цільового каналу."""
    cleaned = mirror_strip_merge_captions(
        base_caption_html,
        channel_id,
        owner_user_id,
        extra_htmls=extra_htmls,
        scope_type=scope_type,
        scope_id=scope_id,
        extras=extras,
    )
    return mirror_format_caption_html(cleaned, channel_id)


def mirror_format_caption_html(
    base_caption_html: str,
    channel_id: int,
    *,
    signature_id: int | None = None,
    apply_signature: bool = True,
) -> str:
    """Префікс tg-emoji каналу (рандом з пулу §7.1) та автопідпис."""
    from utils.autosign_channel_posts import append_signature_html

    from utils.channel_caption_format import (
        normalize_caption_html,
        strip_leading_emojis_from_html,
    )

    cid = int(channel_id)
    text = normalize_caption_html(base_caption_html or "")
    emoji_items = pick_channel_start_emojis(cid, text)
    manual_sig = ""
    if apply_signature:
        sig_row = get_auto_signature(cid, signature_id=signature_id)
        manual_sig = (sig_row[3] if sig_row else "") or ""

    if emoji_items:
        ei, et = emoji_items[0]
        hint = "".join(item_text for _item_id, item_text in emoji_items) or et
        text = strip_leading_emojis_from_html(text, channel_emoji=hint)
        body = (text or "").lstrip()
        already = body.startswith("<tg-emoji") and f'emoji-id="{ei}"' in body[:160]
        if not already:
            prefix = "".join(
                f'<tg-emoji emoji-id="{item_id}">{item_text}</tg-emoji>'
                for item_id, item_text in emoji_items
            )
            spacing = "" if body.startswith("<") else " "
            text = f"{prefix}{spacing}{body}"
    if manual_sig.strip():
        text = append_signature_html(text, manual_sig)
    from modules.autolink.apply import apply_autolinks

    return apply_autolinks(text, cid)


def post_data_with_channel_signature(post_data: dict, channel_id: int) -> dict:
    """Копія чернетки з емодзі/автопідписом цільового каналу перед відправкою (як «Формат каналу»)."""
    settings = post_data.get("settings") or {}
    if post_data.get("channel_format_active") or settings.get("skip_channel_format"):
        return copy.deepcopy(post_data)
    out = copy.deepcopy(post_data)
    media_files = list(out.get("media_files") or [])
    out["media_files"] = media_files
    base = out.get("text")
    base = "" if base is None else str(base)
    if not base.strip() and media_files:
        cap = media_files[0].get("caption")
        if cap:
            base = str(cap)
    # autosign=False → без підпису; інакше дефолт або обраний autosign_id
    apply_sig = settings.get("autosign", True) is not False
    sig_id = settings.get("autosign_id")
    try:
        sig_id_int = int(sig_id) if sig_id else None
    except (TypeError, ValueError):
        sig_id_int = None
    formatted = mirror_format_caption_html(
        base,
        channel_id,
        signature_id=sig_id_int,
        apply_signature=apply_sig,
    )
    if formatted != base:
        out["text"] = formatted
        if media_files:
            media_files[0] = {**media_files[0], "caption": formatted}
            out["media_files"] = media_files
    return out


def _message_log_caption_html(msg: Message) -> str:
    cap = getattr(msg, "caption_html", None) or getattr(msg, "html_text", None)
    if cap:
        return cap
    if getattr(msg, "caption", None):
        return msg.caption or ""
    return getattr(msg, "text", None) or ""


def _message_media_type(msg: Message) -> str | None:
    if getattr(msg, "photo", None):
        return "photo"
    if getattr(msg, "video", None):
        return "video"
    if getattr(msg, "document", None):
        return "document"
    if getattr(msg, "animation", None):
        return "animation"
    from utils.telegram_rich_send import rich_refs_from_message

    refs = rich_refs_from_message(msg)
    if refs:
        return str(refs[0].get("type") or "photo")
    return None


def _persist_pending_publish_progress(pending_pk: int, dest: dict) -> None:
    """Incrementally store successful destinations so mid-flight abort cannot reset to pending."""
    from database_functions.copy_mirror_db import (
        get_copy_mirror_pending_extras,
        merge_copy_mirror_pending_extras,
    )

    try:
        extras = get_copy_mirror_pending_extras(int(pending_pk)) or {}
        dests = list(extras.get("published_destinations") or [])
        if not isinstance(dests, list):
            dests = []
        cid = int(dest["channel_id"])
        dests = [d for d in dests if not (isinstance(d, dict) and int(d.get("channel_id", 0) or 0) == cid)]
        dests.append(dest)
        targets = []
        for d in dests:
            try:
                targets.append(int(d["channel_id"]))
            except (KeyError, TypeError, ValueError):
                continue
        merge_copy_mirror_pending_extras(
            int(pending_pk),
            {
                "published_destinations": dests,
                "published_at_targets": targets,
            },
        )
    except Exception:
        logger.exception("persist publish progress pk=%s", pending_pk)


def _log_copy_mirror_published(
    owner_user_id: int,
    channel_id: int,
    primary: Message,
    *,
    post_text_fallback: str = "",
    media_type_fallback: str | None = None,
    message_ids: list[int] | None = None,
    mirror_pending_id: int | None = None,
) -> dict | None:
    """Записати пост у журнал і повернути destination для меню керування."""
    from database_functions.posts_db import add_published_post

    post_text = _message_log_caption_html(primary) or post_text_fallback or ""
    mt = _message_media_type(primary) or media_type_fallback
    mid = int(primary.message_id)
    mids: list[int] = []
    for x in message_ids or [mid]:
        try:
            ix = int(x)
        except (TypeError, ValueError):
            continue
        if ix not in mids:
            mids.append(ix)
    if mid not in mids:
        mids.insert(0, mid)
    settings: dict = {"message_ids": mids}
    if mirror_pending_id is not None:
        settings["mirror_pending_id"] = int(mirror_pending_id)
    from utils.telegram_rich_send import message_was_sent_rich, rich_refs_from_message

    rich_refs = rich_refs_from_message(primary) if message_was_sent_rich(primary) else []
    if rich_refs:
        settings["rich_media"] = rich_refs
    try:
        post_id = add_published_post(
            user_id=owner_user_id,
            channel_id=int(channel_id),
            message_id=mid,
            post_text=post_text,
            media_type=mt,
            url_buttons="",
            settings=settings,
            published_source="bot",
        )
    except Exception:
        logger.exception(
            "copy mirror add_published_post ch=%s mid=%s", channel_id, primary.message_id
        )
        dest = {
            "channel_id": int(channel_id),
            "message_id": mid,
            "message_ids": mids,
            "post_id": None,
            "media_type": mt,
            "rich_media": rich_refs or None,
        }
        if mirror_pending_id is not None:
            _persist_pending_publish_progress(int(mirror_pending_id), dest)
        return dest
    dest = {
        "channel_id": int(channel_id),
        "message_id": mid,
        "message_ids": mids,
        "post_id": int(post_id) if post_id else None,
        "media_type": mt,
        "rich_media": rich_refs or None,
    }
    if mirror_pending_id is not None:
        _persist_pending_publish_progress(int(mirror_pending_id), dest)
    return dest


def _pick_primary_mirror_message(sent: list[Message]) -> Message | None:
    if not sent:
        return None
    for m in sent:
        if m.photo or m.video or m.document or m.animation or m.audio or m.voice:
            return m
        from utils.telegram_rich_send import rich_refs_from_message

        if rich_refs_from_message(m):
            return m
        tx = (m.text or m.caption or "").strip()
        if tx and tx not in ("🔗 Кнопки:", "Дії для поста вище:", "⚙️ Додаткові опції:"):
            return m
    return sent[0]


async def mirror_try_watermark_photo_bytes(
    user_id: int,
    channel_id: int,
    image_bytes: bytes,
    *,
    extras: dict | None = None,
    wm: dict | None = None,
) -> bytes | None:
    from utils.post_watermark import resolve_channel_watermark

    if not image_bytes or len(image_bytes) < 100:
        return None
    if wm is None:
        wm = resolve_channel_watermark(
            user_id, channel_id, extras=extras, media_type="photo"
        )
    if not wm:
        return None
    return await apply_watermark_to_image_async(
        image_bytes,
        wm["watermark_data"],
        wm["position"],
        wm["size_percent"],
        wm["opacity"],
        int(wm["indent"] if wm.get("indent") is not None else 10),
    )


async def mirror_try_watermark_video_bytes(
    user_id: int,
    channel_id: int,
    video_bytes: bytes,
    *,
    extras: dict | None = None,
    wm: dict | None = None,
) -> bytes | None:
    from utils.post_watermark import resolve_channel_watermark

    if not video_bytes or len(video_bytes) < 500:
        return None
    if wm is None:
        wm = resolve_channel_watermark(
            user_id, channel_id, extras=extras, media_type="video"
        )
    if not wm:
        return None
    return await apply_watermark_to_video_async(
        video_bytes,
        wm["watermark_data"],
        wm["position"],
        wm["size_percent"],
        wm["opacity"],
        int(wm["indent"] if wm.get("indent") is not None else 10),
    )


def _telethon_media_key(message) -> str:
    mid = getattr(message, "id", None)
    return f"tl:{mid}" if mid is not None else f"tl:obj:{id(message)}"


async def _watermarked_photo_for_channel(
    channel_id: int,
    media_key: str,
    raw: bytes,
    *,
    owner_user_id: int,
    extras: dict | None,
    wm_cache: dict,
    wm_lock: asyncio.Lock,
) -> bytes:
    from utils.post_watermark import resolve_channel_watermark

    wm = resolve_channel_watermark(
        owner_user_id, channel_id, extras=extras, media_type="photo"
    )
    wkey = watermark_publish_cache_key(wm)
    ck = (media_key, wkey)
    async with wm_lock:
        hit = wm_cache.get(ck)
        if hit is not None:
            return hit
    wm_bytes = await mirror_try_watermark_photo_bytes(
        owner_user_id, channel_id, raw, extras=extras, wm=wm
    )
    result = wm_bytes or raw
    async with wm_lock:
        wm_cache[ck] = result
        return wm_cache[ck]


async def _watermarked_video_for_channel(
    channel_id: int,
    media_key: str,
    raw: bytes,
    *,
    owner_user_id: int,
    extras: dict | None,
    wm_cache: dict,
    wm_lock: asyncio.Lock,
) -> bytes:
    from utils.post_watermark import resolve_channel_watermark

    wm = resolve_channel_watermark(
        owner_user_id, channel_id, extras=extras, media_type="video"
    )
    wkey = watermark_publish_cache_key(wm)
    ck = (media_key, wkey)
    async with wm_lock:
        hit = wm_cache.get(ck)
        if hit is not None:
            return hit
    wm_bytes = await mirror_try_watermark_video_bytes(
        owner_user_id, channel_id, raw, extras=extras, wm=wm
    )
    result = wm_bytes or raw
    async with wm_lock:
        wm_cache[ck] = result
        return wm_cache[ck]


async def mirror_file_id_for_photo_bytes(
    bot: Bot, upload_chat_id: int, image_bytes: bytes, filename: str = "wm.jpg"
) -> str | None:
    try:
        msg = await bot.send_photo(
            chat_id=upload_chat_id,
            photo=BufferedInputFile(image_bytes, filename=filename),
        )
        fid = msg.photo[-1].file_id
        await bot.delete_message(chat_id=upload_chat_id, message_id=msg.message_id)
        return fid
    except Exception:
        logger.exception("mirror_file_id_for_photo_bytes")
        return None


async def _download_bot_file_bytes(bot: Bot, file_id: str) -> bytes | None:
    try:
        tg_file = await bot.get_file(file_id)
        buf = await bot.download_file(tg_file.file_path)
        if buf is None:
            return None
        if hasattr(buf, "read"):
            return buf.read()
        if isinstance(buf, (bytes, bytearray)):
            return bytes(buf)
        return None
    except Exception:
        logger.exception("download bot file_id failed")
        return None


async def publish_mirror_messages_to_targets(
    bot: Bot,
    tl,
    *,
    owner_user_id: int,
    msgs: list,
    target_channel_ids: list[int],
    strip_media: bool,
    upload_chat_id: int,
    replaced_photo_file_id: str | None = None,
    replaced_photo_by_channel: dict[int, str | None] | None = None,
    replaced_text_html: str | None = None,
    reply_markup_override=None,
    reply_to_message_id: int | None = None,
    reply_to_by_channel: dict[int, int | None] | None = None,
    extras: dict | None = None,
) -> tuple[list[int], list[dict]]:
    """
    Для кожного цільового каналу: підпис через емодзі/автопідпис, водяний знак
    (кеш по fingerprint WM як у Reposter). Канали публікуються паралельно.

    replaced_photo_file_id — глобальна заміна медіа; replaced_photo_by_channel —
    пер-канальний override (template / AI).
    replaced_text_html — текст після «Покращити через AI» / ChatGPT.
    reply_markup_override — кнопки з апруву (пріоритет над markup донора).

    Повертає (failed_channel_ids, published_destinations).
    """
    from database_functions.billing_db import denial

    if denial(int(owner_user_id), "posting"):
        return list(target_channel_ids), []

    failed: list[int] = []
    published: list[dict] = []
    pending_pk = None
    if extras and extras.get("_pending_pk") is not None:
        try:
            pending_pk = int(extras["_pending_pk"])
        except (TypeError, ValueError):
            pending_pk = None

    published_lock = asyncio.Lock()

    def _record(
        channel_id,
        primary,
        *,
        post_text_fallback="",
        media_type_fallback=None,
        message_ids=None,
    ):
        dest = _log_copy_mirror_published(
            owner_user_id,
            int(channel_id),
            primary,
            post_text_fallback=post_text_fallback,
            media_type_fallback=media_type_fallback,
            message_ids=message_ids,
            mirror_pending_id=pending_pk,
        )
        if dest:
            published.append(dest)
        return dest

    async def _record_async(
        channel_id,
        primary,
        *,
        post_text_fallback="",
        media_type_fallback=None,
        message_ids=None,
    ):
        async with published_lock:
            return _record(
                channel_id,
                primary,
                post_text_fallback=post_text_fallback,
                media_type_fallback=media_type_fallback,
                message_ids=message_ids,
            )

    tl_msgs = sorted([m for m in msgs if m is not None], key=lambda z: getattr(z, "id", 0))
    markup_pub = reply_markup_override or (
        donor_markup_only(tl_msgs[-1]) if tl_msgs else None
    )
    reply_kw = (
        {"reply_to_message_id": int(reply_to_message_id)}
        if reply_to_message_id is not None
        else {}
    )
    try:
        from database_functions.clone_db import get_copy_scope_settings

        st_bell = (extras or {}).get("_blacklist_scope_type") or (extras or {}).get(
            "scope_type"
        )
        sid_bell = (extras or {}).get("_blacklist_scope_id") or (extras or {}).get(
            "scope_id"
        )
        if st_bell and sid_bell is not None:
            if not get_copy_scope_settings(str(st_bell), sid_bell).get("bell", True):
                reply_kw["disable_notification"] = True
    except Exception:
        pass
    from utils.media_meta import spoiler_send_kwargs

    extras = extras or {}
    has_spoiler_flag = bool(extras.get("has_spoiler"))
    spoiler_photo = spoiler_send_kwargs("photo", has_spoiler_flag)
    spoiler_video = spoiler_send_kwargs("video", has_spoiler_flag)
    spoiler_kw = spoiler_photo  # default for photo paths / strip text

    if replaced_text_html is not None and str(replaced_text_html).strip():
        base_first_caption_html = str(replaced_text_html).strip()
        donor_extra_htmls: list[str] = []
    else:
        base_first_caption_html = caption_html(tl_msgs[0]) if tl_msgs else ""
        donor_extra_htmls = [
            caption_html(x)
            for x in tl_msgs[1:]
            if (getattr(x, "message", "") or getattr(x, "raw_text", ""))
        ]

    album_visual = (
        tl_msgs
        and len(tl_msgs) > 1
        and all(
            getattr(x, "photo", None) or telethon_is_plain_video(x) for x in tl_msgs
        )
    )
    all_photo = bool(album_visual) and all(getattr(x, "photo", None) for x in tl_msgs)
    all_video = bool(album_visual) and all(telethon_is_plain_video(x) for x in tl_msgs)

    replaced_raw_by_fid: dict[str, bytes] = {}

    async def _replaced_raw_for(fid: str | None) -> bytes | None:
        if not fid or strip_media:
            return None
        key = str(fid)
        if key in replaced_raw_by_fid:
            return replaced_raw_by_fid[key]
        raw = await _download_bot_file_bytes(bot, key)
        if raw:
            replaced_raw_by_fid[key] = raw
        return raw

    # Один раз з Telethon перед циклом каналів (фото/відео/документ, альбоми photo/video).
    tl_raw_by_mid: dict[int, tuple[bytes, str]] = {}
    if not strip_media and tl_msgs:
        prefetch = False
        if len(tl_msgs) == 1:
            m0 = tl_msgs[0]
            prefetch = bool(
                getattr(m0, "photo", None)
                or telethon_is_plain_video(m0)
                or telethon_is_video_note(m0)
                or getattr(m0, "document", None)
            )
        elif album_visual:
            prefetch = True
        if prefetch:
            async def _prefetch_one(m):
                mid = getattr(m, "id", None)
                if mid is None:
                    return None
                return int(mid), await download_bytes(tl, m)

            for item in await asyncio.gather(*[_prefetch_one(m) for m in tl_msgs]):
                if item:
                    tl_raw_by_mid[item[0]] = item[1]

    wm_cache: dict = {}
    wm_lock = asyncio.Lock()

    async def _tl_raw(message) -> tuple[bytes, str]:
        mid = getattr(message, "id", None)
        if mid is not None and int(mid) in tl_raw_by_mid:
            return tl_raw_by_mid[int(mid)]
        return await download_bytes(tl, message)

    from config import PUBLISH_CONCURRENCY

    publish_sem = asyncio.Semaphore(max(1, int(PUBLISH_CONCURRENCY)))

    async def _publish_one(channel_id: int) -> tuple[int | None, None]:
        async with publish_sem:
            try:
                ch_photo = replaced_photo_file_id
                if replaced_photo_by_channel is not None and int(channel_id) in replaced_photo_by_channel:
                    ch_photo = replaced_photo_by_channel[int(channel_id)]
                replaced_raw = await _replaced_raw_for(ch_photo)

                ch_reply = reply_to_message_id
                if reply_to_by_channel is not None and int(channel_id) in reply_to_by_channel:
                    ch_reply = reply_to_by_channel[int(channel_id)]
                reply_kw = (
                    {"reply_to_message_id": int(ch_reply)}
                    if ch_reply is not None
                    else {}
                )

                # Підпис ПІСЛЯ злиття extras — інакше автопідпис опиняється посередині
                cap0 = mirror_caption_for_target(
                    base_first_caption_html,
                    channel_id,
                    owner_user_id,
                    extra_htmls=donor_extra_htmls if strip_media else None,
                    extras=extras,
                )
                if strip_media:
                    body_fit = (
                        fit_telegram_html(cap0, TELEGRAM_MESSAGE_HTML_MAX)
                        if cap0 and cap0.strip()
                        else ""
                    )
                    if not body_fit.strip():
                        # Усе вирізано чорним списком — не шлемо порожнє
                        return int(channel_id), None
                    msg_out = await bot.send_message(
                        int(channel_id),
                        body_fit,
                        parse_mode="HTML",
                        link_preview_options=LINK_PREVIEW_DISABLED,
                        reply_markup=markup_pub,
                        **reply_kw,
                    )
                    await _record_async(int(channel_id), msg_out,
                        post_text_fallback=body_fit,
                        media_type_fallback=None,
                    )
                    return None, None
                if replaced_raw is not None:
                    out_bytes = await _watermarked_photo_for_channel(
                        channel_id,
                        "replaced",
                        replaced_raw,
                        owner_user_id=owner_user_id,
                        extras=extras,
                        wm_cache=wm_cache,
                        wm_lock=wm_lock,
                    )
                    from utils.telegram_rich_send import (
                        buffered_item,
                        send_rich_if_caption_long,
                    )

                    rich = await send_rich_if_caption_long(
                        bot,
                        int(channel_id),
                        text_html=cap0 or "",
                        items=[
                            buffered_item(
                                "photo",
                                out_bytes,
                                "photo.jpg",
                                has_spoiler=has_spoiler_flag,
                            )
                        ],
                        reply_markup=markup_pub,
                        disable_notification=reply_kw.get("disable_notification"),
                        reply_to_message_id=reply_kw.get("reply_to_message_id"),
                    )
                    if rich is not None:
                        await _record_async(
                            int(channel_id),
                            rich,
                            post_text_fallback=cap0 or "",
                            media_type_fallback="photo",
                        )
                        return None, None
                    cap_photo = (
                        fit_telegram_html(cap0, TELEGRAM_CAPTION_HTML_MAX) if cap0 else ""
                    )
                    msg_out = await bot.send_photo(
                        int(channel_id),
                        photo=BufferedInputFile(out_bytes, filename="photo.jpg"),
                        caption=cap_photo if cap_photo else None,
                        parse_mode="HTML" if cap_photo else None,
                        reply_markup=markup_pub,
                        **reply_kw,
                        **spoiler_kw,
                    )
                    await _record_async(int(channel_id), msg_out,
                        post_text_fallback=cap_photo,
                        media_type_fallback="photo",
                    )
                    return None, None
                if len(tl_msgs) == 1:
                    m = tl_msgs[0]
                    if getattr(m, "photo", None):
                        raw, _ = await _tl_raw(m)
                        out_bytes = await _watermarked_photo_for_channel(
                            channel_id,
                            _telethon_media_key(m),
                            raw,
                            owner_user_id=owner_user_id,
                            extras=extras,
                            wm_cache=wm_cache,
                        wm_lock=wm_lock,
                        )
                        from utils.telegram_rich_send import (
                            buffered_item,
                            send_rich_if_caption_long,
                        )

                        rich = await send_rich_if_caption_long(
                            bot,
                            int(channel_id),
                            text_html=cap0 or "",
                            items=[
                                buffered_item(
                                    "photo",
                                    out_bytes,
                                    "photo.jpg",
                                    has_spoiler=has_spoiler_flag,
                                )
                            ],
                            reply_markup=markup_pub,
                            disable_notification=reply_kw.get("disable_notification"),
                            reply_to_message_id=reply_kw.get("reply_to_message_id"),
                        )
                        if rich is not None:
                            await _record_async(
                                int(channel_id),
                                rich,
                                post_text_fallback=cap0 or "",
                                media_type_fallback="photo",
                            )
                            return None, None
                        cap_photo = (
                            fit_telegram_html(cap0, TELEGRAM_CAPTION_HTML_MAX) if cap0 else ""
                        )
                        msg_out = await bot.send_photo(
                            int(channel_id),
                            photo=BufferedInputFile(out_bytes, filename="photo.jpg"),
                            caption=cap_photo if cap_photo else None,
                            parse_mode="HTML" if cap_photo else None,
                            reply_markup=markup_pub,
                            **reply_kw,
                            **spoiler_photo,
                        )
                        await _record_async(int(channel_id), msg_out,
                            post_text_fallback=cap_photo,
                            media_type_fallback="photo",
                        )
                        return None, None
                    if telethon_is_video_note(m):
                        raw, _fn = await _tl_raw(m)
                        cap_photo = (
                            fit_telegram_html(cap0, TELEGRAM_CAPTION_HTML_MAX) if cap0 else ""
                        )
                        msg_out = await send_video_note_resilient(
                            bot,
                            int(channel_id),
                            raw,
                            reply_markup=None if cap_photo else markup_pub,
                            source_message=m,
                            send_kwargs=reply_kw,
                        )
                        if cap_photo:
                            cap_msg = await bot.send_message(
                                int(channel_id),
                                cap_photo,
                                parse_mode="HTML",
                                link_preview_options=LINK_PREVIEW_DISABLED,
                                reply_markup=markup_pub,
                                **reply_kw,
                            )
                            await _record_async(int(channel_id), cap_msg,
                                post_text_fallback=cap_photo,
                                media_type_fallback=None,
                                message_ids=[
                                    int(msg_out.message_id),
                                    int(cap_msg.message_id),
                                ],
                            )
                            return None, None
                        await _record_async(int(channel_id), msg_out,
                            post_text_fallback=cap_photo,
                            media_type_fallback="video_note",
                        )
                        return None, None
                    if telethon_is_plain_video(m):
                        raw, fn = await _tl_raw(m)
                        out_v = await _watermarked_video_for_channel(
                            channel_id,
                            _telethon_media_key(m),
                            raw,
                            owner_user_id=owner_user_id,
                            extras=extras,
                            wm_cache=wm_cache,
                        wm_lock=wm_lock,
                        )
                        from utils.telegram_rich_send import (
                            buffered_item,
                            send_rich_if_caption_long,
                        )

                        rich = await send_rich_if_caption_long(
                            bot,
                            int(channel_id),
                            text_html=cap0 or "",
                            items=[
                                buffered_item(
                                    "video",
                                    out_v,
                                    video_upload_filename(fn) or "video.mp4",
                                    has_spoiler=has_spoiler_flag,
                                )
                            ],
                            reply_markup=markup_pub,
                            disable_notification=reply_kw.get("disable_notification"),
                            reply_to_message_id=reply_kw.get("reply_to_message_id"),
                        )
                        if rich is not None:
                            await _record_async(
                                int(channel_id),
                                rich,
                                post_text_fallback=cap0 or "",
                                media_type_fallback="video",
                            )
                            return None, None
                        cap_photo = (
                            fit_telegram_html(cap0, TELEGRAM_CAPTION_HTML_MAX) if cap0 else ""
                        )
                        msg_out = await send_video_resilient(
                            bot,
                            int(channel_id),
                            out_v,
                            fn,
                            caption=cap_photo if cap_photo else None,
                            parse_mode="HTML" if cap_photo else None,
                            reply_markup=markup_pub,
                            source_message=m,
                            send_kwargs={**reply_kw, **spoiler_video},
                        )
                        await _record_async(int(channel_id), msg_out,
                            post_text_fallback=cap_photo,
                            media_type_fallback="video",
                        )
                        return None, None
                    if getattr(m, "document", None):
                        raw, fn = await _tl_raw(m)
                        from utils.telegram_rich_send import (
                            buffered_item,
                            send_rich_if_caption_long,
                        )

                        rich = await send_rich_if_caption_long(
                            bot,
                            int(channel_id),
                            text_html=cap0 or "",
                            items=[
                                buffered_item(
                                    "document", raw, fn[-64:] or "file.bin"
                                )
                            ],
                            reply_markup=markup_pub,
                            disable_notification=reply_kw.get("disable_notification"),
                            reply_to_message_id=reply_kw.get("reply_to_message_id"),
                        )
                        if rich is not None:
                            await _record_async(
                                int(channel_id),
                                rich,
                                post_text_fallback=cap0 or "",
                                media_type_fallback="document",
                            )
                            return None, None
                        cap_photo = (
                            fit_telegram_html(cap0, TELEGRAM_CAPTION_HTML_MAX) if cap0 else ""
                        )
                        msg_out = await bot.send_document(
                            int(channel_id),
                            document=BufferedInputFile(raw, filename=fn[-64:] or "file.bin"),
                            caption=cap_photo if cap_photo else None,
                            parse_mode="HTML" if cap_photo else None,
                            reply_markup=markup_pub,
                            **reply_kw,
                        )
                        await _record_async(int(channel_id), msg_out,
                            post_text_fallback=cap_photo,
                            media_type_fallback="document",
                        )
                        return None, None
                if album_visual:
                    album_extras = [
                        caption_html(m)
                        for m in tl_msgs[1:]
                        if (getattr(m, "message", "") or getattr(m, "raw_text", ""))
                    ]
                    # Злити captions ДО автопідпису
                    album_cap = mirror_caption_for_target(
                        base_first_caption_html,
                        channel_id,
                        owner_user_id,
                        extra_htmls=album_extras,
                        extras=extras,
                    )
                    media_items = []
                    rich_items = []
                    cap_first_log = ""
                    for i, m in enumerate(tl_msgs):
                        raw, fn = await _tl_raw(m)
                        mkey = _telethon_media_key(m)
                        is_photo = bool(getattr(m, "photo", None))
                        if is_photo:
                            out_bytes = await _watermarked_photo_for_channel(
                                channel_id,
                                mkey,
                                raw,
                                owner_user_id=owner_user_id,
                                extras=extras,
                                wm_cache=wm_cache,
                                wm_lock=wm_lock,
                            )
                            filename = f"p{i}.jpg"
                            inp = BufferedInputFile(out_bytes, filename=filename)
                            media_kw = dict(spoiler_photo)
                            ctor = InputMediaPhoto
                            rich_items.append(
                                {
                                    "media_type": "photo",
                                    "data": out_bytes,
                                    "filename": filename,
                                    "has_spoiler": has_spoiler_flag and i == 0,
                                }
                            )
                        else:
                            out_bytes = await _watermarked_video_for_channel(
                                channel_id,
                                mkey,
                                raw,
                                owner_user_id=owner_user_id,
                                extras=extras,
                                wm_cache=wm_cache,
                                wm_lock=wm_lock,
                            )
                            filename = video_upload_filename(fn) or f"v{i}.mp4"
                            inp = BufferedInputFile(out_bytes, filename=filename)
                            media_kw = dict(spoiler_video)
                            media_kw.update(telethon_video_meta(m))
                            media_kw["supports_streaming"] = True
                            ctor = InputMediaVideo
                            rich_items.append(
                                {
                                    "media_type": "video",
                                    "data": out_bytes,
                                    "filename": filename,
                                    "has_spoiler": has_spoiler_flag and i == 0,
                                }
                            )
                        if i == 0:
                            media_items.append(
                                (ctor, inp, media_kw, True, album_cap or "")
                            )
                        else:
                            media_items.append((ctor, inp, media_kw, False, ""))

                    first_body = media_items[0][4] if media_items else ""
                    from utils.telegram_rich_send import send_rich_if_caption_long

                    rich = await send_rich_if_caption_long(
                        bot,
                        int(channel_id),
                        text_html=first_body,
                        items=rich_items,
                        disable_notification=reply_kw.get("disable_notification"),
                        reply_to_message_id=reply_kw.get("reply_to_message_id"),
                    )
                    if rich is not None:
                        album_mids = [int(rich.message_id)]
                        if markup_pub:
                            btn_msg = await bot.send_message(
                                int(channel_id),
                                "🔗 Кнопки:",
                                reply_markup=markup_pub,
                                **reply_kw,
                            )
                            album_mids.append(int(btn_msg.message_id))
                        await _record_async(
                            int(channel_id),
                            rich,
                            post_text_fallback=first_body,
                            media_type_fallback=(
                                "video" if all_video else "photo"
                            ),
                            message_ids=album_mids,
                        )
                        return None, None
                    imgs = []
                    for i, (ctor, inp, media_kw, is_first, _body) in enumerate(media_items):
                        if is_first and first_body:
                            cap_fit = fit_telegram_html(first_body, TELEGRAM_CAPTION_HTML_MAX)
                            cap_first_log = cap_fit
                            imgs.append(
                                ctor(
                                    media=inp,
                                    caption=cap_fit,
                                    parse_mode="HTML",
                                    **media_kw,
                                )
                            )
                        else:
                            imgs.append(ctor(media=inp, **media_kw))
                    try:
                        if any(
                            (not item.get("data"))
                            or (
                                item.get("media_type") == "video"
                                and len(item.get("data") or b"")
                                > TELEGRAM_BOT_UPLOAD_LIMIT
                            )
                            for item in rich_items
                        ):
                            raise RuntimeError("mirror album video exceeds Bot API limit")
                        grp = await bot.send_media_group(
                            int(channel_id),
                            media=imgs,
                            request_timeout=VIDEO_SEND_TIMEOUT,
                            **reply_kw,
                        )
                    except Exception as album_exc:
                        if _is_dest_or_caption_error(
                            album_exc
                        ) or _is_transient_network_error(album_exc):
                            raise
                        logger.warning(
                            "publish album send_media_group failed ch=%s; sequential fallback",
                            channel_id,
                            exc_info=True,
                        )
                        grp = None
                    else:
                        album_mids = [int(m.message_id) for m in (grp or [])]
                        if markup_pub:
                            btn_msg = await bot.send_message(
                                int(channel_id),
                                "🔗 Кнопки:",
                                reply_markup=markup_pub,
                                **reply_kw,
                            )
                            album_mids.append(int(btn_msg.message_id))
                        if grp:
                            await _record_async(
                                int(channel_id),
                                grp[0],
                                post_text_fallback=cap_first_log,
                                media_type_fallback=(
                                    "video"
                                    if all_video
                                    else ("photo" if all_photo else "photo")
                                ),
                                message_ids=album_mids,
                            )
                        return None, None
                from .copy_mirror_bot_delivery import MirrorBotDelivery

                sent_list = await MirrorBotDelivery(bot, tl).deliver(
                    dest_chat_id=int(channel_id),
                    messages=tl_msgs,
                    extra_markup=markup_pub,
                    attach_markup_to_media=True,
                    has_spoiler=has_spoiler_flag,
                    first_caption_html=cap0 or None,
                    wm_owner_id=int(owner_user_id),
                    wm_channel_id=int(channel_id),
                    wm_extras=extras,
                )
                primary = _pick_primary_mirror_message(sent_list)
                if primary:
                    cap_log = (
                        fit_telegram_html(cap0, TELEGRAM_CAPTION_HTML_MAX) if cap0 else ""
                    )
                    await _record_async(
                        int(channel_id),
                        primary,
                        post_text_fallback=cap0 or cap_log,
                        message_ids=[int(m.message_id) for m in sent_list if m],
                    )
                return None, None
            except Exception:
                logger.exception("publish_mirror to channel %s", channel_id)
                return int(channel_id), None

    results = await asyncio.gather(
        *[_publish_one(int(cid)) for cid in target_channel_ids],
        return_exceptions=True,
    )
    for cid, res in zip(target_channel_ids, results):
        if isinstance(res, Exception):
            logger.exception("publish_mirror gather ch=%s: %s", cid, res)
            failed.append(int(cid))
            continue
        fail_cid, _ = res
        if fail_cid is not None:
            failed.append(int(fail_cid))

    return failed, published


async def publish_news_api_to_targets(
    bot: Bot,
    *,
    owner_user_id: int,
    target_channel_ids: list[int],
    news_text_html: str,
    strip_media: bool,
    photo_file_id: str | None = None,
    photo_bytes: bytes | None = None,
    photo_by_channel: dict[int, str | None] | None = None,
    reply_markup=None,
    reply_to_message_id: int | None = None,
    reply_to_by_channel: dict[int, int | None] | None = None,
    extras: dict | None = None,
) -> tuple[list[int], list[dict]]:
    """Publish GEO news item via Bot API (no Telethon). Returns (failed, published)."""
    from config import PUBLISH_CONCURRENCY
    from database_functions.billing_db import denial

    if denial(int(owner_user_id), "posting"):
        return list(target_channel_ids), []

    failed: list[int] = []
    published: list[dict] = []
    pending_pk = None
    if extras and extras.get("_pending_pk") is not None:
        try:
            pending_pk = int(extras["_pending_pk"])
        except (TypeError, ValueError):
            pending_pk = None

    published_lock = asyncio.Lock()

    def _record(
        channel_id,
        primary,
        *,
        post_text_fallback="",
        media_type_fallback=None,
        message_ids=None,
    ):
        dest = _log_copy_mirror_published(
            owner_user_id,
            int(channel_id),
            primary,
            post_text_fallback=post_text_fallback,
            media_type_fallback=media_type_fallback,
            message_ids=message_ids,
            mirror_pending_id=pending_pk,
        )
        if dest:
            published.append(dest)
        return dest

    async def _record_async(*a, **k):
        async with published_lock:
            return _record(*a, **k)

    from utils.copy_utils.external_news_deliver import strip_news_source_footer
    from utils.media_meta import spoiler_send_kwargs

    base_html = strip_news_source_footer((news_text_html or "").strip())
    extras = extras or {}
    has_spoiler_flag = bool(extras.get("has_spoiler"))
    spoiler_kw = spoiler_send_kwargs("photo", has_spoiler_flag)

    wm_cache: dict = {}
    wm_lock = asyncio.Lock()
    publish_sem = asyncio.Semaphore(max(1, int(PUBLISH_CONCURRENCY)))
    photo_raw_cache: dict[str, bytes] = {}

    async def _raw_for_fid(fid: str | None) -> bytes | None:
        if not fid:
            return None
        key = str(fid)
        if key in photo_raw_cache:
            return photo_raw_cache[key]
        raw = await _download_bot_file_bytes(bot, key)
        if raw:
            photo_raw_cache[key] = raw
        return raw

    async def _publish_one(channel_id: int) -> int | None:
        async with publish_sem:
            try:
                cap0 = mirror_caption_for_target(
                    base_html, channel_id, owner_user_id, extras=extras
                )
                ch_photo = photo_file_id
                if photo_by_channel is not None and int(channel_id) in photo_by_channel:
                    ch_photo = photo_by_channel[int(channel_id)]
                ch_reply = reply_to_message_id
                if reply_to_by_channel is not None and int(channel_id) in reply_to_by_channel:
                    ch_reply = reply_to_by_channel[int(channel_id)]
                reply_kw = (
                    {"reply_to_message_id": int(ch_reply)}
                    if ch_reply is not None
                    else {}
                )
                try:
                    from database_functions.clone_db import get_copy_scope_settings

                    st_bell = extras.get("_blacklist_scope_type") or extras.get("scope_type")
                    sid_bell = extras.get("_blacklist_scope_id") or extras.get("scope_id")
                    if st_bell and sid_bell is not None:
                        if not get_copy_scope_settings(str(st_bell), sid_bell).get(
                            "bell", True
                        ):
                            reply_kw["disable_notification"] = True
                except Exception:
                    pass

                # Always publish as ONE message: photo+caption together, or text alone.
                has_photo = bool(ch_photo or photo_bytes) and not strip_media
                if not has_photo:
                    body_fit = (
                        fit_telegram_html(cap0, TELEGRAM_MESSAGE_HTML_MAX)
                        if cap0
                        else "Новина"
                    )
                    msg_out = await bot.send_message(
                        int(channel_id),
                        body_fit,
                        parse_mode="HTML",
                        link_preview_options=LINK_PREVIEW_DISABLED,
                        reply_markup=reply_markup,
                        **reply_kw,
                    )
                    await _record_async(
                        int(channel_id),
                        msg_out,
                        post_text_fallback=body_fit,
                        media_type_fallback=None,
                    )
                    return None

                raw = await _raw_for_fid(str(ch_photo)) if ch_photo else None
                if raw is None:
                    raw = photo_bytes
                if raw or ch_photo:
                    from utils.rich_message import caption_needs_rich
                    from utils.telegram_rich_send import (
                        buffered_item,
                        file_id_item,
                        send_rich_media_post,
                    )

                    if caption_needs_rich(cap0 or "", has_media=True):
                        news_bytes = raw
                        if news_bytes:
                            news_bytes = await _watermarked_photo_for_channel(
                                channel_id,
                                f"news:{ch_photo or 'bytes'}",
                                news_bytes,
                                owner_user_id=owner_user_id,
                                extras=extras,
                                wm_cache=wm_cache,
                                wm_lock=wm_lock,
                            )
                        rich_items = (
                            [
                                buffered_item(
                                    "photo",
                                    news_bytes,
                                    "news.jpg",
                                    has_spoiler=has_spoiler_flag,
                                )
                            ]
                            if news_bytes
                            else [
                                file_id_item(
                                    "photo",
                                    str(ch_photo),
                                    has_spoiler=has_spoiler_flag,
                                )
                            ]
                        )
                        rich = await send_rich_media_post(
                            bot,
                            int(channel_id),
                            text_html=cap0 or "",
                            items=rich_items,
                            reply_markup=reply_markup,
                            disable_notification=reply_kw.get("disable_notification"),
                            reply_to_message_id=reply_kw.get("reply_to_message_id"),
                        )
                        if rich is not None:
                            await _record_async(
                                int(channel_id),
                                rich,
                                post_text_fallback=cap0 or "",
                                media_type_fallback="photo",
                            )
                            return None

                cap_photo = (
                    fit_telegram_html(cap0, TELEGRAM_CAPTION_HTML_MAX) if cap0 else ""
                )
                if raw:
                    news_key = (
                        f"news:{ch_photo or 'bytes'}" if ch_photo else "news:bytes"
                    )
                    out_bytes = await _watermarked_photo_for_channel(
                        channel_id,
                        news_key,
                        raw,
                        owner_user_id=owner_user_id,
                        extras=extras,
                        wm_cache=wm_cache,
                        wm_lock=wm_lock,
                    )
                    try:
                        msg_out = await bot.send_photo(
                            int(channel_id),
                            photo=BufferedInputFile(out_bytes, filename="news.jpg"),
                            caption=cap_photo if cap_photo else None,
                            parse_mode="HTML" if cap_photo else None,
                            reply_markup=reply_markup,
                            **reply_kw,
                            **spoiler_kw,
                        )
                    except Exception:
                        # Caption HTML can fail — retry as one photo+plain caption.
                        plain = re.sub(r"<[^>]+>", "", cap_photo or "")[:1024]
                        msg_out = await bot.send_photo(
                            int(channel_id),
                            photo=BufferedInputFile(out_bytes, filename="news.jpg"),
                            caption=plain or None,
                            reply_markup=reply_markup,
                            **reply_kw,
                            **spoiler_kw,
                        )
                elif ch_photo:
                    try:
                        msg_out = await bot.send_photo(
                            int(channel_id),
                            photo=str(ch_photo),
                            caption=cap_photo if cap_photo else None,
                            parse_mode="HTML" if cap_photo else None,
                            reply_markup=reply_markup,
                            **reply_kw,
                            **spoiler_kw,
                        )
                    except Exception:
                        plain = re.sub(r"<[^>]+>", "", cap_photo or "")[:1024]
                        msg_out = await bot.send_photo(
                            int(channel_id),
                            photo=str(ch_photo),
                            caption=plain or None,
                            reply_markup=reply_markup,
                            **reply_kw,
                            **spoiler_kw,
                        )
                else:
                    body_fit = (
                        fit_telegram_html(cap0, TELEGRAM_MESSAGE_HTML_MAX)
                        if cap0
                        else "Новина"
                    )
                    msg_out = await bot.send_message(
                        int(channel_id),
                        body_fit,
                        parse_mode="HTML",
                        link_preview_options=LINK_PREVIEW_DISABLED,
                        reply_markup=reply_markup,
                        **reply_kw,
                    )
                    await _record_async(
                        int(channel_id),
                        msg_out,
                        post_text_fallback=body_fit,
                        media_type_fallback=None,
                    )
                    return None

                await _record_async(
                    int(channel_id),
                    msg_out,
                    post_text_fallback=cap_photo,
                    media_type_fallback="photo",
                )
                return None
            except Exception:
                logger.exception("publish_news_api to channel %s", channel_id)
                return int(channel_id)

    results = await asyncio.gather(
        *[_publish_one(int(cid)) for cid in target_channel_ids],
        return_exceptions=True,
    )
    for cid, res in zip(target_channel_ids, results):
        if isinstance(res, Exception):
            logger.exception("publish_news gather ch=%s: %s", cid, res)
            failed.append(int(cid))
        elif res is not None:
            failed.append(int(res))
    return failed, published


async def resolve_news_photo_bytes(
    bot: Bot,
    extras: dict,
) -> tuple[bytes | None, str | None]:
    """Return (bytes, file_id) for news pending extras."""
    replaced = extras.get("replaced_photo_file_id")
    if replaced:
        fid = str(replaced)
        raw = await _download_bot_file_bytes(bot, fid)
        return raw, fid

    stored = extras.get("news_photo_file_id")
    if stored:
        fid = str(stored)
        raw = await _download_bot_file_bytes(bot, fid)
        return raw, fid

    url = extras.get("news_image_url")
    if isinstance(url, str) and url.startswith("http"):
        try:
            from utils.copy_utils.external_news_deliver import download_image_bytes

            raw = await download_image_bytes(url)
            if raw:
                return raw, None
        except Exception:
            logger.exception("resolve_news_photo_bytes url download")
    return None, None


def build_news_schedule_payload(
    *,
    news_text_html: str,
    channel_id: int,
    strip_media: bool,
    photo_file_id: str | None,
    owner_user_id: int | None = None,
    extras: dict | None = None,
    format_channel: bool = True,
) -> dict:
    from utils.post_utils import url_buttons_to_storage
    from utils.reply_utils import reply_settings_from_extras

    extras = extras or {}
    settings: dict = {}
    if extras.get("has_spoiler"):
        settings["has_spoiler"] = True
    if isinstance(extras.get("watermark_override"), dict):
        settings["watermark_override"] = extras["watermark_override"]
    reply_cfg = reply_settings_from_extras(extras)
    if reply_cfg:
        settings["reply_to"] = reply_cfg
    url_buttons = url_buttons_to_storage(extras.get("url_buttons"))

    from utils.copy_utils.external_news_deliver import strip_news_source_footer

    base = strip_news_source_footer(news_text_html or "")
    if owner_user_id is not None:
        if format_channel:
            cap0 = mirror_caption_for_target(
                base, channel_id, int(owner_user_id), extras=extras
            )
            settings["skip_channel_format"] = True
        else:
            cap0 = mirror_strip_merge_captions(
                base, channel_id, int(owner_user_id), extras=extras
            )
    else:
        if format_channel:
            from utils.channel_caption_format import strip_foreign_premium_emoji_html

            cap0 = mirror_format_caption_html(
                strip_foreign_premium_emoji_html(base or ""), channel_id
            )
        else:
            cap0 = base or ""
        if format_channel:
            settings["skip_channel_format"] = True
    if strip_media or not photo_file_id:
        return {
            "text": cap0,
            "media_files": [],
            "url_buttons": url_buttons,
            "settings": settings,
        }
    return {
        "text": cap0,
        "media_files": [
            {
                "type": "photo",
                "file_id": str(photo_file_id),
                "caption": cap0,
            }
        ],
        "url_buttons": url_buttons,
        "settings": settings,
    }
