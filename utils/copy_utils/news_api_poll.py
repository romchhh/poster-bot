"""Poll ODB News API and deliver items into the scope news chat (approve UI)."""

from __future__ import annotations

import logging
import os

import httpx
from aiogram import Bot
from aiogram.types import BufferedInputFile

from database_functions.copy_mirror_db import (
    insert_copy_mirror_pending_publish,
    merge_copy_mirror_pending_extras,
)
from database_functions.copy_mirror_news_db import (
    count_seen_last_days,
    list_active_news_api_scopes,
    mark_news_seen,
    news_already_seen,
    update_scope_news_last_checked,
)
from keyboards.client_keyboards.copy_mirror_keyboards import get_mirror_pending_ui_keyboard
from utils.copy_utils.mirror_flow import mirror_confirmation_html
from utils.telegram_link_preview import LINK_PREVIEW_DISABLED
from utils.news_api import (
    NEWS_API_PSEUDO_DONOR_CHAT_ID,
    ODB_NEWS_FETCH_LIMIT,
    ODB_NEWS_MAX_SEND_PER_POLL,
    fetch_news_from_api,
    format_news_for_content_plan,
    get_max_published_at,
)

logger = logging.getLogger(__name__)

# Soft daily cap per scope (TZ retention / flood control)
_SOFT_DAILY = int(os.getenv("ODB_NEWS_SOFT_DAILY_LIMIT", "200") or "200")


async def _download_image(url: str) -> bytes | None:
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and resp.content:
                return resp.content
    except Exception:
        logger.exception("news image download failed url=%s", url[:120])
    return None


async def deliver_news_item_to_chat(
    bot: Bot,
    *,
    owner_uid: int,
    scope_type: str,
    scope_id: int,
    news_chat_id: int,
    formatted: dict,
) -> bool:
    from utils.copy_utils.external_news_deliver import strip_news_source_footer

    text = strip_news_source_footer(
        (formatted.get("message_text") or "").strip() or "Новина"
    )
    image_url = formatted.get("media_file_id") if formatted.get("media_type") == "photo" else None
    mid = int(formatted.get("message_id") or 0)
    donor_title = formatted.get("donor_title") or "База новин"
    source_name = ""
    source_url = None
    try:
        import json as _json

        raw = formatted.get("news_api_data")
        payload = _json.loads(raw) if isinstance(raw, str) else (raw or {})
        if isinstance(payload, dict):
            source_name = (payload.get("source") or "").strip()
            source_url = (payload.get("url") or "").strip() or None
    except Exception:
        pass
    if not source_name:
        source_name = donor_title

    pk = insert_copy_mirror_pending_publish(
        owner_user_id=owner_uid,
        scope_type=scope_type,
        scope_id=scope_id,
        donor_channel_id=NEWS_API_PSEUDO_DONOR_CHAT_ID,
        donor_title=donor_title,
        message_ids=[mid],
        destination_group_id=int(news_chat_id),
    )

    preview_ids: list[int] = []
    photo_mid = None
    news_photo_file_id = None
    preview_rich = False
    preview_rich_media = []
    try:
        if image_url and isinstance(image_url, str) and image_url.startswith("http"):
            raw = await _download_image(image_url)
            preview_rich = False
            preview_rich_media = []
            if raw:
                from utils.copy_utils.external_news_deliver import fit_news_caption
                from utils.rich_message import caption_needs_rich
                from utils.telegram_rich_send import (
                    buffered_item,
                    rich_refs_from_message,
                    send_rich_media_post,
                )

                sent = None
                if caption_needs_rich(text, has_media=True):
                    sent = await send_rich_media_post(
                        bot,
                        int(news_chat_id),
                        text_html=text,
                        items=[buffered_item("photo", raw, "news.jpg")],
                    )
                    if sent is not None:
                        preview_rich = True
                        preview_rich_media = rich_refs_from_message(sent)
                        if preview_rich_media:
                            news_photo_file_id = preview_rich_media[0].get("file_id")
                if sent is None:
                    sent = await bot.send_photo(
                        chat_id=int(news_chat_id),
                        photo=BufferedInputFile(raw, filename="news.jpg"),
                        caption=fit_news_caption(text),
                        parse_mode="HTML",
                    )
                preview_ids.append(int(sent.message_id))
                photo_mid = int(sent.message_id)
                if getattr(sent, "photo", None):
                    news_photo_file_id = sent.photo[-1].file_id
            else:
                sent = await bot.send_message(
                    chat_id=int(news_chat_id),
                    text=text,
                    parse_mode="HTML",
                    link_preview_options=LINK_PREVIEW_DISABLED,
                )
                preview_ids.append(int(sent.message_id))
        else:
            sent = await bot.send_message(
                chat_id=int(news_chat_id),
                text=text,
                parse_mode="HTML",
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
            preview_ids.append(int(sent.message_id))
    except Exception:
        logger.exception("deliver news body failed pending_id=%s", pk)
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
                donor_chat_id=NEWS_API_PSEUDO_DONOR_CHAT_ID,
                posted_at=None,
                scope_type=scope_type,
                scope_id=scope_id,
                is_from_news_api=True,
                source_name=source_name,
                source_url=source_url,
                news_kind="geo",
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
        merge_copy_mirror_pending_extras(
            pk,
            {
                "confirmation_message_id": int(ui.message_id),
                "preview_photo_message_id": photo_mid,
                "is_media_group_preview": False,
                "preview_message_ids": preview_ids,
                "is_from_news_api": True,
                "news_text": text,
                "news_image_url": image_url if isinstance(image_url, str) else None,
                "news_photo_file_id": news_photo_file_id,
                "preview_rich": preview_rich,
                "preview_rich_media": preview_rich_media,
                "news_donor_id": formatted.get("donor_id"),
                "news_api_data": formatted.get("news_api_data"),
                "news_source_name": source_name,
                "news_article_url": source_url,
                "news_source_kind": "geo",
            },
        )
    except Exception:
        logger.exception("deliver news UI failed pending_id=%s", pk)
        return False
    return True


async def poll_news_api_and_deliver(bot: Bot) -> None:
    scopes = list_active_news_api_scopes()
    if not scopes:
        return

    for scope in scopes:
        user_id = scope["user_id"]
        scope_type = scope["scope_type"]
        scope_id = scope["scope_id"]
        geos = scope["selected_geos"]
        news_chat_id = scope["news_chat_id"]
        last_checked = scope.get("last_checked_at")

        try:
            items = await fetch_news_from_api(
                geos=geos,
                limit=ODB_NEWS_FETCH_LIMIT,
                last_checked_at=last_checked,
            )
        except Exception:
            logger.exception("fetch news failed scope=%s:%s", scope_type, scope_id)
            continue

        if not items:
            continue

        if _SOFT_DAILY > 0:
            today_count = count_seen_last_days(scope_type, scope_id, days=1)
            if today_count >= _SOFT_DAILY:
                logger.info(
                    "News API soft daily limit reached scope=%s:%s (%s)",
                    scope_type,
                    scope_id,
                    today_count,
                )
                continue

        sorted_news = sorted(items, key=lambda x: x.get("published_at") or "")
        cap = max(1, ODB_NEWS_MAX_SEND_PER_POLL)
        if _SOFT_DAILY > 0:
            remaining = max(0, _SOFT_DAILY - count_seen_last_days(scope_type, scope_id, days=1))
            cap = min(cap, remaining) if remaining else 0
        if cap <= 0:
            continue
        handled = []
        sent = 0
        for news_item in sorted_news:
            if sent >= cap:
                break
            formatted = format_news_for_content_plan(news_item, scope_id, user_id)
            if not formatted:
                handled.append(news_item)
                continue
            news_key = str(formatted.get("donor_id") or "")
            if not news_key or news_already_seen(scope_type, scope_id, news_key):
                handled.append(news_item)
                continue
            ok = await deliver_news_item_to_chat(
                bot,
                owner_uid=user_id,
                scope_type=scope_type,
                scope_id=scope_id,
                news_chat_id=news_chat_id,
                formatted=formatted,
            )
            if ok:
                mark_news_seen(scope_type, scope_id, news_key)
                handled.append(news_item)
                sent += 1
            else:
                break

        next_since = get_max_published_at(handled) or last_checked
        if next_since:
            update_scope_news_last_checked(user_id, scope_type, scope_id, next_since)
        if sent:
            logger.info(
                "News API: sent %s item(s) to scope %s:%s chat %s",
                sent,
                scope_type,
                scope_id,
                news_chat_id,
            )
