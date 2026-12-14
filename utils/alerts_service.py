"""Ukraine Alarm API v3: webhook-first alerts for State / District / Community."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
from datetime import datetime, timedelta
from typing import Any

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
    append_ukraine_alarm_event,
    channels_with_any_active_alerts,
    delete_ukraine_alarm_region,
    get_active_alerts_channels,
    get_active_alerts_for_channel,
    get_ukraine_alarm_meta,
    list_ukraine_alarm_events,
    list_ukraine_alarm_regions,
    remove_active_alert,
    replace_ukraine_alarm_snapshot,
    update_last_collection_at,
    upsert_ukraine_alarm_region,
)

logger = logging.getLogger(__name__)

COLLECTION_INTERVAL = timedelta(minutes=30)
_ALERTS_URL = "https://api.ukrainealarm.com/api/v3/alerts"

# Ukraine Alarm жорстко лімітує (~1 req/хв на ключ). Ділимо один кеш на весь процес.
_ALERTS_CACHE_TTL_SEC = float(os.getenv("ALERTS_CACHE_TTL_SEC", "70") or "70")
_ALERTS_429_COOLDOWN_SEC = float(os.getenv("ALERTS_429_COOLDOWN_SEC", "65") or "65")
_alerts_mem: list | None = None
_alerts_mem_at: float = 0.0
_alerts_next_fetch_at: float = 0.0
_alerts_last_error: str | None = None
_alerts_fetch_lock: asyncio.Lock | None = None
# Останні відомі назви регіонів (для текстів відбою після очищення activeAlerts)
_region_meta: dict[str, dict[str, Any]] = {}

# Legacy oblast keys previously stored in active_alerts.region_id
_LEGACY_OBLAST_KEYS = frozenset(all_regions)

ALERT_TYPE_UA: dict[str, str] = {
    "AIR": "Повітряна",
    "ARTILLERY": "Артилерія",
    "URBAN_FIGHTS": "Вуличні бої",
    "CHEMICAL": "Хімічна",
    "NUCLEAR": "Ядерна",
    "INFO": "Інфо",
    "UNKNOWN": "Невідомо",
}

REGION_TYPE_UA: dict[str, str] = {
    "State": "область",
    "District": "район",
    "Community": "громада",
    "Null": "регіон",
}

DANGER_LEVEL_UA: dict[str, str] = {
    "yellow": "жовта",
    "red": "червона",
}

# Рівні небезпеки, які зберігаємо в active_alerts.alert_type
_DANGER_STORED = frozenset({"YELLOW", "RED"})


def _normalize_danger_token(raw: Any) -> str | None:
    """Red/Yellow/RED/жовтий… → 'red'|'yellow'|None."""
    if raw is None:
        return None
    s = str(raw).strip().lower()
    if not s:
        return None
    if s in {"red", "r", "червоний", "червона", "червоне"}:
        return "red"
    if s in {"yellow", "y", "жовтий", "жовта", "жовте"}:
        return "yellow"
    if "red" in s or "червон" in s:
        return "red"
    if "yellow" in s or "жовт" in s:
        return "yellow"
    return None


def _level_code_from_item(lv: Any) -> str | None:
    """Один елемент activeAlertLevels → 'red'|'yellow'|None."""
    if isinstance(lv, dict):
        for key in (
            "alertLevel",
            "alert_level",
            "level",
            "name",
            "code",
            "value",
        ):
            code = _normalize_danger_token(lv.get(key))
            if code:
                return code
        # інколи приходить {"Red": true} / один непорожній value
        for val in lv.values():
            if isinstance(val, (dict, list, bool)) or val is None:
                continue
            code = _normalize_danger_token(val)
            if code:
                return code
        return None
    if isinstance(lv, str):
        return _normalize_danger_token(lv)
    return _normalize_danger_token(lv)


def extract_alert_levels(alert: dict[str, Any]) -> set[str]:
    """activeAlertLevels → {'yellow','red',...}."""
    levels: set[str] = set()
    raw = alert.get("activeAlertLevels")
    if raw is None:
        raw = alert.get("active_alert_levels")
    if not isinstance(raw, list):
        return levels
    for lv in raw:
        code = _level_code_from_item(lv)
        if code:
            levels.add(code)
    return levels


def region_danger_level(active_alerts: list | None) -> str | None:
    """
    Рівень повітряної тривоги (як map.ukrainealarm.com / HA):
    activeAlertLevels враховуються лише для type=AIR.
    yellow < red. AIR без level → red. Інші типи (артилерія тощо) → red,
    але не перекривають жовтий AIR того ж регіону.
    """
    if not active_alerts:
        return None
    air_levels: set[str] = set()
    has_air = False
    has_other = False
    for a in active_alerts:
        if not isinstance(a, dict):
            continue
        t = str(a.get("type") or "").upper()
        if t == "AIR":
            has_air = True
            air_levels |= extract_alert_levels(a)
        elif t:
            has_other = True
    if "red" in air_levels:
        return "red"
    if "yellow" in air_levels:
        return "yellow"
    if has_air or has_other:
        return "red"
    return None


def max_danger(*levels: str | None) -> str | None:
    order = {"yellow": 1, "red": 2}
    best: str | None = None
    best_n = 0
    for lv in levels:
        if not lv:
            continue
        n = order.get(str(lv).lower(), 0)
        if n > best_n:
            best_n = n
            best = str(lv).lower()
    return best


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
    """Памʼять → SQLite → диск, без мережевого запиту."""
    global _alerts_mem, _alerts_mem_at
    if _alerts_mem is not None:
        return _alerts_mem
    try:
        db_rows = list_ukraine_alarm_regions()
        if db_rows:
            _alerts_mem = db_rows
            _alerts_mem_at = time.monotonic()
            return _alerts_mem
    except Exception as e:
        logger.debug("alerts DB peek failed: %s", e)
    disk = _read_disk_cache()
    if disk:
        _alerts_mem = disk
        _alerts_mem_at = time.monotonic()
        return _alerts_mem
    return None


def _repo_snapshot_path():
    from app.paths import PROJECT_ROOT

    return PROJECT_ROOT / "data" / "ukraine_alarm_snapshot.json"


def export_ukraine_alarm_snapshot_to_repo(alerts: list | None = None):
    """Записує знімок у репозиторій (для переносу на сервер через git)."""
    rows = alerts if alerts is not None else list_ukraine_alarm_regions()
    path = _repo_snapshot_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "exported_at": datetime.utcnow().isoformat() + "Z",
                    "source": get_ukraine_alarm_meta("source") or "export",
                    "alerts": rows,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return path
    except Exception as e:
        logger.warning("export ukraine alarm snapshot failed: %s", e)
        return None


def seed_ukraine_alarm_from_repo() -> int:
    """
    Якщо БД порожня — підвантажити data/ukraine_alarm_snapshot.json з репо.
    Повертає кількість регіонів зі seed.
    """
    global _alerts_mem, _alerts_mem_at
    if list_ukraine_alarm_regions():
        return 0
    path = _repo_snapshot_path()
    if not path.exists():
        return 0
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        alerts = raw.get("alerts") if isinstance(raw, dict) else raw
        if not isinstance(alerts, list) or not alerts:
            return 0
        normalized: list[dict[str, Any]] = []
        for item in alerts:
            if not isinstance(item, dict) or not item.get("activeAlerts"):
                continue
            norm = normalize_alert_region(item)
            if norm and norm.get("activeAlerts"):
                normalized.append(norm)
            elif item.get("regionId"):
                normalized.append(item)
        if not normalized:
            return 0
        replace_ukraine_alarm_snapshot(normalized, source="git-seed")
        _alerts_mem = list(normalized)
        _alerts_mem_at = 0.0
        logger.info(
            "Ukraine Alarm seeded from repo snapshot: %s region(s)", len(normalized)
        )
        return len(normalized)
    except Exception as e:
        logger.warning("seed ukraine alarm from repo failed: %s", e)
        return 0


def hydrate_alerts_cache_from_db() -> int:
    """Підвантажити знімок з БД у памʼять (startup fallback)."""
    global _alerts_mem, _alerts_mem_at
    rows = list_ukraine_alarm_regions()
    _alerts_mem = list(rows)
    # Застарілий TTL, щоб bootstrap міг одразу зробити force GET
    _alerts_mem_at = 0.0
    return len(rows)


def _region_feed_state(region: dict[str, Any] | None) -> dict[str, Any] | None:
    if not region or not isinstance(region, dict):
        return None
    active = region.get("activeAlerts") or []
    if not active:
        return None
    types = sorted(
        {
            str(a.get("type") or "UNKNOWN")
            for a in active
            if isinstance(a, dict)
        }
    )
    return {
        "region_id": str(region.get("regionId") or ""),
        "region_name": region.get("regionName") or str(region.get("regionId") or ""),
        "region_type": region.get("regionType") or "Null",
        "danger": region_danger_level(active) or "red",
        "types": types,
    }


def record_alert_transitions(
    before: list | None,
    after: list | None,
    *,
    source: str,
) -> int:
    """Порівнює знімки й пише start / level_change / end у стрічку подій."""
    prev_map = {
        str(r.get("regionId")): r
        for r in (before or [])
        if isinstance(r, dict) and r.get("regionId")
    }
    next_map = {
        str(r.get("regionId")): r
        for r in (after or [])
        if isinstance(r, dict) and r.get("regionId")
    }
    n = 0
    for rid, reg in next_map.items():
        nxt = _region_feed_state(reg)
        if not nxt:
            continue
        prv_reg = prev_map.get(rid)
        prv = _region_feed_state(prv_reg)
        try:
            if not prv:
                append_ukraine_alarm_event(
                    event_type="start",
                    region_id=rid,
                    region_name=nxt["region_name"],
                    region_type=nxt["region_type"],
                    danger_level=nxt["danger"],
                    prev_danger=None,
                    alert_types=nxt["types"],
                    source=source,
                )
                n += 1
            elif prv["danger"] != nxt["danger"]:
                append_ukraine_alarm_event(
                    event_type="level_change",
                    region_id=rid,
                    region_name=nxt["region_name"],
                    region_type=nxt["region_type"],
                    danger_level=nxt["danger"],
                    prev_danger=prv["danger"],
                    alert_types=nxt["types"],
                    source=source,
                )
                n += 1
        except Exception as e:
            logger.debug("alarm event append failed: %s", e)
    for rid, reg in prev_map.items():
        if rid in next_map:
            continue
        prv = _region_feed_state(reg)
        if not prv:
            continue
        try:
            append_ukraine_alarm_event(
                event_type="end",
                region_id=rid,
                region_name=prv["region_name"],
                region_type=prv["region_type"],
                danger_level=None,
                prev_danger=prv["danger"],
                alert_types=prv["types"],
                source=source,
            )
            n += 1
        except Exception as e:
            logger.debug("alarm event append failed: %s", e)
    return n


def ensure_feed_seed_from_snapshot() -> int:
    """Якщо стрічка порожня — зафіксувати поточні активні регіони як start."""
    try:
        if list_ukraine_alarm_events(1):
            return 0
    except Exception:
        return 0
    n = 0
    for reg in list_ukraine_alarm_regions():
        st = _region_feed_state(reg)
        if not st:
            continue
        try:
            append_ukraine_alarm_event(
                event_type="start",
                region_id=st["region_id"],
                region_name=st["region_name"],
                region_type=st["region_type"],
                danger_level=st["danger"],
                prev_danger=None,
                alert_types=st["types"],
                source="seed",
            )
            n += 1
        except Exception:
            continue
    return n


async def bootstrap_ukraine_alarm_snapshot() -> int:
    """
    При старті бота: force GET /alerts → памʼять + SQLite (повна заміна знімка).
    Якщо API недоступне — лишаємо hydrate/seed з БД/репо.
    """
    data = await get_ukraine_alerts(force=True)
    if data is not None:
        export_ukraine_alarm_snapshot_to_repo(data)
        try:
            ensure_feed_seed_from_snapshot()
        except Exception:
            pass
        logger.info(
            "Ukraine Alarm snapshot bootstrapped from API: %s region(s)",
            len(data),
        )
        return len(data)
    cached = peek_cached_ukraine_alerts() or []
    try:
        ensure_feed_seed_from_snapshot()
    except Exception:
        pass
    logger.warning(
        "Ukraine Alarm bootstrap API failed (%s) — using DB/cache: %s region(s)",
        get_alerts_last_error() or "unknown",
        len(cached),
    )
    return len(cached)


def _set_alerts_mem(
    alerts: list,
    *,
    persist: bool = True,
    source: str = "api",
    full_replace: bool = True,
) -> None:
    global _alerts_mem, _alerts_mem_at, _alerts_last_error
    _alerts_mem = list(alerts)
    _alerts_mem_at = time.monotonic()
    _alerts_last_error = None
    if not persist:
        return
    _write_disk_cache(_alerts_mem)
    try:
        if full_replace:
            replace_ukraine_alarm_snapshot(_alerts_mem, source=source)
        else:
            # інкрементально вже збережено в apply_webhook_regions
            pass
    except Exception as e:
        logger.warning("alerts DB persist failed: %s", e)


def normalize_alert_region(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Нормалізує AlertRegionModel (camelCase / snake_case) до внутрішнього dict."""
    if not isinstance(payload, dict):
        return None
    rid = payload.get("regionId")
    if rid is None:
        rid = payload.get("region_id")
    if rid is None:
        return None
    rid = str(rid)
    region_type = payload.get("regionType") or payload.get("region_type") or "Null"
    region_name = payload.get("regionName") or payload.get("region_name") or rid
    region_eng = payload.get("regionEngName") or payload.get("region_eng_name") or ""
    last_update = payload.get("lastUpdate") or payload.get("last_update")
    raw_alerts = payload.get("activeAlerts")
    if raw_alerts is None:
        raw_alerts = payload.get("active_alerts")
    if not isinstance(raw_alerts, list):
        raw_alerts = []

    active: list[dict[str, Any]] = []
    for a in raw_alerts:
        if not isinstance(a, dict):
            continue
        a_rid = a.get("regionId")
        if a_rid is None:
            a_rid = a.get("region_id")
        levels_raw = a.get("activeAlertLevels")
        if levels_raw is None:
            levels_raw = a.get("active_alert_levels")
        levels_norm: list[dict[str, str]] = []
        if isinstance(levels_raw, list):
            for lv in levels_raw:
                code = _level_code_from_item(lv)
                if not code:
                    continue
                # Canonical Title-case як в Ukraine Alarm API ("Red"/"Yellow")
                entry: dict[str, str] = {"alertLevel": code.capitalize()}
                if isinstance(lv, dict):
                    reason = lv.get("reason")
                    created = lv.get("createdAt") or lv.get("created_at")
                    if reason is not None:
                        entry["reason"] = str(reason)
                    if created is not None:
                        entry["createdAt"] = str(created)
                levels_norm.append(entry)
        active.append(
            {
                "regionId": str(a_rid if a_rid is not None else rid),
                "regionType": a.get("regionType") or a.get("region_type") or region_type,
                "type": a.get("type") or "UNKNOWN",
                "lastUpdate": a.get("lastUpdate") or a.get("last_update") or last_update,
                "activeAlertLevels": levels_norm,
            }
        )

    return {
        "regionId": rid,
        "regionType": str(region_type),
        "regionName": str(region_name),
        "regionEngName": str(region_eng),
        "lastUpdate": last_update,
        "activeAlerts": active,
    }


def resolve_oblast_key(api_region_id: str) -> str | None:
    """API regionId (State/District/Community) → наш ключ області (kharkiv, …)."""
    rid = str(api_region_id)
    return REGION_ID_TO_OBLAST.get(rid) or OBLAST_ID_TO_KEY.get(rid)


def _remember_region_meta(region: dict[str, Any]) -> None:
    rid = str(region.get("regionId") or "")
    if not rid:
        return
    active = region.get("activeAlerts") or []
    types = [
        str(a.get("type") or "UNKNOWN")
        for a in active
        if isinstance(a, dict)
    ]
    danger = region_danger_level(active)
    _region_meta[rid] = {
        "region_id": rid,
        "region_name": region.get("regionName") or rid,
        "region_type": region.get("regionType") or "Null",
        "alert_types": types or ["UNKNOWN"],
        "alert_types_ua": [ALERT_TYPE_UA.get(t, t) for t in (types or ["UNKNOWN"])],
        "danger_level": danger,
        "oblast_key": resolve_oblast_key(rid),
        "last_update": region.get("lastUpdate"),
    }


def _merge_alert_levels(
    previous: dict[str, Any], incoming: dict[str, Any]
) -> dict[str, Any]:
    """
    Якщо новий webhook не містить activeAlertLevels, лишаємо рівні з попереднього
    знімка для того ж type (щоб жовті не зникали після урізаного payload).
    """
    prev_by_type: dict[str, list] = {}
    for a in previous.get("activeAlerts") or []:
        if not isinstance(a, dict):
            continue
        t = str(a.get("type") or "UNKNOWN").upper()
        levels = a.get("activeAlertLevels") or []
        if levels:
            prev_by_type[t] = levels

    merged_alerts: list[dict[str, Any]] = []
    for a in incoming.get("activeAlerts") or []:
        if not isinstance(a, dict):
            continue
        item = dict(a)
        t = str(item.get("type") or "UNKNOWN").upper()
        if not (item.get("activeAlertLevels") or []) and t in prev_by_type:
            item["activeAlertLevels"] = list(prev_by_type[t])
        merged_alerts.append(item)

    out = dict(incoming)
    out["activeAlerts"] = merged_alerts
    return out


def apply_webhook_regions(payload: Any) -> list[dict[str, Any]]:
    """
    Застосовує webhook AlertRegionModel (один або список) до in-memory кешу.
    Порожній activeAlerts = відбій → прибираємо регіон зі списку активних.
    Повертає список нормалізованих подій.
    """
    events: list[dict[str, Any]] = []
    if isinstance(payload, list):
        for item in payload:
            norm = normalize_alert_region(item) if isinstance(item, dict) else None
            if norm:
                events.append(norm)
    elif isinstance(payload, dict):
        norm = normalize_alert_region(payload)
        if norm:
            events.append(norm)

    if not events:
        return []

    current = list(peek_cached_ukraine_alerts() or [])
    by_id = {str(r.get("regionId")): r for r in current if isinstance(r, dict)}
    before_snap = list(by_id.values())

    for ev in events:
        rid = ev["regionId"]
        if ev.get("activeAlerts"):
            # Webhook інколи без activeAlertLevels — не затираємо відомі рівні
            prev = by_id.get(rid)
            if prev:
                ev = _merge_alert_levels(prev, ev)
            _remember_region_meta(ev)
            by_id[rid] = ev
            try:
                upsert_ukraine_alarm_region(ev)
            except Exception as e:
                logger.warning("upsert ukraine_alarm_region %s: %s", rid, e)
        else:
            by_id.pop(rid, None)
            try:
                delete_ukraine_alarm_region(rid)
            except Exception as e:
                logger.warning("delete ukraine_alarm_region %s: %s", rid, e)
            # НЕ чистимо _region_meta тут — process_single_channel читає meta для тексту відбою.
            # Приберемо після розсилки в process_alert_changes.

    after_snap = list(by_id.values())
    try:
        record_alert_transitions(before_snap, after_snap, source="webhook")
    except Exception as e:
        logger.debug("webhook feed transitions failed: %s", e)

    # mem + disk; БД уже оновлена інкрементально
    _set_alerts_mem(after_snap, persist=True, source="webhook", full_replace=False)
    return events


def index_active_api_regions(alerts: list | None) -> dict[str, dict[str, Any]]:
    """regionId → {name, type, types, danger_level, oblast_key, …} лише з activeAlerts."""
    out: dict[str, dict[str, Any]] = {}
    for region in alerts or []:
        if not isinstance(region, dict):
            continue
        rid = str(region.get("regionId") or "")
        if not rid:
            continue
        active = region.get("activeAlerts") or []
        if not active:
            continue
        types = sorted(
            {
                str(a.get("type") or "UNKNOWN")
                for a in active
                if isinstance(a, dict)
            }
        )
        danger = region_danger_level(active) or "red"
        info = {
            "region_id": rid,
            "region_name": region.get("regionName") or rid,
            "region_type": region.get("regionType") or "Null",
            "alert_types": types,
            "alert_types_ua": [ALERT_TYPE_UA.get(t, t) for t in types],
            "danger_level": danger,
            "oblast_key": resolve_oblast_key(rid),
            "last_update": region.get("lastUpdate"),
        }
        _region_meta[rid] = info
        out[rid] = info
    return out


def list_active_regions(alerts: list | None) -> list[dict[str, Any]]:
    """Плоский список активних регіонів API (громада/район/область) для status page."""
    rows: list[dict[str, Any]] = []
    for region in alerts or []:
        if not isinstance(region, dict):
            continue
        rid = str(region.get("regionId") or "")
        active = region.get("activeAlerts") or []
        if not rid or not active:
            continue
        types = sorted(
            {
                str(a.get("type") or "UNKNOWN")
                for a in active
                if isinstance(a, dict)
            }
        )
        danger = region_danger_level(active) or "red"
        # Рівні повітряної — окремо (як на map.ukrainealarm.com)
        air_levels: set[str] = set()
        for a in active:
            if isinstance(a, dict) and str(a.get("type") or "").upper() == "AIR":
                air_levels |= extract_alert_levels(a)
        oblast_key = resolve_oblast_key(rid)
        rows.append(
            {
                "id": rid,
                "name": region.get("regionName") or rid,
                "region_type": region.get("regionType") or "Null",
                "types": types,
                "danger": danger,
                "levels": sorted(air_levels),
                "oblast_key": oblast_key,
                "oblast_name": region_names.get(oblast_key, oblast_key or "") if oblast_key else "",
                "last_update": region.get("lastUpdate"),
                "alerts": active,
            }
        )
    rows.sort(
        key=lambda r: (
            0 if r["danger"] == "red" else 1,
            r.get("oblast_name") or "",
            r.get("name") or "",
        )
    )
    return rows


def aggregate_alerts_by_oblast(alerts: list, region_id_to_oblast: dict[str, str]) -> dict[str, dict]:
    """Для карти: зведення громад у області + max danger (yellow/red)."""
    result: dict[str, dict] = {
        key: {
            "has_alert": False,
            "types": set(),
            "danger": None,
            "active_regions": [],
        }
        for key in STATIC_REGION_MAPPING
    }
    for region in alerts or []:
        region_id = str(region.get("regionId", ""))
        region_name = region.get("regionName", "")
        active = region.get("activeAlerts", [])
        if not active:
            continue
        oblast_key = (
            region_id_to_oblast.get(region_id)
            or OBLAST_ID_TO_KEY.get(region_id)
            or resolve_oblast_key(region_id)
        )
        if not oblast_key:
            continue
        if oblast_key not in result:
            result[oblast_key] = {
                "has_alert": False,
                "types": set(),
                "danger": None,
                "active_regions": [],
            }
        types = [a.get("type", "UNKNOWN") for a in active]
        danger = region_danger_level(active) or "red"
        result[oblast_key]["has_alert"] = True
        result[oblast_key]["types"].update(types)
        result[oblast_key]["danger"] = max_danger(result[oblast_key].get("danger"), danger)
        result[oblast_key]["active_regions"].append(
            {
                "id": region_id,
                "name": region_name,
                "types": types,
                "danger": danger,
                "region_type": region.get("regionType"),
            }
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
    Без force повторний запит не раніше ніж ALERTS_CACHE_TTL_SEC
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
                normalized = []
                for item in data:
                    norm = normalize_alert_region(item) if isinstance(item, dict) else None
                    if norm and norm.get("activeAlerts"):
                        normalized.append(norm)
                before = list(_alerts_mem) if _alerts_mem else list_ukraine_alarm_regions()
                try:
                    record_alert_transitions(before, normalized, source="api")
                except Exception as e:
                    logger.debug("api feed transitions failed: %s", e)
                _set_alerts_mem(normalized, persist=True, source="api", full_replace=True)
                _alerts_next_fetch_at = time.monotonic()
                return normalized

            body = (response.text or "")[:200]
            cooldown = _ALERTS_429_COOLDOWN_SEC
            if response.status_code == 429:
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


def _apply_placeholders(text: str, alert_info: dict) -> str:
    region_name = alert_info.get("region_name") or ""
    types = alert_info.get("alert_types_ua") or alert_info.get("alert_types") or []
    oblast_key = alert_info.get("oblast_key")
    oblast_name = region_names.get(oblast_key, oblast_key or "") if oblast_key else ""
    region_type = str(alert_info.get("region_type") or "")
    region_type_ua = REGION_TYPE_UA.get(region_type, region_type)
    danger = str(alert_info.get("danger_level") or "").lower()
    danger_ua = DANGER_LEVEL_UA.get(danger, danger)

    text = text.replace("{region_name}", region_name)
    text = text.replace("{alert_types}", ", ".join(types))
    text = text.replace("{oblast_name}", oblast_name)
    text = text.replace("{region_type}", region_type_ua)
    text = text.replace("{danger_level}", danger_ua)
    return text


_MSG_LIMIT = 4096
_CAPTION_LIMIT = 1024
# Permanent delivery failures → pause alerts for this chat (stop ERROR spam).
_PERMANENT_SEND_MARKERS = (
    "CHAT NOT FOUND",
    "CHAT_NOT_FOUND",
    "CHANNEL INVALID",
    "CHANNEL_INVALID",
    "BOT WAS KICKED",
    "BOT_WAS_KICKED",
    "BOT IS NOT A MEMBER",
    "BOT_IS_NOT_A_MEMBER",
    "NEED ADMINISTRATOR",
    "NOT ENOUGH RIGHTS",
    "HAVE NO RIGHTS",
    "CHAT WRITE FORBIDDEN",
    "CHAT_WRITE_FORBIDDEN",
    "USER IS DEACTIVATED",
    "PEER ID INVALID",
    "GROUP CHAT WAS UPGRADED",
    "CHAT ID IS EMPTY",
    "BOT WAS BLOCKED",
    "GROUP CHAT WAS DELETED",
    "BOT CAN'T INITIATE",
    "BOT CANT INITIATE",
)
_PARSE_ENTITY_MARKERS = (
    "CAN'T PARSE ENTITIES",
    "CANT PARSE ENTITIES",
    "CANNOT PARSE ENTITIES",
    "UNSUPPORTED START TAG",
    "UNCLOSED START TAG",
)
_TRANSIENT_MARKERS = (
    "TIMED OUT",
    "TIMEOUT",
    "CONNECTION RESET",
    "SERVER DISCONNECTED",
    "TEMPORARY FAILURE",
    "NETWORK",
    "BAD GATEWAY",
    "RETRY AFTER",
    "FLOOD",
    "TOO MANY REQUESTS",
)
_send_fail_streak: dict[int, int] = {}
_PAUSE_AFTER_FAILS = int(os.getenv("ALERTS_PAUSE_AFTER_FAILS", "3") or "3")


def _clip_html(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - 1)]
    amp = cut.rfind("&")
    if amp != -1 and ";" not in cut[amp:]:
        cut = cut[:amp]
    lt, gt = cut.rfind("<"), cut.rfind(">")
    if lt > gt:
        cut = cut[:lt]
    return cut.rstrip() + "…"


def _classify_send_error(exc: BaseException) -> str:
    """permanent | parse | transient | other"""
    err = str(exc or "").upper().replace("_", " ")
    name = type(exc).__name__
    if name in ("TelegramForbiddenError", "TelegramNotFound"):
        return "permanent"
    if name in ("TelegramNetworkError", "TelegramRetryAfter"):
        return "transient"
    if any(m.replace("_", " ") in err for m in _PERMANENT_SEND_MARKERS) or "FORBIDDEN" in err:
        return "permanent"
    if any(m.replace("_", " ") in err for m in _PARSE_ENTITY_MARKERS):
        return "parse"
    if any(m.replace("_", " ") in err for m in _TRANSIENT_MARKERS):
        return "transient"
    return "other"


def _html_to_plain(text_html: str) -> str:
    from html import unescape

    plain = re.sub(r"<[^>]+>", "", text_html or "")
    return unescape(plain).strip()


async def _pause_alerts_chat(chat_id: int, reason: str) -> None:
    try:
        from database_functions.alerts_db import pause_channel_alerts_by_chat_id

        paused = pause_channel_alerts_by_chat_id(chat_id, reason=reason)
    except Exception:
        logger.exception("pause alerts chat failed chat_id=%s", chat_id)
        return
    if not paused:
        return
    titles = ", ".join(
        (p.get("channel_title") or p.get("channel_id") or "?") for p in paused[:5]
    )
    logger.warning(
        "alerts auto-paused chat_id=%s (%s row(s)): %s | %s",
        chat_id,
        len(paused),
        titles,
        reason[:200],
    )
    try:
        from utils.admin_notifications import notify_admins

        await notify_admins(
            "⏸ <b>Тривоги вимкнено автоматично</b>\n"
            f"Канал/чат: <code>{chat_id}</code>\n"
            f"{titles}\n\n"
            f"<code>{reason[:400]}</code>\n\n"
            "<i>Бот не може писати сюди (вигнаний / немає прав / чат видалено). "
            "Увімкніть знову в налаштуваннях після виправлення.</i>",
            alert_key=f"alerts_auto_pause_{chat_id}",
            cooldown_seconds=86400,
        )
    except Exception:
        pass


async def _send_html(
    chat_id: int,
    text_html: str,
    *,
    media_file_id: str | None = None,
    media_type: str = "photo",
) -> bool:
    from app import runtime

    bot = runtime.bot
    if bot is None:
        logger.error("bot is not initialized")
        return False
    caption = _clip_html(text_html or "", _MSG_LIMIT)

    async def _send_media(parse_mode: str | None, body: str) -> None:
        use_caption = body if body and len(body) <= _CAPTION_LIMIT else None
        mt = (media_type or "photo").lower()
        kwargs = {
            "caption": use_caption or None,
            "parse_mode": parse_mode if use_caption else None,
        }
        if mt == "video":
            await bot.send_video(chat_id, media_file_id, **kwargs)
        elif mt == "animation":
            await bot.send_animation(chat_id, media_file_id, **kwargs)
        else:
            await bot.send_photo(chat_id, media_file_id, **kwargs)
        if body and use_caption is None:
            await bot.send_message(
                chat_id,
                _clip_html(body, _MSG_LIMIT),
                parse_mode=parse_mode,
                disable_web_page_preview=True,
            )

    async def _send_text(parse_mode: str | None, body: str) -> None:
        await bot.send_message(
            chat_id,
            _clip_html(body, _MSG_LIMIT),
            parse_mode=parse_mode,
            disable_web_page_preview=True,
        )

    try:
        if media_file_id:
            try:
                await _send_media("HTML", caption)
            except Exception as media_exc:
                kind = _classify_send_error(media_exc)
                if kind == "parse":
                    # Broken HTML / bad caption → plain text + media without caption parse
                    plain = _html_to_plain(caption) or caption
                    await _send_media(None, plain)
                else:
                    raise
        else:
            if not caption.strip():
                return False
            try:
                await _send_text("HTML", caption)
            except Exception as text_exc:
                if _classify_send_error(text_exc) == "parse":
                    await _send_text(None, _html_to_plain(caption) or caption)
                else:
                    raise
        _send_fail_streak.pop(int(chat_id), None)
        return True
    except Exception as e:
        kind = _classify_send_error(e)
        cid = int(chat_id)
        if kind == "permanent":
            streak = _send_fail_streak.get(cid, 0) + 1
            _send_fail_streak[cid] = streak
            logger.warning(
                "alert send permanent fail chat=%s streak=%s: %s",
                cid,
                streak,
                e,
            )
            if streak >= max(1, _PAUSE_AFTER_FAILS):
                _send_fail_streak.pop(cid, None)
                await _pause_alerts_chat(cid, str(e))
        elif kind == "transient":
            logger.warning("alert send transient fail chat=%s: %s", cid, e)
        else:
            # Unexpected — log once as warning with message (not exception traceback
            # → avoids TelegramErrorHandler spam to ADMIN_ERROR_CHAT).
            logger.warning("alert send failed chat=%s: %s", cid, e, exc_info=True)
        return False


def _resolve_level_template(settings: dict, level: str) -> tuple[str, str | None, str | None, str]:
    """Повертає (text, entities, file_id, media_type) для жовтої/червоної з legacy fallback."""
    level = (level or "red").lower()
    if level == "yellow":
        own = settings.get("yellow_alert_text")
        if own:
            return (
                own,
                settings.get("yellow_alert_entities"),
                settings.get("yellow_photo_file_id"),
                settings.get("yellow_media_type") or "photo",
            )
        return (
            settings.get("start_alert_text") or "",
            settings.get("start_alert_entities"),
            settings.get("start_photo_file_id"),
            settings.get("start_media_type") or "photo",
        )
    own = settings.get("red_alert_text")
    if own:
        return (
            own,
            settings.get("red_alert_entities"),
            settings.get("red_photo_file_id"),
            settings.get("red_media_type") or "photo",
        )
    return (
        settings.get("start_alert_text") or "",
        settings.get("start_alert_entities"),
        settings.get("start_photo_file_id"),
        settings.get("start_media_type") or "photo",
    )


def _has_level_template(settings: dict, level: str) -> bool:
    text, _ents, file_id, _mt = _resolve_level_template(settings, level)
    return bool((text or "").strip() or file_id)


async def send_level_alert_message(
    channel_id: str,
    region_id: str,
    alert_info: dict,
    settings: dict,
    *,
    level: str,
) -> bool:
    """Пост жовтої або червоної тривоги. True якщо відправлено."""
    level = (level or "red").lower()
    text, ents, file_id, media_type = _resolve_level_template(settings, level)
    if not (text or "").strip() and not file_id:
        logger.warning(
            "alert start skipped channel=%s region=%s level=%s: empty yellow/red/start template",
            channel_id,
            region_id,
            level,
        )
        return False
    payload = dict(alert_info)
    payload["danger_level"] = level
    text = _apply_placeholders(text or "", payload)
    html = _entities_to_html(text, ents) if text else ""
    try:
        return await _send_html(
            int(channel_id),
            html,
            media_file_id=file_id,
            media_type=media_type,
        )
    except (TypeError, ValueError):
        logger.warning("invalid channel_id %s", channel_id)
        return False


async def send_start_alert_message(
    channel_id: str, region_id: str, alert_info: dict, settings: dict
) -> bool:
    """Сумісність: старт = рівень з alert_info.danger_level."""
    level = alert_info.get("danger_level") or "red"
    return await send_level_alert_message(
        channel_id, region_id, alert_info, settings, level=str(level)
    )


async def send_end_alert_message(
    channel_id: str, region_id: str, alert_info: dict, settings: dict
) -> bool:
    text = settings.get("end_alert_text") or ""
    file_id = settings.get("end_photo_file_id")
    if not text.strip() and not file_id:
        return False
    text = _apply_placeholders(text, alert_info) if text else ""
    html = _entities_to_html(text, settings.get("end_alert_entities")) if text else ""
    try:
        return await _send_html(
            int(channel_id),
            html,
            media_file_id=file_id,
            media_type=settings.get("end_media_type") or "photo",
        )
    except (TypeError, ValueError):
        logger.warning("invalid channel_id %s", channel_id)
        return False


def _normalize_stored_danger(alert_type: str | None) -> str:
    """active_alerts.alert_type → YELLOW|RED (старі AIR/… → RED)."""
    t = (alert_type or "").upper()
    if t == "YELLOW":
        return "YELLOW"
    return "RED"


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
        file_id = ch.get("collection_photo_file_id")
        if not text.strip() and not file_id:
            continue
        html = _entities_to_html(text, ch.get("collection_entities")) if text else ""
        try:
            chat_id = int(ch["channel_id"])
        except (TypeError, ValueError):
            continue
        if await _send_html(
            chat_id,
            html,
            media_file_id=file_id,
            media_type=ch.get("collection_media_type") or "photo",
        ):
            update_last_collection_at(ch["user_id"], ch["channel_id"])


def _channel_watches_oblast(settings: dict, oblast_key: str | None) -> bool:
    if settings.get("parse_all"):
        return True
    if not oblast_key:
        return False
    selected = settings.get("regions") or []
    return oblast_key in selected


async def process_single_channel(
    user_id: int,
    channel_id: str,
    settings: dict,
    active_api: dict[str, dict[str, Any]],
    *,
    seed_only: bool = False,
) -> None:
    """
    Пости по кожному API-регіону (громада / район / область).
    Жовта і червона — окремі тексти; зміна рівня (yellow↔red) — новий пост.
    Підписка в UI — області; матчимо через resolve_oblast_key(api_region_id).

    seed_only=True — лише синхронізувати active_alerts без постів (startup bootstrap),
    щоб уже активний Київ не «зʼїв» справжній старт після рестарту.
    """
    rows = get_active_alerts_for_channel(user_id, channel_id)
    active_before = {str(a["region_id"]) for a in rows}
    level_before = {
        str(a["region_id"]): _normalize_stored_danger(a.get("alert_type")) for a in rows
    }

    # Міграція зі старих oblast-ключів у active_alerts → тихо прибираємо
    legacy = active_before & _LEGACY_OBLAST_KEYS
    for lid in legacy:
        remove_active_alert(user_id, channel_id, lid)
        active_before.discard(lid)
        level_before.pop(lid, None)

    relevant_now: dict[str, dict[str, Any]] = {}
    for rid, info in active_api.items():
        if _channel_watches_oblast(settings, info.get("oblast_key")):
            relevant_now[rid] = info

    for rid, info in relevant_now.items():
        new_level = (info.get("danger_level") or "red").upper()
        if new_level not in _DANGER_STORED:
            new_level = "RED"

        if rid not in active_before:
            if seed_only:
                add_active_alert(user_id, channel_id, rid, new_level)
                active_before.add(rid)
                level_before[rid] = new_level
                continue
            if not _has_level_template(settings, new_level.lower()):
                logger.warning(
                    "skip start mark channel=%s region=%s (%s) level=%s: no template",
                    channel_id,
                    rid,
                    info.get("region_name"),
                    new_level,
                )
                continue
            sent = await send_level_alert_message(
                channel_id, rid, info, settings, level=new_level.lower()
            )
            if not sent:
                logger.warning(
                    "start post failed channel=%s region=%s — not marking active",
                    channel_id,
                    rid,
                )
                continue
            add_active_alert(user_id, channel_id, rid, new_level)
            active_before.add(rid)
            level_before[rid] = new_level
            continue

        prev_level = level_before.get(rid) or "RED"
        if prev_level != new_level:
            if seed_only:
                add_active_alert(user_id, channel_id, rid, new_level)
                level_before[rid] = new_level
                continue
            if not _has_level_template(settings, new_level.lower()):
                # Рівень у БД оновлюємо, щоб не спамити на кожному sync, але пост не шлемо.
                add_active_alert(user_id, channel_id, rid, new_level)
                level_before[rid] = new_level
                continue
            sent = await send_level_alert_message(
                channel_id, rid, info, settings, level=new_level.lower()
            )
            if sent:
                add_active_alert(user_id, channel_id, rid, new_level)
                level_before[rid] = new_level

    if seed_only:
        # Під час bootstrap не шлемо відбої — лише прибираємо «зайві» якщо їх немає в API.
        for rid in list(active_before):
            if rid not in relevant_now:
                remove_active_alert(user_id, channel_id, rid)
                active_before.discard(rid)
        return

    # Відбій по кожному регіону, якого більше немає в API
    for rid in list(active_before):
        if rid in relevant_now:
            continue
        meta = dict(_region_meta.get(rid) or {})
        if not meta:
            prev = level_before.get(rid) or "RED"
            meta = {
                "region_id": rid,
                "region_name": rid,
                "region_type": "Null",
                "alert_types": ["UNKNOWN"],
                "alert_types_ua": [ALERT_TYPE_UA.get("UNKNOWN", "UNKNOWN")],
                "danger_level": prev.lower(),
                "oblast_key": resolve_oblast_key(rid),
            }
        await send_end_alert_message(channel_id, rid, meta, settings)
        remove_active_alert(user_id, channel_id, rid)
        active_before.discard(rid)


async def process_alert_changes(
    *, use_network: bool = True, seed_only: bool = False
) -> None:
    """
    Sync каналів із поточним знімком активних регіонів.
    use_network=True спочатку оновлює знімок API→БД навіть без підписаних каналів.
    use_network=False — лише кеш (після webhook upsert / після bootstrap).
    seed_only=True — без постів (startup), лише вирівняти active_alerts.
    """
    if use_network:
        alerts_data = await get_ukraine_alerts_with_retry()
    else:
        alerts_data = peek_cached_ukraine_alerts()

    if alerts_data is None:
        if not seed_only:
            await process_collection_posts()
        return

    channels = get_active_alerts_channels()
    if not channels:
        if not seed_only:
            await process_collection_posts()
        return

    active_api = index_active_api_regions(alerts_data)

    for channel in channels:
        user_id = channel["user_id"]
        channel_id = channel["channel_id"]
        if not channel.get("parse_all") and not (channel.get("regions") or []):
            continue
        try:
            await process_single_channel(
                user_id, channel_id, channel, active_api, seed_only=seed_only
            )
        except Exception:
            logger.exception("channel alerts %s", channel_id)

    # Після відбоїв — прибрати meta регіонів, яких уже немає в знімку
    active_ids = set(active_api.keys())
    for rid in list(_region_meta.keys()):
        if rid not in active_ids:
            _region_meta.pop(rid, None)

    if not seed_only:
        await process_collection_posts()
