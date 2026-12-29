"""Telethon monitor: donor channel posts → preview group via Bot API."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from telethon import events, utils

from database_functions.copy_mirror_db import (
    insert_copy_mirror_pending_publish,
    list_active_mirror_donor_channel_ids,
    max_seen_mirror_message_id,
    merge_copy_mirror_pending_extras,
    min_seen_mirror_message_id,
    mirror_route_claimed,
    mirror_routes_for_donor_channel,
    release_mirror_route_claim,
    set_copy_mirror_pending_publish_status,
    try_claim_mirror_route,
)
from keyboards.client_keyboards.copy_mirror_keyboards import get_mirror_pending_ui_keyboard

from utils.telegram_link_preview import LINK_PREVIEW_DISABLED

from .copy_mirror_bot_delivery import MirrorBotDelivery
from .mirror_flow import mirror_confirmation_html
from .mirror_owner_notify import (
    is_mirror_dest_unreachable,
    notify_mirror_destination_unreachable,
)
from .telethon_copy_client import get_telethon_client

logger = logging.getLogger(__name__)

# Якщо Telethon пропустив update, підхоплюємо пости за останні години.
_CATCHUP_LOOKBACK = timedelta(hours=12)
_CATCHUP_PAGE = 50
_CATCHUP_MAX_MESSAGES = 250


def _message_utc(msg) -> datetime | None:
    dt = getattr(msg, "date", None)
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def group_recent_donor_posts(messages: list, cutoff: datetime) -> list[list]:
    """Зібрати свіжі channel posts у альбоми, від старих до нових."""
    posts = []
    for msg in messages or []:
        if msg is None:
            continue
        if not getattr(msg, "post", False):
            continue
        if getattr(msg, "action", None) is not None:
            continue
        posted = _message_utc(msg)
        if posted is not None and posted < cutoff:
            continue
        posts.append(msg)
    posts.sort(key=lambda item: int(item.id))

    groups: list[list] = []
    album: list = []
    album_id = None
    for msg in posts:
        grouped_id = getattr(msg, "grouped_id", None)
        if grouped_id:
            if album and album_id == grouped_id:
                album.append(msg)
                continue
            if album:
                groups.append(album)
            album = [msg]
            album_id = grouped_id
            continue
        if album:
            groups.append(album)
            album = []
            album_id = None
        groups.append([msg])
    if album:
        groups.append(album)
    return groups


def catchup_route_wants_post(
    last_seen: int | None,
    min_seen: int | None,
    claimed: bool,
    first_mid: int,
) -> bool:
    """Чи треба доставити пост у маршрут під час catch-up.

    Новіший за хвіст — так. Дірка між уже взятими постами — теж так.
    Маршрут без історії старі пости не відіграє: їх закриває realtime.
    """
    if last_seen is None or claimed:
        return False
    if first_mid > int(last_seen):
        return True
    return min_seen is not None and first_mid >= int(min_seen)


def route_accepts_incoming_post(
    last_seen: int | None,
    min_seen: int | None,
    claimed: bool,
    first_mid: int,
) -> bool:
    """Realtime і catch-up: новий хвіст або ще не взята дірка після старту маршруту."""
    if claimed:
        return False
    if last_seen is None:
        return True
    if first_mid > int(last_seen):
        return True
    return min_seen is not None and first_mid >= int(min_seen)


def _catchup_route_needs_post(donor_id: int, first_mid: int, routes: list[tuple]) -> bool:
    """Підхопити новий пост або дірку, яку realtime пропустив."""
    for owner_uid, sc_type, sc_id, _dest, _title in routes:
        last_seen = max_seen_mirror_message_id(
            donor_id, int(owner_uid), str(sc_type), int(sc_id)
        )
        min_seen = min_seen_mirror_message_id(
            donor_id, int(owner_uid), str(sc_type), int(sc_id)
        )
        claimed = mirror_route_claimed(
            donor_id, int(first_mid), int(owner_uid), str(sc_type), int(sc_id)
        )
        if catchup_route_wants_post(last_seen, min_seen, claimed, int(first_mid)):
            return True
    return False


async def _load_recent_donor_messages(client, donor_id: int, cutoff: datetime) -> list:
    """Останні пости донора до межі lookback, сторінками."""
    collected: list = []
    offset_id = 0
    while len(collected) < _CATCHUP_MAX_MESSAGES:
        raw = await client.get_messages(
            int(donor_id),
            limit=_CATCHUP_PAGE,
            offset_id=offset_id,
        )
        batch = list(raw) if raw is not None else []
        if not batch:
            break
        seen_ids = {int(getattr(item, "id", 0) or 0) for item in collected}
        for item in batch:
            mid = int(getattr(item, "id", 0) or 0)
            if mid and mid not in seen_ids:
                collected.append(item)
                seen_ids.add(mid)
        oldest = min(batch, key=lambda item: int(item.id))
        offset_id = int(oldest.id)
        posted = _message_utc(oldest)
        if posted is not None and posted < cutoff:
            break
        if len(batch) < _CATCHUP_PAGE:
            break
    return collected


class CopyMirrorMonitor:
    """Registers Telethon event handlers once per process lifetime."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._catchup_lock = asyncio.Lock()
        self._started = False
        self._bot: Bot | None = None

    @staticmethod
    def _has_any_media(tl_msgs: list) -> bool:
        for m in tl_msgs:
            if getattr(m, "photo", None) or getattr(m, "video", None):
                return True
            if getattr(m, "document", None) or getattr(m, "animation", None):
                return True
            if getattr(m, "audio", None) or getattr(m, "voice", None):
                return True
        return False

    @staticmethod
    def _first_sent_photo_message_id(sent: list) -> int | None:
        for sm in sent:
            if getattr(sm, "photo", None):
                return int(sm.message_id)
        return None

    async def start(self, bot: Bot) -> None:
        async with self._lock:
            if self._started:
                return
            client = await get_telethon_client()
            if not client:
                logger.warning(
                    "Copy mirror monitor: Telethon не активний — моніторинг вимкнено."
                )
                return

            async def on_album(ev: events.Album.Event):
                try:
                    await self._handle_incoming(bot, client, list(ev.messages))
                except Exception:
                    logger.exception("copy mirror album handler")

            async def on_new(ev: events.NewMessage.Event):
                try:
                    msg = ev.message
                    if getattr(msg, "grouped_id", None):
                        return
                    if not getattr(msg, "post", False):
                        return
                    if getattr(msg, "action", None) is not None:
                        return
                    await self._handle_incoming(bot, client, [msg])
                except Exception:
                    logger.exception("copy mirror newmessage handler")

            client.add_event_handler(on_album, events.Album(chats=None))
            client.add_event_handler(on_new, events.NewMessage(chats=None))
            self._bot = bot
            self._started = True
            logger.info("Copy mirror monitor: обробники подій увімкнено.")

    async def stop(self) -> None:
        async with self._lock:
            self._started = False
            self._bot = None
            logger.info("Copy mirror monitor: stopped.")

    async def catch_up_missed(self, bot: Bot | None = None) -> None:
        """Доставити пости донорів, які realtime-монітор не отримав."""
        bot = bot or self._bot
        if bot is None or not self._started:
            return
        if self._catchup_lock.locked():
            return
        async with self._catchup_lock:
            client = await get_telethon_client()
            if not client:
                return
            cutoff = datetime.now(timezone.utc) - _CATCHUP_LOOKBACK
            for donor_id in list_active_mirror_donor_channel_ids():
                try:
                    messages = await _load_recent_donor_messages(
                        client, int(donor_id), cutoff
                    )
                except Exception:
                    logger.exception("copy mirror catch-up read failed donor=%s", donor_id)
                    continue
                routes = mirror_routes_for_donor_channel(int(donor_id))
                for group in group_recent_donor_posts(messages, cutoff):
                    first_mid = min(int(msg.id) for msg in group)
                    if not _catchup_route_needs_post(int(donor_id), first_mid, routes):
                        continue
                    try:
                        await self._handle_incoming(bot, client, group)
                    except Exception:
                        logger.exception(
                            "copy mirror catch-up deliver failed donor=%s mid=%s",
                            donor_id,
                            getattr(group[0], "id", None),
                        )

    async def _handle_incoming(self, bot: Bot, client, messages: list) -> None:
        if not messages:
            return
        msg0 = messages[0]
        if not getattr(msg0, "post", False):
            return
        if getattr(msg0, "action", None) is not None:
            return

        posted = _message_utc(msg0)
        if posted is not None and posted < datetime.now(timezone.utc) - _CATCHUP_LOOKBACK:
            return

        donor_chat_id = utils.get_peer_id(msg0.peer_id)
        mids = sorted(int(m.id) for m in messages)
        first_mid = min(mids)

        routes = mirror_routes_for_donor_channel(int(donor_chat_id))
        if not routes:
            return

        tl_msgs = await client.get_messages(donor_chat_id, ids=mids)
        if tl_msgs is None:
            return
        if not isinstance(tl_msgs, list):
            tl_msgs = [tl_msgs]
        tl_msgs = sorted([m for m in tl_msgs if m is not None], key=lambda x: x.id)
        if len(tl_msgs) != len(mids):
            logger.warning(
                "copy mirror: кількість завантажених повідомлень не збігається %s vs %s",
                len(tl_msgs),
                len(mids),
            )
            return

        for owner_uid, sc_type, sc_id, dest_gid, donor_title in routes:
            last_seen = max_seen_mirror_message_id(
                int(donor_chat_id), int(owner_uid), str(sc_type), int(sc_id)
            )
            min_seen = min_seen_mirror_message_id(
                int(donor_chat_id), int(owner_uid), str(sc_type), int(sc_id)
            )
            claimed = mirror_route_claimed(
                int(donor_chat_id), first_mid, int(owner_uid), str(sc_type), int(sc_id)
            )
            # Уже взятий пост не шлемо повторно. Дірку після старту маршруту доставляємо.
            if not route_accepts_incoming_post(
                last_seen, min_seen, claimed, first_mid
            ):
                continue
            if not try_claim_mirror_route(
                int(donor_chat_id), first_mid, owner_uid, sc_type, sc_id
            ):
                continue

            pk = insert_copy_mirror_pending_publish(
                owner_user_id=owner_uid,
                scope_type=sc_type,
                scope_id=sc_id,
                donor_channel_id=donor_chat_id,
                donor_title=donor_title,
                message_ids=mids,
                destination_group_id=dest_gid,
            )
            try:
                from database_functions.channels_db import (
                    get_mirror_publish_target_channel_ids,
                )

                targets = get_mirror_publish_target_channel_ids(
                    int(owner_uid), str(sc_type), int(sc_id)
                )
                wm_channel_id = int(targets[0]) if targets else None
                sent = await MirrorBotDelivery(bot, client).deliver(
                    dest_chat_id=dest_gid,
                    messages=tl_msgs,
                    extra_markup=None,
                    attach_markup_to_media=False,
                    wm_owner_id=int(owner_uid) if wm_channel_id else None,
                    wm_channel_id=wm_channel_id,
                    wm_extras={
                        "_donor_channel_id": int(donor_chat_id),
                        "_blacklist_scope_type": str(sc_type),
                        "_blacklist_scope_id": int(sc_id),
                    },
                )
            except Exception as exc:
                logger.exception(
                    "deliver mirror preview pending_id=%s dest=%s err=%s: %s",
                    pk,
                    dest_gid,
                    type(exc).__name__,
                    exc,
                )
                unreachable = is_mirror_dest_unreachable(exc)
                if unreachable:
                    await notify_mirror_destination_unreachable(
                        bot,
                        owner_user_id=owner_uid,
                        destination_group_id=int(dest_gid),
                        donor_title=donor_title,
                        scope_type=sc_type,
                        scope_id=int(sc_id),
                    )
                set_copy_mirror_pending_publish_status(pk, "failed")
                # Недоступний чат не відкриваємо знову на кожному catch-up.
                if not unreachable:
                    release_mirror_route_claim(
                        int(donor_chat_id), first_mid, owner_uid, sc_type, sc_id
                    )
                continue

            is_album = len(tl_msgs) > 1
            has_any = self._has_any_media(tl_msgs)
            has_photo_single = len(tl_msgs) == 1 and bool(
                getattr(tl_msgs[0], "photo", None)
            )
            photo_mid = (
                self._first_sent_photo_message_id(sent) if has_photo_single else None
            )
            if has_photo_single and photo_mid is None and sent:
                photo_mid = int(getattr(sent[0], "message_id", 0) or 0) or None
            from utils.media_meta import message_has_media_spoiler

            donor_spoiler = any(message_has_media_spoiler(m) for m in tl_msgs)
            me = await bot.get_me()
            bot_uname = (me.username or "").strip().lstrip("@") or None
            kb = get_mirror_pending_ui_keyboard(
                pk,
                has_any_media=has_any,
                has_photo_single=has_photo_single,
                photo_message_id=photo_mid,
                is_media_group=is_album,
                bot_username=bot_uname,
                has_spoiler=donor_spoiler,
            )
            try:
                preview_ids = [
                    int(getattr(m, "message_id"))
                    for m in sent
                    if getattr(m, "message_id", None) is not None
                ]
                content_mid = photo_mid or (preview_ids[0] if preview_ids else None)
                ui = await bot.send_message(
                    chat_id=int(dest_gid),
                    text=mirror_confirmation_html(
                        owner_uid=owner_uid,
                        donor_title=donor_title,
                        donor_chat_id=int(donor_chat_id),
                        posted_at=msg0.date,
                        scope_type=sc_type,
                        scope_id=sc_id,
                        original_message_id=first_mid,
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
                from utils.telegram_rich_send import (
                    message_was_sent_rich,
                    rich_refs_from_messages,
                )

                rich_refs = rich_refs_from_messages(sent)
                preview_rich = any(message_was_sent_rich(item) for item in sent)
                merge_copy_mirror_pending_extras(
                    pk,
                    {
                        "confirmation_message_id": int(ui.message_id),
                        "preview_photo_message_id": photo_mid,
                        "is_media_group_preview": is_album,
                        "preview_message_ids": preview_ids,
                        "has_spoiler": donor_spoiler,
                        "preview_rich": preview_rich,
                        "preview_rich_media": rich_refs if preview_rich else [],
                    },
                )
            except Exception as exc:
                logger.exception("mirror UI message pending_id=%s", pk)
                unreachable = is_mirror_dest_unreachable(exc)
                if unreachable:
                    await notify_mirror_destination_unreachable(
                        bot,
                        owner_user_id=owner_uid,
                        destination_group_id=int(dest_gid),
                        donor_title=donor_title,
                        scope_type=sc_type,
                        scope_id=int(sc_id),
                    )
                # Drop orphan preview (no approve keyboard) and free the route
                # so the same donor post can be re-delivered on a later tick.
                for mid in preview_ids:
                    try:
                        await bot.delete_message(int(dest_gid), int(mid))
                    except Exception:
                        pass
                set_copy_mirror_pending_publish_status(pk, "failed")
                if not unreachable:
                    release_mirror_route_claim(
                        int(donor_chat_id), first_mid, owner_uid, sc_type, sc_id
                    )
                continue


copy_mirror_monitor = CopyMirrorMonitor()


async def start_copy_mirror_monitor(bot: Bot) -> None:
    await copy_mirror_monitor.start(bot)
    try:
        await copy_mirror_monitor.catch_up_missed(bot)
    except Exception:
        logger.exception("copy mirror catch-up on start failed")


async def poll_copy_mirror_catchup(bot: Bot) -> None:
    await copy_mirror_monitor.catch_up_missed(bot)


async def stop_copy_mirror_monitor() -> None:
    await copy_mirror_monitor.stop()
