"""Ukraine Alarm webhook: local HTTP server + register URL with api.ukrainealarm.com."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx
from aiohttp import web
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

_ALERTS_API = "https://api.ukrainealarm.com/api/v3"
_runner: web.AppRunner | None = None
_site: web.TCPSite | None = None
_process_lock = asyncio.Lock()
_debounce_task: asyncio.Task | None = None


def alerts_key() -> str | None:
    raw = (os.getenv("ALERTS_KEY") or "").strip()
    return raw or None


def public_base_url() -> str:
    """
    Public HTTPS base for Ukraine Alarm callbacks.
    Local: set PUBLIC_BASE_URL to ngrok https URL.
    Server default: https://skypost.telebots.site
    """
    raw = (os.getenv("PUBLIC_BASE_URL") or os.getenv("ALERTS_WEBHOOK_BASE_URL") or "").strip()
    if raw:
        return raw.rstrip("/")
    return "https://skypost.telebots.site"


def alerts_webhook_path() -> str:
    path = (os.getenv("ALERTS_WEBHOOK_PATH") or "/webhooks/ukraine-alarm").strip()
    if not path.startswith("/"):
        path = "/" + path
    return path.rstrip("/") or "/webhooks/ukraine-alarm"


def alerts_webhook_url() -> str:
    return f"{public_base_url()}{alerts_webhook_path()}"


def alerts_http_host() -> str:
    return (os.getenv("ALERTS_HTTP_HOST") or "0.0.0.0").strip() or "0.0.0.0"


def alerts_http_port() -> int:
    try:
        return int(os.getenv("ALERTS_HTTP_PORT") or "8080")
    except ValueError:
        return 8080


async def register_ukraine_alarm_webhook(url: str | None = None) -> bool:
    """POST then PATCH webHookUrl at Ukraine Alarm API (retries on 429)."""
    key = alerts_key()
    if not key:
        logger.error("ALERTS_KEY missing — cannot register webhook")
        return False
    target = (url or alerts_webhook_url()).strip()
    if not target.startswith("https://"):
        logger.error("Webhook URL must be https:// (got %s)", target)
        return False
    headers = {
        "Authorization": key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    body = {"webHookUrl": target}

    async def _once(client: httpx.AsyncClient, method: str) -> httpx.Response:
        return await client.request(
            method, f"{_ALERTS_API}/webhook", headers=headers, json=body
        )

    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        for attempt in range(3):
            post = await _once(client, "POST")
            if post.status_code in (200, 201, 204):
                logger.info("Ukraine Alarm webhook registered (POST): %s", target)
                return True
            if post.status_code == 429:
                wait = 65 if attempt == 0 else 70
                logger.warning("Ukraine Alarm POST 429 — wait %ss (attempt %s)", wait, attempt + 1)
                await asyncio.sleep(wait)
                continue
            if post.status_code in (400, 409, 422):
                logger.info(
                    "Ukraine Alarm POST webhook %s — trying PATCH. body=%s",
                    post.status_code,
                    (post.text or "")[:200],
                )
            else:
                logger.warning(
                    "Ukraine Alarm POST webhook %s: %s",
                    post.status_code,
                    (post.text or "")[:300],
                )
            break

        for attempt in range(3):
            patch = await _once(client, "PATCH")
            if patch.status_code in (200, 201, 204):
                logger.info("Ukraine Alarm webhook updated (PATCH): %s", target)
                return True
            if patch.status_code == 429:
                wait = 65 if attempt == 0 else 70
                logger.warning("Ukraine Alarm PATCH 429 — wait %ss (attempt %s)", wait, attempt + 1)
                await asyncio.sleep(wait)
                continue
            logger.error(
                "Ukraine Alarm PATCH webhook failed %s: %s",
                patch.status_code,
                (patch.text or "")[:300],
            )
            return False
        return False


async def unregister_ukraine_alarm_webhook(url: str | None = None) -> None:
    key = alerts_key()
    if not key:
        return
    target = (url or alerts_webhook_url()).strip()
    headers = {
        "Authorization": key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
            await client.request(
                "DELETE",
                f"{_ALERTS_API}/webhook",
                headers=headers,
                json={"webHookUrl": target},
            )
    except Exception:
        logger.exception("unregister ukraine alarm webhook")


_pending_webhook_payloads: list[Any] = []


async def _debounced_process_alert_changes() -> None:
    """Зливає burst webhook-подій → оновлює кеш AlertRegionModel → пости по громадах."""
    await asyncio.sleep(1.2)
    async with _process_lock:
        from utils.alerts_service import apply_webhook_regions, process_alert_changes

        payloads = list(_pending_webhook_payloads)
        _pending_webhook_payloads.clear()
        applied = 0
        for payload in payloads:
            events = apply_webhook_regions(payload)
            applied += len(events)
        if applied:
            logger.info("ukraine-alarm webhook applied %s region event(s) from cache", applied)
            # Без GET /alerts — працюємо з кешем, оновленим вебхуком
            await process_alert_changes(use_network=False)
        else:
            # ping / порожнє тіло — повний sync (рідко)
            await process_alert_changes(use_network=True)


def _schedule_process(payload: Any = None) -> None:
    global _debounce_task
    if payload is not None:
        _pending_webhook_payloads.append(payload)
    if _debounce_task and not _debounce_task.done():
        _debounce_task.cancel()
    _debounce_task = asyncio.create_task(_debounced_process_alert_changes())


async def handle_ukraine_alarm_webhook(request: web.Request) -> web.Response:
    """
    Webhook Ukraine Alarm API v3: тіло = AlertRegionModel або list[AlertRegionModel].
    regionType: State | District | Community; порожній activeAlerts = відбій.
    """
    try:
        payload: Any = await request.json()
    except Exception:
        payload = None
        raw = await request.text()
        logger.warning("ukraine-alarm webhook non-json body: %s", (raw or "")[:200])

    if isinstance(payload, dict):
        rid = payload.get("regionId") or payload.get("region_id")
        name = payload.get("regionName") or payload.get("region_name")
        rtype = payload.get("regionType") or payload.get("region_type")
        active = payload.get("activeAlerts") or payload.get("active_alerts") or []
        logger.info(
            "ukraine-alarm webhook: region=%s (%s) type=%s active=%s",
            rid,
            name,
            rtype,
            len(active) if isinstance(active, list) else active,
        )
    elif isinstance(payload, list):
        logger.info("ukraine-alarm webhook: list len=%s", len(payload))
    else:
        logger.info("ukraine-alarm webhook: ping/empty")

    _schedule_process(payload)
    return web.json_response({"ok": True})


async def handle_health(request: web.Request) -> web.Response:
    return web.json_response(
        {
            "ok": True,
            "service": "skypost-alerts",
            "webhook": alerts_webhook_url(),
            "status_page": alerts_webhook_url(),
        }
    )


async def handle_alerts_status_page(request: web.Request) -> web.Response:
    """GET на webhook URL — публічна сторінка зі списком тривог."""
    from utils.alerts_status_page import load_alerts_snapshot, render_alerts_status_html

    view = await load_alerts_snapshot()
    html_body = render_alerts_status_html(view)
    return web.Response(
        text=html_body,
        content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "public, max-age=30"},
    )


async def handle_alerts_status_json(request: web.Request) -> web.Response:
    from utils.alerts_status_page import load_alerts_snapshot

    view = await load_alerts_snapshot()
    # JSON без зайвого HTML; sets → lists already
    payload = {
        "ok": not bool(view.get("error")),
        "generated_at": view.get("generated_at"),
        "cached": view.get("cached"),
        "error": view.get("error"),
        "active_oblasts": view.get("active_oblasts"),
        "quiet_oblasts": view.get("quiet_oblasts"),
        "total_api_regions": view.get("total_api_regions"),
        "oblasts_on": view.get("oblasts_on"),
        "oblasts_off": [
            {"key": r["key"], "title": r["title"]} for r in (view.get("oblasts_off") or [])
        ],
        "orphans": view.get("orphans"),
    }
    return web.json_response(payload)


def build_alerts_app() -> web.Application:
    app = web.Application()
    path = alerts_webhook_path()
    app.router.add_post(path, handle_ukraine_alarm_webhook)
    # GET — сторінка статусу (провайдер може пінгнути; повертаємо 200 HTML)
    app.router.add_get(path, handle_alerts_status_page)
    app.router.add_get(f"{path}/json", handle_alerts_status_json)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/", handle_alerts_status_page)
    return app


async def start_alerts_http_server() -> None:
    global _runner, _site
    if _runner is not None:
        return
    app = build_alerts_app()
    _runner = web.AppRunner(app)
    await _runner.setup()
    host = alerts_http_host()
    port = alerts_http_port()
    _site = web.TCPSite(_runner, host, port)
    await _site.start()
    logger.info(
        "Alerts HTTP listening on %s:%s → public %s",
        host,
        port,
        alerts_webhook_url(),
    )


async def stop_alerts_http_server() -> None:
    global _runner, _site, _debounce_task
    if _debounce_task and not _debounce_task.done():
        _debounce_task.cancel()
        _debounce_task = None
    if _site is not None:
        await _site.stop()
        _site = None
    if _runner is not None:
        await _runner.cleanup()
        _runner = None
