"""Shared approve-chat delivery for GEO / RSS / Threads news items."""

from __future__ import annotations

import html
import logging
import re
from typing import Any

import httpx
from aiogram import Bot
from aiogram.types import BufferedInputFile

from database_functions.copy_mirror_db import (
    insert_copy_mirror_pending_publish,
    merge_copy_mirror_pending_extras,
    set_copy_mirror_pending_publish_status,
)
from keyboards.client_keyboards.copy_mirror_keyboards import get_mirror_pending_ui_keyboard
from utils.copy_utils.mirror_flow import mirror_confirmation_html
from utils.telegram_link_preview import LINK_PREVIEW_DISABLED

logger = logging.getLogger(__name__)

_CAPTION_LIMIT = 1024
_MESSAGE_LIMIT = 4096
_MIN_IMAGE_BYTES = 2_000
_UA = (
    "Mozilla/5.0 (compatible; SkyPostBot/1.0; +https://t.me/) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


async def download_image_bytes(url: str) -> bytes | None:
    if not url or not str(url).startswith("http"):
        return None
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(str(url), headers={"User-Agent": _UA})
            if resp.status_code != 200 or not resp.content:
                return None
            raw = resp.content
            if len(raw) < _MIN_IMAGE_BYTES:
                return None
            ctype = (resp.headers.get("content-type") or "").lower()
            # Some CDNs omit/lie about content-type — accept JPEG/PNG magic too.
            if ctype and not any(
                x in ctype for x in ("image/", "octet-stream", "binary")
            ):
                if not (
                    raw[:3] == b"\xff\xd8\xff"
                    or raw[:8] == b"\x89PNG\r\n\x1a\n"
                    or raw[:4] == b"RIFF"
                ):
                    return None
            return raw
    except Exception:
        logger.exception("external news image download failed url=%s", (url or "")[:120])
    return None


async def download_first_image(urls: list[str] | None) -> tuple[bytes | None, str | None]:
    """Try several image URLs; return (bytes, winning_url)."""
    seen: set[str] = set()
    for raw_url in urls or []:
        url = (raw_url or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        data = await download_image_bytes(url)
        if data:
            return data, url
    return None, None


def _normalize_body(title: str, body: str) -> str:
    body = (body or "").strip()
    title = (title or "").strip()
    if not body:
        return ""
    # collapse whitespace / drop title duplicate as first line
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    body = re.sub(r"[ \t]{2,}", " ", body)
    if title:
        low_t, low_b = title.lower(), body.lower()
        if low_b.startswith(low_t):
            body = body[len(title) :].lstrip(" \n\r\t.-–—:")
        elif low_b.split("\n", 1)[0].strip().lower() == low_t:
            body = body.split("\n", 1)[1].lstrip() if "\n" in body else ""
    return body.strip()


def truncate_html_plain(text: str, limit: int) -> str:
    """Truncate HTML built from escaped plain fragments without breaking tags."""
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - 1)]
    # don't end inside an entity
    amp = cut.rfind("&")
    if amp != -1 and ";" not in cut[amp:]:
        cut = cut[:amp]
    # close a dangling open tag start
    lt = cut.rfind("<")
    gt = cut.rfind(">")
    if lt > gt:
        cut = cut[:lt]
    return cut.rstrip() + "…"


def format_news_source_line_html(
    *,
    source_name: str,
    url: str | None = None,
    kind: str = "rss",
    is_partial: bool = False,
) -> str:
    """Source attribution for the approve confirmation only (not for the published post)."""
    source_name = (source_name or "Джерело").strip()
    icon = "🧵" if kind == "threads" else "📰"
    line = f"{icon} {html.escape(source_name)}"
    if url:
        label = "пост" if kind == "threads" else "джерело"
        line += f' · <a href="{html.escape(url, quote=True)}">{label}</a>'
    if is_partial:
        line += " · <i>лише заголовок/анонс</i>"
    return line


_SOURCE_FOOTER_RE = re.compile(
    r"(?:\n\n)+(?:📰|🧵)\s+[^\n]*(?:джерело|пост)?[^\n]*\s*$",
    re.IGNORECASE,
)


def strip_news_source_footer(html_text: str) -> str:
    """Remove legacy source footers from stored news_text before publish."""
    text = (html_text or "").rstrip()
    cleaned = _SOURCE_FOOTER_RE.sub("", text).rstrip()
    return cleaned or text


def format_external_news_html(
    *,
    title: str,
    body: str,
    source_name: str = "",
    url: str | None = None,
    is_partial: bool = False,
    kind: str = "rss",
) -> str:
    """Post body only — source line belongs in the confirmation message."""
    del source_name, url, is_partial, kind  # kept for call-site compatibility
    title = (title or "").strip()
    body = _normalize_body(title, body)
    parts: list[str] = []
    if title:
        parts.append(f"<b>{html.escape(title)}</b>")
    if body:
        parts.append(html.escape(body[:3500]))
    return "\n\n".join(parts) if parts else "Новина"


def fit_news_caption(full_html: str, *, title: str = "") -> str:
    """Fit news HTML into a single Telegram photo caption (never split to 2 msgs)."""
    from utils.copy_utils.copy_mirror_bot_delivery import (
        TELEGRAM_CAPTION_HTML_MAX,
        fit_telegram_html,
        plain_text_utf16_len,
    )

    text = (full_html or "").strip()
    if not text:
        title = (title or "").strip()
        return f"<b>{html.escape(title)}</b>" if title else "Новина"
    limit = TELEGRAM_CAPTION_HTML_MAX
    if plain_text_utf16_len(text) <= limit:
        return text
    fitted = fit_telegram_html(text, limit)
    if fitted:
        return fitted
    return truncate_html_plain(text, limit)


async def deliver_external_news_to_approve(
    bot: Bot,
    *,
    owner_uid: int,
    scope_type: str,
    scope_id: int,
    news_chat_id: int,
    donor_chat_id: int,
    donor_title: str,
    text_html: str,
    image_url: str | None = None,
    image_bytes: bytes | None = None,
    image_urls: list[str] | None = None,
    extras: dict[str, Any] | None = None,
    fingerprint_mid: int = 0,
    title: str | None = None,
    source_name: str | None = None,
    article_url: str | None = None,
) -> bool:
    """Send ONE preview (photo+caption or text) + approve keyboard into news_chat_id."""
    text = strip_news_source_footer((text_html or "").strip() or "Новина")
    if len(text) > _MESSAGE_LIMIT:
        text = truncate_html_plain(text, _MESSAGE_LIMIT)

    kind = "rss"
    if extras and extras.get("news_source_kind") == "threads":
        kind = "threads"
    elif (donor_title or "").lower().startswith("threads"):
        kind = "threads"

    src_name = (source_name or "").strip()
    if not src_name:
        # donor_title often "RSS · УНІАН" / "Threads · @user"
        raw_title = (donor_title or "").strip()
        for prefix in ("RSS · ", "Threads · ", "GEO · "):
            if raw_title.startswith(prefix):
                src_name = raw_title[len(prefix) :].strip()
                break
        src_name = src_name or raw_title or "Джерело"
    article_url = article_url or (extras or {}).get("news_article_url")
    is_partial = bool((extras or {}).get("news_is_partial"))

    pk = insert_copy_mirror_pending_publish(
        owner_user_id=owner_uid,
        scope_type=scope_type,
        scope_id=scope_id,
        donor_channel_id=int(donor_chat_id),
        donor_title=donor_title,
        message_ids=[int(fingerprint_mid) or abs(hash(text)) % 10_000_000],
        destination_group_id=int(news_chat_id),
    )

    preview_ids: list[int] = []
    photo_mid = None
    news_photo_file_id = None
    used_image_url = image_url if isinstance(image_url, str) else None

    raw = image_bytes
    if raw is not None and len(raw) < _MIN_IMAGE_BYTES:
        raw = None
    if raw is None:
        candidates: list[str] = []
        if image_url:
            candidates.append(str(image_url))
        for u in image_urls or []:
            if u and str(u) not in candidates:
                candidates.append(str(u))
        raw, won = await download_first_image(candidates)
        if won:
            used_image_url = won

    # Always one content message: photo+caption together, or text alone.
    caption = fit_news_caption(text, title=title or "")
    preview_rich = False
    preview_rich_media: list = []

    try:
        if raw:
            from utils.rich_message import caption_needs_rich
            from utils.telegram_rich_send import (
                buffered_item,
                rich_refs_from_message,
                send_rich_media_post,
            )

            if caption_needs_rich(text, has_media=True):
                rich = await send_rich_media_post(
                    bot,
                    int(news_chat_id),
                    text_html=text,
                    items=[buffered_item("photo", raw, "news.jpg")],
                )
                if rich is not None:
                    sent = rich
                    preview_ids.append(int(sent.message_id))
                    photo_mid = int(sent.message_id)
                    preview_rich = True
                    preview_rich_media = rich_refs_from_message(sent)
                    if preview_rich_media:
                        news_photo_file_id = preview_rich_media[0].get("file_id")
                    raw = raw  # keep photo path from falling through
            if not preview_rich:
                try:
                    sent = await bot.send_photo(
                        chat_id=int(news_chat_id),
                        photo=BufferedInputFile(raw, filename="news.jpg"),
                        caption=caption,
                        parse_mode="HTML",
                    )
                    preview_ids.append(int(sent.message_id))
                    photo_mid = int(sent.message_id)
                    if getattr(sent, "photo", None):
                        news_photo_file_id = sent.photo[-1].file_id
                except Exception:
                    logger.warning(
                        "photo+caption failed pending_id=%s — retry plain caption",
                        pk,
                        exc_info=True,
                    )
                    try:
                        plain_cap = truncate_html_plain(
                            re.sub(r"<[^>]+>", "", caption), _CAPTION_LIMIT
                        )
                        sent = await bot.send_photo(
                            chat_id=int(news_chat_id),
                            photo=BufferedInputFile(raw, filename="news.jpg"),
                            caption=plain_cap or None,
                        )
                        preview_ids.append(int(sent.message_id))
                        photo_mid = int(sent.message_id)
                        if getattr(sent, "photo", None):
                            news_photo_file_id = sent.photo[-1].file_id
                    except Exception:
                        logger.warning(
                            "photo deliver failed pending_id=%s — fallback to text",
                            pk,
                            exc_info=True,
                        )
                        raw = None

        if not raw and not preview_rich:
            sent = await bot.send_message(
                chat_id=int(news_chat_id),
                text=text,
                parse_mode="HTML",
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
            preview_ids.append(int(sent.message_id))
    except Exception:
        logger.exception("deliver external news body failed pending_id=%s", pk)
        set_copy_mirror_pending_publish_status(pk, "failed")
        return False

    me = await bot.get_me()
    bot_uname = (me.username or "").strip().lstrip("@") or None
    kb = get_mirror_pending_ui_keyboard(
        pk,
        has_any_media=bool(photo_mid),
        has_photo_single=bool(photo_mid),
        photo_message_id=photo_mid,
        is_media_group=False,
        bot_username=bot_uname,
        has_spoiler=False,
        is_from_news_api=True,
    )
    content_mid = photo_mid or (preview_ids[0] if preview_ids else None)
    try:
        ui = await bot.send_message(
            chat_id=int(news_chat_id),
            text=mirror_confirmation_html(
                owner_uid=owner_uid,
                donor_title=donor_title,
                donor_chat_id=int(donor_chat_id),
                posted_at=None,
                scope_type=scope_type,
                scope_id=scope_id,
                is_from_news_api=True,
                source_name=src_name,
                source_url=str(article_url) if article_url else None,
                news_kind=kind,
                is_partial=is_partial,
            ),
            parse_mode="HTML",
            link_preview_options=LINK_PREVIEW_DISABLED,
            reply_markup=kb,
            **(
                {"reply_to_message_id": int(content_mid)}
                if content_mid is not None
                else {}
            ),
        )
        # Extras first, then authoritative delivery fields (never clobber photo/ids).
        payload: dict[str, Any] = {}
        if extras:
            payload.update(extras)
        payload.update(
            {
                "confirmation_message_id": int(ui.message_id),
                "preview_photo_message_id": photo_mid,
                "is_media_group_preview": False,
                "preview_message_ids": preview_ids,
                "is_from_news_api": True,
                "news_text": text,
                "news_image_url": used_image_url,
                "news_photo_file_id": news_photo_file_id,
                "news_source_name": src_name,
                "news_article_url": str(article_url) if article_url else None,
                "news_source_kind": kind,
                "news_is_partial": is_partial,
                "preview_rich": preview_rich,
                "preview_rich_media": preview_rich_media,
            }
        )
        merge_copy_mirror_pending_extras(pk, payload)
    except Exception:
        logger.exception("deliver external news UI failed pending_id=%s", pk)
        # Avoid orphan content without keyboard + duplicate on next poll.
        for mid in preview_ids:
            try:
                await bot.delete_message(int(news_chat_id), int(mid))
            except Exception:
                pass
        set_copy_mirror_pending_publish_status(pk, "failed")
        return False
    return True
