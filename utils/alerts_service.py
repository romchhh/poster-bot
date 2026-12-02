"""Poll Ukraine Alarm API and publish start/end/collection posts."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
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

# Ukraine Alarm жорстко лімітує (~1 req/хв на ключ). Ділимо один кеш на весь процес.
_ALERTS_CACHE_TTL_SEC = float(os.getenv("ALERTS_CACHE_TTL_SEC", "70") or "70")
_ALERTS_429_COOLDOWN_SEC = float(os.getenv("ALERTS_429_COOLDOWN_SEC", "65") or "65")
_alerts_mem: list | None = None
_alerts_mem_at: float = 0.0
_alerts_next_fetch_at: float = 0.0  # monotonic — не бити API раніше (після 429)
_alerts_last_error: str | None = None
_alerts_fetch_lock: asyncio.Lock | None = None


def _alerts_key() -> str | None:
    from utils.alerts_webhook import alerts_key

    return alerts_key()


def _alerts_lock() -> asyncio.Lock:
    global _alerts_fetch_lock
    if _alerts_fetch_lock is None:
        _alerts_fetch_lock = asyncio.Lock()
    return _alerts_fetch_lock


def _disk_cache_path():
    from app.paths import LOGS_DIR, ensure_runtime_dirs

    ensure_runtime_dirs()
    return LOGS_DIR / "ukraine_alerts_cache.json"


def _read_disk_cache() -> list | None:
    try:
        path = _disk_cache_path()
        if not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("alerts"), list):
            return raw["alerts"]
        if isinstance(raw, list):
            return raw
    except Exception as e:
        logger.debug("alerts disk cache read failed: %s", e)
    return None


def _write_disk_cache(alerts: list) -> None:
    try:
        path = _disk_cache_path()
        path.write_text(
            json.dumps(
                {"saved_at": datetime.utcnow().isoformat() + "Z", "alerts": alerts},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except Exception as e:
        logger.debug("alerts disk cache write failed: %s", e)


def get_alerts_last_error() -> str | None:
    return _alerts_last_error


def peek_cached_ukraine_alerts() -> list | None:
    """Памʼять → диск, без мережевого запиту."""
    if _alerts_mem is not None:
        return _alerts_mem
    return _read_disk_cache()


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


async def get_ukraine_alerts_with_retry(max_retries: int = 2) -> list | None:
    """Не долбимо API при 429 — одразу віддаємо кеш."""
    data = await get_ukraine_alerts()
    if data is not None:
        return data
    err = (_alerts_last_error or "").lower()
    if "429" in err or "ліміт" in err or "rate" in err:
        return peek_cached_ukraine_alerts()
    for attempt in range(1, max_retries):
        try:
            await asyncio.sleep((2**attempt) + random.uniform(0, 1))
            data = await get_ukraine_alerts(force=True)
            if data is not None:
                return data
            err = (_alerts_last_error or "").lower()
            if "429" in err:
                break
        except Exception as e:
            logger.warning("alerts fetch attempt %s failed: %s", attempt + 1, e)
    return peek_cached_ukraine_alerts()


async def get_ukraine_alerts(*, force: bool = False) -> list | None:
    """
    GET /alerts з in-memory + disk кешем.
    Без force повторний запит не раніше ніж ALERTS_CACHE_TTL_SEC (дефолт 70с)
    і не раніше _alerts_next_fetch_at (cooldown після 429).
    """
    global _alerts_mem, _alerts_mem_at, _alerts_last_error, _alerts_next_fetch_at

    now = time.monotonic()
    if not force and _alerts_mem is not None and (now - _alerts_mem_at) < _ALERTS_CACHE_TTL_SEC:
        return _alerts_mem
    if not force and now < _alerts_next_fetch_at:
        return peek_cached_ukraine_alerts()

    async with _alerts_lock():
        now = time.monotonic()
        if (
            not force
            and _alerts_mem is not None
            and (now - _alerts_mem_at) < _ALERTS_CACHE_TTL_SEC
        ):
            return _alerts_mem
        if not force and now < _alerts_next_fetch_at:
            return peek_cached_ukraine_alerts()

        key = _alerts_key()
        if not key:
            _alerts_last_error = "ALERTS_KEY не задано в .env на сервері"
            logger.error("ALERTS_KEY is not set")
            return peek_cached_ukraine_alerts()

        headers = {"Authorization": key, "Accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
                response = await client.get(_ALERTS_URL, headers=headers)
            if response.status_code == 200:
                data = response.json()
                if not isinstance(data, list):
                    _alerts_last_error = "Неочікуваний формат відповіді API"
                    logger.error("Ukraine Alarm API unexpected JSON type: %s", type(data))
                    return peek_cached_ukraine_alerts()
                _alerts_mem = data
                _alerts_mem_at = time.monotonic()
                _alerts_next_fetch_at = _alerts_mem_at  # allow next after TTL
                _alerts_last_error = None
                _write_disk_cache(data)
                return data

            body = (response.text or "")[:200]
            cooldown = _ALERTS_429_COOLDOWN_SEC
            if response.status_code == 429:
                # Parse "wait N seconds" if present
                import re

                m = re.search(r"wait\s+(\d+)\s+seconds", body, re.I)
                if m:
                    cooldown = max(cooldown, float(m.group(1)) + 2)
                _alerts_last_error = (
                    "HTTP 429 — ліміт Ukraine Alarm (~1 запит/хв на ключ). "
                    "Сторінка й бот ділять той самий ліміт; показано кеш, якщо є."
                )
            elif response.status_code in (401, 403):
                _alerts_last_error = f"HTTP {response.status_code} — невалідний ALERTS_KEY"
                cooldown = 120
            else:
                _alerts_last_error = f"HTTP {response.status_code}: {body}"
                cooldown = 30
            logger.warning("Ukraine Alarm API %s: %s", response.status_code, body)
            _alerts_next_fetch_at = time.monotonic() + cooldown
            cached = peek_cached_ukraine_alerts()
            if cached is not None:
                _alerts_mem = cached
                _alerts_mem_at = time.monotonic()
            return cached
        except httpx.HTTPError as e:
            _alerts_last_error = f"Мережева помилка: {e}"
            logger.warning("Ukraine Alarm network error: %s", e)
            _alerts_next_fetch_at = time.monotonic() + 30
            return peek_cached_ukraine_alerts()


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