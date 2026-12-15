"""Poll Threads (keywords/topics/profiles) into per-folder approve chats."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from aiogram import Bot

from app.paths import PROJECT_ROOT
from database_functions.copy_mirror_feeds_db import (
    THREADS_DEFAULT_SETTINGS,
    THREADS_PSEUDO_DONOR_CHAT_ID,
    get_scope_threads,
    list_active_threads_scopes,
    release_feed_seen,
    try_claim_feed_seen,
)
from utils.copy_utils.external_news_deliver import (
    deliver_external_news_to_approve,
    download_image_bytes,
    format_external_news_html,
)

logger = logging.getLogger(__name__)

MAX_SEND_PER_SCOPE = int(os.getenv("COPY_THREADS_MAX_SEND_PER_POLL", "5") or "5")
COLLECT_LIMIT = int(os.getenv("COPY_THREADS_COLLECT_LIMIT", "15") or "15")


def threads_data_dir() -> Path:
    """Same layout as `python -m threads_parser --data-dir data` → data/sessions/."""
    raw = (os.getenv("THREADS_DATA_DIR") or "").strip()
    if raw:
        return Path(raw)
    primary = PROJECT_ROOT / "data"
    legacy = PROJECT_ROOT / "data" / "threads"
    account = (os.getenv("THREADS_ACCOUNT") or "default").strip() or "default"
    if (primary / "sessions" / f"{account}.json").is_file():
        return primary
    if (legacy / "sessions" / f"{account}.json").is_file():
        return legacy
    return primary


def threads_session_ready() -> bool:
    account = (os.getenv("THREADS_ACCOUNT") or "default").strip() or "default"
    session = threads_data_dir() / "sessions" / f"{account}.json"
    return session.is_file()


def threads_runtime_status() -> str:
    if not threads_session_ready():
        return "немає сесії (login)"
    try:
        import playwright  # noqa: F401
    except ImportError:
        return "немає playwright"
    return "готово"


def _fingerprint(key: str) -> int:
    return abs(hash(key or "")) % 2_000_000_000


def _format_threads_html(post) -> str:
    """Post body only — author/source go into the approve confirmation."""
    text = (getattr(post, "text", None) or "").strip()
    link_url = getattr(post, "link_url", None)
    body = text
    if link_url and str(link_url) not in body:
        body = (body + "\n\n" + str(link_url)).strip() if body else str(link_url)
    # No title: @author is shown in confirmation, not in the published post.
    return format_external_news_html(title="", body=body or "🧵", kind="threads")


def _post_image_url(post) -> str | None:
    media = getattr(post, "media", None) or []
    for m in media:
        kind = getattr(m, "kind", "") or ""
        url = getattr(m, "url", None)
        if url and kind in ("image", "video_thumbnail", "link_preview"):
            return str(url)
    return None


def _post_local_bytes(post) -> bytes | None:
    media = getattr(post, "media", None) or []
    for m in media:
        path = getattr(m, "local_path", None)
        if path and Path(path).is_file():
            try:
                data = Path(path).read_bytes()
                if len(data) >= 2000:
                    return data
            except Exception:
                continue
    return None


def _scope_conf(scope: dict | None) -> dict:
    return {**THREADS_DEFAULT_SETTINGS, **((scope or {}).get("settings") or {})}


def _build_processors(conf: dict) -> list:
    from datetime import datetime, timedelta, timezone

    from threads_parser.models import Post

    max_age = conf.get("max_age_hours", 48)
    age_delta = timedelta(hours=float(max_age)) if max_age else None
    min_length = int(conf.get("min_length") or 0)
    min_likes = int(conf.get("min_likes") or 0)
    skip_replies = bool(conf.get("skip_replies", True))
    verified_only = bool(conf.get("verified_only"))
    require_media = bool(conf.get("require_media"))
    stop_words = tuple(str(w).lower() for w in (conf.get("stop_words") or []) if str(w).strip())

    class _ScopeFilter:
        async def __call__(self, post: Post) -> Post | None:
            if skip_replies and post.is_reply:
                return None
            if len(post.text or "") < min_length:
                return None
            if min_likes and int(getattr(post, "likes", 0) or 0) < min_likes:
                return None
            if (
                age_delta
                and post.published_at
                and datetime.now(timezone.utc) - post.published_at > age_delta
            ):
                return None
            if verified_only and not getattr(post.author, "is_verified", False):
                return None
            if require_media and not (post.media or post.link_url):
                return None
            text = (post.text or "").lower()
            if stop_words and any(w in text for w in stop_words):
                return None
            return post

    return [_ScopeFilter()]


async def _deliver_posts_for_scope(
    bot: Bot,
    *,
    parser,
    user_id: int,
    scope_type: str,
    scope_id: int,
    news_chat_id: int,
    keywords: list[str],
    topics: list[str],
    profiles: list[str],
    conf: dict,
) -> int:
    from threads_parser.errors import ChallengeRequired, RateLimited, SessionExpired

    old_processors = list(getattr(parser, "processors", []) or [])
    parser.processors = _build_processors(conf)

    try:
        posts = await parser.collect(
            keywords=keywords,
            topics=topics,
            profiles=profiles,
            limit=max(5, int(conf.get("collect_limit") or COLLECT_LIMIT)),
            # Per-scope dedup is feed_already_seen; do not burn posts in threads.db
            # before successful Telegram delivery (and share across folders).
            persist=False,
        )
    except (RateLimited, SessionExpired, ChallengeRequired):
        raise
    finally:
        parser.processors = old_processors

    cap = max(1, int(conf.get("max_per_poll") or MAX_SEND_PER_SCOPE))
    sent = 0
    for post in posts:
        if sent >= cap:
            break
        key = str(getattr(post, "id", "") or getattr(post, "url", "") or "")
        if not key:
            continue
        if not try_claim_feed_seen("threads", scope_type, scope_id, key):
            continue

        author = getattr(getattr(post, "author", None), "username", None) or "threads"
        text = _format_threads_html(post)
        image_bytes = _post_local_bytes(post) if conf.get("download_media", True) else None
        image_url = None if image_bytes else _post_image_url(post)
        if image_bytes is None and image_url and conf.get("download_media", True):
            image_bytes = await download_image_bytes(image_url)

        ok = await deliver_external_news_to_approve(
            bot,
            owner_uid=user_id,
            scope_type=scope_type,
            scope_id=scope_id,
            news_chat_id=news_chat_id,
            donor_chat_id=THREADS_PSEUDO_DONOR_CHAT_ID,
            donor_title=f"Threads · @{author}",
            text_html=text,
            image_url=image_url,
            image_bytes=image_bytes,
            extras={
                "news_source_kind": "threads",
                "news_article_url": getattr(post, "url", None),
                "news_source_name": f"@{author}",
                "threads_post_id": key,
            },
            fingerprint_mid=_fingerprint(key),
            title=f"@{author}",
            source_name=f"@{author}",
            article_url=getattr(post, "url", None),
        )
        if ok:
            sent += 1
            await asyncio.sleep(0.35)
        else:
            release_feed_seen("threads", scope_type, scope_id, key)
            break
    return sent


async def poll_copy_threads_once(bot: Bot) -> int:
    scopes = list_active_threads_scopes()
    if not scopes:
        return 0

    if not threads_session_ready():
        logger.warning(
            "Threads poll skipped: no session at %s/sessions/*.json "
            "(python -m threads_parser login)",
            threads_data_dir(),
        )
        return 0

    try:
        from threads_parser import Settings, ThreadsParser
        from threads_parser.errors import ChallengeRequired, RateLimited, SessionExpired
    except ImportError as e:
        logger.warning("Threads poll skipped: threads_parser import failed: %s", e)
        return 0

    # Use most permissive download_media among scopes (enable if any needs it)
    want_media = any(_scope_conf(s).get("download_media", True) for s in scopes)
    account = (os.getenv("THREADS_ACCOUNT") or "default").strip() or "default"
    settings = Settings(
        data_dir=threads_data_dir(),
        account=account,
        headless=True,
        download_media=want_media,
        proxy=(os.getenv("THREADS_PROXY") or None) or None,
    )

    delivered = 0
    try:
        async with ThreadsParser(settings) as parser:
            for scope in scopes:
                user_id = int(scope["user_id"])
                scope_type = str(scope["scope_type"])
                scope_id = int(scope["scope_id"])
                news_chat_id = int(scope["news_chat_id"])
                keywords = list(scope.get("keywords") or [])
                topics = list(scope.get("topics") or [])
                profiles = list(scope.get("profiles") or [])
                if not (keywords or topics or profiles):
                    continue
                conf = _scope_conf(scope)
                try:
                    sent = await _deliver_posts_for_scope(
                        bot,
                        parser=parser,
                        user_id=user_id,
                        scope_type=scope_type,
                        scope_id=scope_id,
                        news_chat_id=news_chat_id,
                        keywords=keywords,
                        topics=topics,
                        profiles=profiles,
                        conf=conf,
                    )
                except RateLimited as e:
                    logger.warning("Threads rate limited: %s", e)
                    break
                except (SessionExpired, ChallengeRequired) as e:
                    logger.error("Threads session needs re-login: %s", e)
                    break
                except Exception:
                    logger.exception(
                        "Threads collect failed scope=%s:%s", scope_type, scope_id
                    )
                    continue
                delivered += sent
                if sent:
                    logger.info(
                        "Threads: sent %s to scope %s:%s chat %s",
                        sent,
                        scope_type,
                        scope_id,
                        news_chat_id,
                    )
    except Exception:
        logger.exception("Threads poll session failed")
    return delivered


async def fetch_threads_scope_now(
    bot: Bot,
    *,
    user_id: int,
    scope_type: str,
    scope_id: int,
) -> int:
    """Manual one-shot collect for a single scope (UI «Зараз»)."""
    info = get_scope_threads(user_id, scope_type, scope_id)
    if not info or not info.get("news_chat_id"):
        return 0
    keywords = list(info.get("keywords") or [])
    topics = list(info.get("topics") or [])
    profiles = list(info.get("profiles") or [])
    if not (keywords or topics or profiles):
        return 0
    if not threads_session_ready():
        return 0

    from threads_parser import Settings, ThreadsParser

    conf = _scope_conf(info)
    account = (os.getenv("THREADS_ACCOUNT") or "default").strip() or "default"
    settings = Settings(
        data_dir=threads_data_dir(),
        account=account,
        headless=True,
        download_media=bool(conf.get("download_media", True)),
        proxy=(os.getenv("THREADS_PROXY") or None) or None,
    )
    async with ThreadsParser(settings) as parser:
        return await _deliver_posts_for_scope(
            bot,
            parser=parser,
            user_id=user_id,
            scope_type=scope_type,
            scope_id=scope_id,
            news_chat_id=int(info["news_chat_id"]),
            keywords=keywords,
            topics=topics,
            profiles=profiles,
            conf=conf,
        )


async def poll_copy_threads_and_deliver(bot: Bot) -> None:
    try:
        n = await poll_copy_threads_once(bot)
        if n:
            logger.info("Threads poll delivered=%s", n)
    except Exception:
        logger.exception("Threads poll tick failed")
