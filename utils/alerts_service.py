"""Poll Ukraine Alarm API and publish start/end/collection posts."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
from datetime import datetime, timedelta

import httpx

from content.alert_regions import (
    OBLAST_ID_TO_KEY,
    REGION_ID_TO_OBLAST,
    STATIC_REGION_MAPPING,
    all_regions,
    region_names,
)
from database_functions.alerts_db import (
    add_active_alert,
    channels_with_any_active_alerts,
    get_active_alerts_channels,
    get_active_alerts_for_channel,
    is_alert_active,
    remove_active_alert,
    update_last_collection_at,
)

logger = logging.getLogger(__name__)

COLLECTION_INTERVAL = timedelta(minutes=30)
_ALERTS_URL = "https://api.ukrainealarm.com/api/v3/alerts"


def _alerts_key() -> str | None:
    from utils.alerts_webhook import alerts_key

    return alerts_key()


def aggregate_alerts_by_oblast(alerts: list, region_id_to_oblast: dict[str, str]) -> dict[str, dict]:
    result: dict[str, dict] = {
        key: {"has_alert": False, "types": set(), "active_regions": []}
        for key in STATIC_REGION_MAPPING
    }
    for region in alerts:
        region_id = str(region.get("regionId", ""))
        region_name = region.get("regionName", "")
        active = region.get("activeAlerts", [])
        if not active:
            continue
        oblast_key = region_id_to_oblast.get(region_id) or OBLAST_ID_TO_KEY.get(region_id)
        if not oblast_key:
            continue
        if oblast_key not in result:
            result[oblast_key] = {"has_alert": False, "types": set(), "active_regions": []}
        types = [a.get("type", "UNKNOWN") for a in active]
        result[oblast_key]["has_alert"] = True
        result[oblast_key]["types"].update(types)
        result[oblast_key]["active_regions"].append(
            {"id": region_id, "name": region_name, "types": types}
        )
    return result


async def get_ukraine_alerts_with_retry(max_retries: int = 3) -> list | None:
    for attempt in range(max_retries):
        try:
            if attempt > 0:
                await asyncio.sleep((2**attempt) + random.uniform(0, 1))
            data = await get_ukraine_alerts()
            if data is not None:
                return data
        except Exception as e:
            logger.warning("alerts fetch attempt %s failed: %s", attempt + 1, e)
    return None


async def get_ukraine_alerts() -> list | None:
    key = _alerts_key()
    if not key:
        logger.error("ALERTS_KEY is not set")
        return None
    headers = {"Authorization": key, "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.get(_ALERTS_URL, headers=headers)
        if response.status_code == 200:
            return response.json()
        if response.status_code in (401, 403, 429, 500, 502, 503, 504):
            logger.warning("Ukraine Alarm API %s: %s", response.status_code, (response.text or "")[:200])
            return None
        logger.error("Ukraine Alarm API unexpected %s", response.status_code)
        return None
    except httpx.HTTPError as e:
        logger.warning("Ukraine Alarm network error: %s", e)
        return None


def _entities_to_html(text: str, entities_json: str | None) -> str:
    if not text:
        return ""
    if not entities_json:
        from html import escape

        return escape(text)
    from aiogram.types import MessageEntity

    from utils.entity_parser import convert_entities_to_html

    try:
        entities_data = json.loads(entities_json)
        entities = [
            MessageEntity(
                type=e["type"],
                offset=e["offset"],
                length=e["length"],
                **({k: v for k, v in e.items() if k in ("url", "custom_emoji_id")}),
            )
            for e in entities_data
        ]
        return convert_entities_to_html(text, entities)
    except Exception:
        from html import escape

        return escape(text)


def _apply_placeholders(text: str, region_name: str, alert_types: list[str]) -> str:
    text = text.replace("{region_name}", region_name)
    text = text.replace("{alert_types}", ", ".join(alert_types))
    return text


async def _send_html(chat_id: int, text_html: str) -> bool:
    from app import runtime

    bot = runtime.bot
    if bot is None:
        logger.error("bot is not initialized")
        return False
    try:
        await bot.send_message(chat_id, text_html, parse_mode="HTML", disable_web_page_preview=True)
        return True
    except Exception as e:
        err = str(e).upper()
        if "CHAT_NOT_FOUND" in err or "CHANNEL_INVALID" in err:
            logger.warning("skip channel %s: %s", chat_id, e)
        else:
            logger.exception("send alert to %s failed", chat_id)
        return False


async def send_start_alert_message(channel_id: str, region_id: str, alert_info: dict, settings: dict) -> None:
    text = settings.get("start_alert_text") or ""
    if not text.strip():
        return
    region_name = alert_info["region_name"]
    text = _apply_placeholders(text, region_name, alert_info.get("alert_types") or [])
    html = _entities_to_html(text, settings.get("start_alert_entities"))
    try:
        await _send_html(int(channel_id), html)
    except (TypeError, ValueError):
        logger.warning("invalid channel_id %s", channel_id)


async def send_end_alert_message(channel_id: str, region_id: str, alert_info: dict, settings: dict) -> None:
    text = settings.get("end_alert_text") or ""
    if not text.strip():
        return
    region_name = alert_info["region_name"]
    text = _apply_placeholders(text, region_name, alert_info.get("alert_types") or [])
    html = _entities_to_html(text, settings.get("end_alert_entities"))
    try:
        await _send_html(int(channel_id), html)
    except (TypeError, ValueError):
        logger.warning("invalid channel_id %s", channel_id)


def _parse_db_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%d.%m.%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


async def process_collection_posts() -> None:
    now = datetime.now()
    for ch in channels_with_any_active_alerts():
        last = _parse_db_ts(ch.get("last_collection_at"))
        if last and now - last < COLLECTION_INTERVAL:
            continue
        text = ch.get("collection_text") or ""
        if not text.strip():
            continue
        html = _entities_to_html(text, ch.get("collection_entities"))
        try:
            chat_id = int(ch["channel_id"])
        except (TypeError, ValueError):
            continue
        if await _send_html(chat_id, html):
            update_last_collection_at(ch["user_id"], ch["channel_id"])


async def process_single_channel(
    user_id: int,
    channel_id: str,
    regions: list[str],
    settings: dict,
    oblast_status: dict[str, dict],
) -> None:
    active_before = {a["region_id"] for a in get_active_alerts_for_channel(user_id, channel_id)}

    for our_region_id in regions:
        if our_region_id not in STATIC_REGION_MAPPING:
            continue
        status = oblast_status.get(our_region_id) or {
            "has_alert": False,
            "types": set(),
            "active_regions": [],
        }
        has_alerts = bool(status["has_alert"])
        alert_types = sorted(status["types"]) if status["types"] else []
        alert_info = {
            "region_name": region_names.get(our_region_id, our_region_id),
            "alert_types": alert_types,
            "has_alerts": has_alerts,
        }
        currently = is_alert_active(user_id, channel_id, our_region_id)

        if has_alerts and not currently:
            if not active_before:
                await send_start_alert_message(channel_id, our_region_id, alert_info, settings)
            add_active_alert(user_id, channel_id, our_region_id, alert_types[0] if alert_types else "UNKNOWN")
            active_before.add(our_region_id)
        elif not has_alerts and currently:
            if len(active_before) == 1 and our_region_id in active_before:
                await send_end_alert_message(channel_id, our_region_id, alert_info, settings)
            remove_active_alert(user_id, channel_id, our_region_id)
            active_before.discard(our_region_id)


async def process_alert_changes() -> None:
    channels = get_active_alerts_channels()
    if not channels:
        await process_collection_posts()
        return

    alerts_data = await get_ukraine_alerts_with_retry()
    if alerts_data is None:
        await process_collection_posts()
        return

    oblast_status = aggregate_alerts_by_oblast(alerts_data, REGION_ID_TO_OBLAST)

    for channel in channels:
        user_id = channel["user_id"]
        channel_id = channel["channel_id"]
        if channel.get("parse_all"):
            regions = list(all_regions)
        else:
            regions = channel.get("regions") or []
        if not regions and not channel.get("parse_all"):
            continue
        try:
            await process_single_channel(user_id, channel_id, regions, channel, oblast_status)
        except Exception:
            logger.exception("channel alerts %s", channel_id)

    await process_collection_posts()