"""Poll RSS sources (news_pool) into per-folder approve chats."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from pathlib import Path

from aiogram import Bot

from app.paths import DATABASE_DIR
from database_functions.copy_mirror_feeds_db import (
    RSS_DEFAULT_SETTINGS,
    RSS_PSEUDO_DONOR_CHAT_ID,
    feed_already_seen,
    get_scope_rss,
    list_active_rss_scopes,
    release_feed_seen,
    try_claim_feed_seen,
)
from utils.copy_utils.external_news_deliver import (
    deliver_external_news_to_approve,
    format_external_news_html,
)

logger = logging.getLogger(__name__)

MAX_SEND_PER_SCOPE = int(os.getenv("COPY_RSS_MAX_SEND_PER_POLL", "5") or "5")
_UA_RE = re.compile(
    r"ukrain|україн|київ|kyiv|одес|харків|kharkiv|донець|лугансь|запоріж|"
    r"дніпр|дніпро|львів|lviv|микола|херсон|вінниц|черніг|сум[ии]|полтав|"
    r"zelensk|зеленськ|зсу|збройн\w*\s+сил|armed forces of ukraine|"
    r"crimea|крим|маріупол|бахмут|авдіїв|pokrovsk|покровськ|"
    r"nato.*ukrain|ukrain.*nato|russia.?ukraine|українськ\w*\s+військ",
    re.I,
)

_pool = None
_pool_lock_err: str | None = None
_pool_source_key: frozenset[str] | None = None


def _subscriber_id(user_id: int, scope_type: str, scope_id: int) -> str:
    return f"rss:{int(user_id)}:{scope_type}:{int(scope_id)}"


def _ukraine_related(title: str, body: str) -> bool:
    blob = f"{title or ''}\n{body or ''}"
    return bool(_UA_RE.search(blob))


def _selected_source_ids_from_scopes() -> frozenset[str]:
    ids: set[str] = set()
    for scope in list_active_rss_scopes():
        for sid in scope.get("selected_sources") or []:
            if sid:
                ids.add(str(sid))
    return frozenset(ids)


def get_news_pool():
    """Lazy NewsPool; sources limited to those selected by active scopes (or all)."""
    global _pool, _pool_lock_err, _pool_source_key
    wanted = _selected_source_ids_from_scopes()
    try:
        from news_pool import NewsPool, PoolSettings, default_sources, SOURCES_BY_ID
        from news_pool.service import SourceHealth

        if wanted:
            sources = [SOURCES_BY_ID[s] for s in wanted if s in SOURCES_BY_ID]
            if not sources:
                sources = default_sources()
        else:
            sources = default_sources()
        key = frozenset(s.id for s in sources)

        if _pool is not None and _pool_source_key == key:
            return _pool

        if _pool is not None:
            # Hot-swap source set without dropping the shared SQLite store.
            _pool.sources = {s.id: s for s in sources}
            for s in sources:
                _pool._health.setdefault(s.id, SourceHealth())
            _pool_source_key = key
            return _pool

        db_path = str(DATABASE_DIR / "news_pool.db")
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        settings = PoolSettings(
            poll_interval=float(os.getenv("COPY_RSS_POLL_INTERVAL_SEC", "900") or "900"),
            emit_on_first_run=False,
            max_new_per_source_per_cycle=10,
            deliver_partial=True,
        )
        _pool = NewsPool(db_path=db_path, sources=sources, settings=settings)
        _pool_source_key = key
        _pool_lock_err = None
        return _pool
    except Exception as e:
        _pool_lock_err = str(e)
        logger.exception("news_pool init failed: %s", e)
        return None


async def ensure_rss_subscriber(user_id: int, scope_type: str, scope_id: int) -> None:
    pool = get_news_pool()
    if not pool:
        return
    await pool.register_subscriber(_subscriber_id(user_id, scope_type, scope_id))


def _fingerprint(key: str) -> int:
    return abs(hash(key or "")) % 2_000_000_000


async def _deliver_article(
    bot: Bot,
    *,
    user_id: int,
    scope_type: str,
    scope_id: int,
    news_chat_id: int,
    title: str,
    body: str,
    source_name: str,
    source_id: str,
    url: str,
    image_url: str | None,
    is_partial: bool,
    article_id: str | None = None,
    seed: bool = False,
    image_urls: list[str] | None = None,
) -> bool:
    text = format_external_news_html(
        title=title or "",
        body=(body or "")[:3500],
        source_name=source_name or source_id,
        url=url,
        is_partial=is_partial,
        kind="rss",
    )
    urls: list[str] = []
    if image_url:
        urls.append(str(image_url))
    for u in image_urls or []:
        if u and str(u) not in urls:
            urls.append(str(u))
    return await deliver_external_news_to_approve(
        bot,
        owner_uid=user_id,
        scope_type=scope_type,
        scope_id=scope_id,
        news_chat_id=news_chat_id,
        donor_chat_id=RSS_PSEUDO_DONOR_CHAT_ID,
        donor_title=f"RSS · {source_name or source_id}",
        text_html=text,
        image_url=urls[0] if urls else None,
        image_urls=urls[1:] if len(urls) > 1 else None,
        extras={
            "news_source_kind": "rss",
            "news_article_id": article_id,
            "news_article_url": url,
            "news_source_id": source_id,
            "news_source_name": source_name or source_id,
            "news_is_partial": bool(is_partial),
            **({"news_seed": True} if seed else {}),
        },
        fingerprint_mid=_fingerprint(url or article_id or title),
        title=title,
        source_name=source_name or source_id,
        article_url=url,
    )


def _rss_scope_settings(user_id: int, scope_type: str, scope_id: int, fallback: dict | None = None) -> dict:
    info = get_scope_rss(user_id, scope_type, scope_id)
    base = {**RSS_DEFAULT_SETTINGS, **(fallback or {})}
    if info and info.get("settings"):
        base.update(info["settings"])
    return base


def _passes_rss_filters(
    *,
    conf: dict,
    source_group: str,
    title: str,
    body: str,
    image_url: str | None,
    is_partial: bool,
) -> bool:
    if source_group == "world" and conf.get("ukraine_only_world", True):
        if not _ukraine_related(title, body):
            return False
    if is_partial and not conf.get("include_partial", True):
        return False
    if conf.get("require_image") and not image_url:
        return False
    min_body = int(conf.get("min_body_chars") or 0)
    if min_body > 0 and len((body or "").strip()) < min_body:
        return False
    return True


async def seed_rss_scope_recent(
    bot: Bot,
    *,
    user_id: int,
    scope_type: str,
    scope_id: int,
    news_chat_id: int,
    selected_sources: list[str],
    limit: int | None = None,
) -> int:
    """Deliver a few latest items right after enabling RSS (round-robin by source)."""
    conf = _rss_scope_settings(user_id, scope_type, scope_id)
    seed_n = (
        limit
        if limit is not None
        else int(conf.get("seed_on_enable") or os.getenv("COPY_RSS_SEED_ON_ENABLE", "3") or "3")
    )
    if seed_n <= 0 or not selected_sources:
        return 0
    try:
        from news_pool.feeds import parse_feed
        from news_pool.http import Fetcher
        from news_pool.settings import PoolSettings
        from news_pool.sources import SOURCES_BY_ID
    except Exception:
        logger.exception("RSS seed imports failed")
        return 0

    # Collect candidates per source, then round-robin
    per_source: list[list] = []
    fetcher = Fetcher(PoolSettings())
    try:
        for sid in selected_sources:
            src = SOURCES_BY_ID.get(sid)
            if not src:
                continue
            primary = [f for f in src.feeds if not f.fallback] or list(src.feeds)
            entries = []
            for spec in primary[:2]:
                res = await fetcher.get(
                    spec.url,
                    headers=src.headers,
                    accept="application/rss+xml, application/atom+xml, */*;q=0.5",
                )
                if not res.ok:
                    continue
                try:
                    entries = parse_feed(res.content, src, spec, spec.url, max_entries=12)
                except Exception:
                    continue
                if entries:
                    break
            bucket = []
            for entry in entries:
                key = entry.canonical_url or entry.url
                if not key or feed_already_seen("rss", scope_type, scope_id, key):
                    continue
                body = entry.text or entry.summary or ""
                images = [
                    m.url
                    for m in (entry.media or [])
                    if getattr(m, "kind", "") == "image" and getattr(m, "url", None)
                ]
                image = images[0] if images else None
                is_partial = len(body) < 80
                if not _passes_rss_filters(
                    conf=conf,
                    source_group=getattr(src, "group", "") or "",
                    title=entry.title or "",
                    body=body,
                    image_url=image,
                    is_partial=is_partial,
                ):
                    continue
                bucket.append((src, entry, key, images, is_partial))
            if bucket:
                per_source.append(bucket)
    finally:
        await fetcher.aclose()

    delivered = 0
    idx = 0
    while delivered < seed_n and per_source:
        progressed = False
        for bucket in list(per_source):
            if delivered >= seed_n:
                break
            if idx >= len(bucket):
                continue
            src, entry, key, images, is_partial = bucket[idx]
            progressed = True
            if not try_claim_feed_seen("rss", scope_type, scope_id, key):
                continue
            ok = await _deliver_article(
                bot,
                user_id=user_id,
                scope_type=scope_type,
                scope_id=scope_id,
                news_chat_id=news_chat_id,
                title=entry.title or "",
                body=entry.text or entry.summary or "",
                source_name=src.name,
                source_id=src.id,
                url=entry.url,
                image_url=images[0] if images else None,
                image_urls=images,
                is_partial=is_partial,
                seed=True,
            )
            if ok:
                delivered += 1
            else:
                release_feed_seen("rss", scope_type, scope_id, key)
            await asyncio.sleep(0.35)
        idx += 1
        if not progressed:
            break
        # drop empty buckets for next round
        per_source = [b for b in per_source if idx < len(b)]
    return delivered


async def poll_copy_news_rss_once(bot: Bot) -> int:
    scopes = list_active_rss_scopes()
    if not scopes:
        return 0

    pool = get_news_pool()
    if not pool:
        logger.warning("RSS poll skipped: news_pool unavailable (%s)", _pool_lock_err)
        return 0

    try:
        await pool.poll_once()
    except Exception:
        logger.exception("news_pool.poll_once failed")
        return 0

    delivered = 0
    for scope in scopes:
        user_id = int(scope["user_id"])
        scope_type = str(scope["scope_type"])
        scope_id = int(scope["scope_id"])
        news_chat_id = int(scope["news_chat_id"])
        selected = [s for s in (scope.get("selected_sources") or []) if s]
        if not selected:
            continue
        conf = {**RSS_DEFAULT_SETTINGS, **(scope.get("settings") or {})}
        cap = max(1, int(conf.get("max_per_poll") or MAX_SEND_PER_SCOPE))

        sub = _subscriber_id(user_id, scope_type, scope_id)
        want_partial = bool(conf.get("include_partial", False))
        try:
            await pool.register_subscriber(sub)
            articles = await pool.fetch_pending(
                sub,
                source_ids=selected,
                limit=cap * 5,
                include_partial=want_partial,
            )
        except Exception:
            logger.exception("RSS fetch_pending failed scope=%s:%s", scope_type, scope_id)
            continue

        sent_batch = []
        sent = 0
        for art in articles:
            if sent >= cap:
                break
            key = art.canonical_url or art.url or art.id
            if not key or feed_already_seen("rss", scope_type, scope_id, key):
                sent_batch.append(art)
                continue

            src = pool.sources.get(art.source_id)
            group = getattr(src, "group", "") if src else ""
            img_urls = [
                m.url
                for m in (getattr(art, "images", None) or [])
                if getattr(m, "url", None)
            ]
            if art.main_image and art.main_image not in img_urls:
                img_urls.insert(0, art.main_image)
            image_url = img_urls[0] if img_urls else None

            if not _passes_rss_filters(
                conf=conf,
                source_group=group or "",
                title=art.title or "",
                body=art.body or "",
                image_url=image_url,
                is_partial=bool(art.is_partial),
            ):
                # Partials may upgrade later → soft-skip (stay undelivered).
                # Other filters won't improve after hydrate → consume so queue
                # does not stall on ukraine/min_body/require_image rejects.
                if bool(art.is_partial) and not want_partial:
                    continue
                sent_batch.append(art)
                continue

            if not try_claim_feed_seen("rss", scope_type, scope_id, key):
                sent_batch.append(art)
                continue

            ok = await _deliver_article(
                bot,
                user_id=user_id,
                scope_type=scope_type,
                scope_id=scope_id,
                news_chat_id=news_chat_id,
                title=art.title or "",
                body=art.body or "",
                source_name=art.source_name or art.source_id,
                source_id=art.source_id,
                url=art.url,
                image_url=image_url,
                image_urls=img_urls,
                is_partial=bool(art.is_partial),
                article_id=art.id,
            )
            if ok:
                sent_batch.append(art)
                sent += 1
                delivered += 1
                await asyncio.sleep(0.35)
            else:
                release_feed_seen("rss", scope_type, scope_id, key)
                # leave undelivered so next poll can retry
                break

        if sent_batch:
            try:
                await pool.mark_delivered(sub, sent_batch)
            except Exception:
                logger.exception("mark_delivered failed sub=%s", sub)

        if sent:
            logger.info(
                "RSS: sent %s to scope %s:%s chat %s",
                sent,
                scope_type,
                scope_id,
                news_chat_id,
            )
    return delivered


async def poll_copy_news_rss_and_deliver(bot: Bot) -> None:
    try:
        n = await poll_copy_news_rss_once(bot)
        if n:
            logger.info("RSS poll delivered=%s", n)
    except Exception:
        logger.exception("RSS poll tick failed")
