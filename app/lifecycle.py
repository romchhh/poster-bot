from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from aiogram import Bot

from app.paths import ensure_runtime_dirs
from app.runtime import bot, ensure_scheduler_started, scheduler

logger = logging.getLogger(__name__)


async def register_jobs(bot_instance: Bot) -> None:
    from utils.copy_utils.copy_donor_pending_poll import poll_pending_copy_mirror_donors
    from utils.scheduler import check_and_publish_scheduled_posts
    from utils.alerts_service import process_alert_changes, process_collection_posts
    from utils.alerts_webhook import register_ukraine_alarm_webhook

    ensure_scheduler_started()

    scheduler.add_job(
        check_and_publish_scheduled_posts,
        "interval",
        seconds=30,
        args=[bot_instance],
        id="check_scheduled_posts",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        poll_pending_copy_mirror_donors,
        "interval",
        seconds=120,
        args=[bot_instance],
        id="poll_copy_mirror_donor_joins",
        replace_existing=True,
    )
    from utils.copy_utils.copy_mirror_monitor import poll_copy_mirror_catchup

    scheduler.add_job(
        poll_copy_mirror_catchup,
        "interval",
        seconds=45,
        args=[bot_instance],
        id="poll_copy_mirror_catchup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    from utils.copy_utils.copy_news_pool_poll import poll_copy_news_rss_and_deliver
    from utils.copy_utils.copy_threads_poll import poll_copy_threads_and_deliver
    from utils.copy_utils.news_api_poll import poll_news_api_and_deliver
    from utils.news_api import ODB_NEWS_POLL_INTERVAL_MINUTES
    import os

    news_minutes = max(1.0, float(ODB_NEWS_POLL_INTERVAL_MINUTES or 2))
    scheduler.add_job(
        poll_news_api_and_deliver,
        "interval",
        minutes=news_minutes,
        args=[bot_instance],
        id="poll_copy_news_api",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        next_run_time=datetime.now(),
    )
    rss_minutes = max(5.0, float(os.getenv("COPY_RSS_POLL_INTERVAL_MINUTES", "15") or "15"))
    scheduler.add_job(
        poll_copy_news_rss_and_deliver,
        "interval",
        minutes=rss_minutes,
        args=[bot_instance],
        id="poll_copy_news_rss",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    thr_minutes = max(10.0, float(os.getenv("COPY_THREADS_POLL_INTERVAL_MINUTES", "20") or "20"))
    scheduler.add_job(
        poll_copy_threads_and_deliver,
        "interval",
        minutes=thr_minutes,
        args=[bot_instance],
        id="poll_copy_threads",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    # Webhook може мовчати днями — підтягуємо знімок GET /alerts (~1 req/хв ліміт API).
    scheduler.add_job(
        process_alert_changes,
        "interval",
        seconds=90,
        kwargs={"use_network": True},
        id="alerts_api_reconcile",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        process_collection_posts,
        "interval",
        minutes=5,
        id="alerts_collection_posts",
        replace_existing=True,
    )

    async def _reregister_ukraine_alarm_webhook() -> None:
        ok = await register_ukraine_alarm_webhook()
        logger.info(
            "Ukraine Alarm webhook re-register: %s", "OK" if ok else "FAILED"
        )

    scheduler.add_job(
        _reregister_ukraine_alarm_webhook,
        "interval",
        hours=6,
        id="alerts_webhook_reregister",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    def _purge_geo_seen() -> None:
        from database_functions.copy_mirror_news_db import purge_old_news_seen

        deleted = purge_old_news_seen(days=7)
        if deleted:
            logger.info("GEO news seen purged: %s rows", deleted)

    scheduler.add_job(
        _purge_geo_seen,
        "interval",
        hours=12,
        id="purge_geo_news_seen_7d",
        replace_existing=True,
    )

    def _purge_feed_seen() -> None:
        from database_functions.copy_mirror_feeds_db import purge_old_feed_seen

        deleted = purge_old_feed_seen(days=14)
        if deleted:
            logger.info("RSS/Threads feed seen purged: %s rows", deleted)

    scheduler.add_job(
        _purge_feed_seen,
        "interval",
        hours=12,
        id="purge_feed_seen_14d",
        replace_existing=True,
    )


async def on_startup(*_args) -> None:
    from database_functions.create_dbs import create_dbs
    from utils.copy_utils.copy_mirror_monitor import start_copy_mirror_monitor
    from utils.alerts_service import (
        bootstrap_ukraine_alarm_snapshot,
        hydrate_alerts_cache_from_db,
        process_alert_changes,
        seed_ukraine_alarm_from_repo,
    )
    from utils.alerts_webhook import (
        alerts_webhook_url,
        register_ukraine_alarm_webhook,
        start_alerts_http_server,
    )

    ensure_runtime_dirs()
    create_dbs()
    try:
        from database_functions.copy_mirror_db import cleanup_all_copy_destination_channels

        cleaned = cleanup_all_copy_destination_channels()
        if cleaned:
            logger.info(
                "Detached %s approve chat(s) from SkyPost channel list", cleaned
            )
    except Exception:
        logger.exception("Approve-chat cleanup failed")
    try:
        seeded = seed_ukraine_alarm_from_repo()
        if seeded:
            logger.info("Ukraine Alarm seeded from git snapshot: %s region(s)", seeded)
        n = hydrate_alerts_cache_from_db()
        logger.info("Ukraine Alarm snapshot hydrated from DB: %s region(s)", n)
    except Exception:
        logger.exception("Ukraine Alarm DB hydrate failed")
    await register_jobs(bot)
    await start_copy_mirror_monitor(bot)
    try:
        from utils.alerts_direction_monitor import start_alerts_direction_monitor

        await start_alerts_direction_monitor(bot)
    except Exception:
        logger.exception("Alerts direction monitor failed to start")

    from utils.referral_share import ensure_referral_photo_file_id

    me = await bot.get_me()
    await ensure_referral_photo_file_id(bot)

    try:
        from utils.client_functions import channel_bot_admin_rights, group_bot_admin_rights

        await bot.set_my_default_administrator_rights(
            rights=channel_bot_admin_rights(), for_channels=True
        )
        await bot.set_my_default_administrator_rights(
            rights=group_bot_admin_rights(), for_channels=False
        )
        logger.info("Default admin rights set: channel post/edit/delete, group delete")
    except Exception:
        logger.exception("Failed to set default administrator rights")

    try:
        await start_alerts_http_server()
        # Bootstrap з кешу/API — без блокування старту. 429 → лишаємо hydrate з БД.
        await bootstrap_ukraine_alarm_snapshot()
        await process_alert_changes(use_network=False, seed_only=True)
    except Exception as e:
        logger.exception("Ukraine Alarm bootstrap failed")
        try:
            from utils.admin_notifications import notify_critical_error

            await notify_critical_error("Ukraine Alarm (startup)", e)
        except Exception:
            pass

    # Webhook у фоні: PATCH/POST можуть чекати 429 (~1 req/хв) — polling не чекає.
    async def _register_webhook_bg() -> None:
        try:
            await asyncio.sleep(70)
            registered = await register_ukraine_alarm_webhook()
            logger.info(
                "Ukraine Alarm webhook %s → %s",
                "OK" if registered else "FAILED",
                alerts_webhook_url(),
            )
            if not registered:
                from utils.admin_notifications import notify_service_unavailable

                await notify_service_unavailable(
                    "Ukraine Alarm webhook",
                    f"Не вдалося зареєструвати webhook → {alerts_webhook_url()}",
                    alert_key="ukraine_alarm_webhook_register",
                )
        except Exception:
            logger.exception("Ukraine Alarm webhook background register failed")

    asyncio.create_task(_register_webhook_bg(), name="ukraine-alarm-webhook-register")

    logger.info("Bot @%s is up", me.username)


async def on_shutdown(*_args) -> None:
    from utils.copy_utils.copy_mirror_monitor import stop_copy_mirror_monitor
    from utils.copy_utils.telethon_copy_client import disconnect_telethon
    from utils.alerts_webhook import stop_alerts_http_server

    username = None
    try:
        me = await bot.get_me()
        username = me.username
    except Exception:
        logger.debug("get_me during shutdown failed", exc_info=True)

    await stop_copy_mirror_monitor()
    try:
        from utils.alerts_direction_monitor import stop_alerts_direction_monitor

        await stop_alerts_direction_monitor()
    except Exception:
        logger.debug("stop direction monitor failed", exc_info=True)
    await disconnect_telethon()
    try:
        await stop_alerts_http_server()
    except Exception:
        logger.exception("alerts HTTP shutdown failed")

    if scheduler.running:
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            logger.exception("Scheduler shutdown failed")

    if username:
        logger.info("Bot @%s stopped", username)
    else:
        logger.info("Bot stopped")
