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
_pending_webhook_payloads: list[Any] = []
_wake_event: asyncio.Event | None = None
_worker_task: asyncio.Task | None = None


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


_last_webhook_register: dict[str, Any] = {
    "ok": None,
    "method": None,
    "status": None,
    "url": None,
    "error": None,
}


def last_webhook_register_info() -> dict[str, Any]:
    return dict(_last_webhook_register)


def _set_register_info(
    *,
    ok: bool,
    method: str | None,
    status: int | None,
    url: str,
    error: str | None = None,
) -> None:
    _last_webhook_register.update(
        {
            "ok": ok,
            "method": method,
            "status": status,
            "url": url,
            "error": error,
        }
    )


async def register_ukraine_alarm_webhook(url: str | None = None) -> bool:
    """
    Підписка на webhook Ukraine Alarm (1 URL на API-ключ).

    Важливо:
    - POST = перша підписка
    - PATCH = оновити/підтвердити URL існуючої підписки
    - Раніше при POST 200 ми одразу return True і НЕ робили PATCH.
      Якщо підписка вже була (або «зламалась» після помилок доставки),
      POST часто нічого не змінює → вебхуки перестають приходити.
    - Ліміт API ~1 req/хв на ключ (разом із GET /alerts) — між спробами чекаємо.
    """
    key = alerts_key()
    if not key:
        logger.error("ALERTS_KEY missing — cannot register webhook")
        _set_register_info(ok=False, method=None, status=None, url="", error="no ALERTS_KEY")
        return False
    target = (url or alerts_webhook_url()).strip()
    if not target.startswith("https://"):
        logger.error("Webhook URL must be https:// (got %s)", target)
        _set_register_info(
            ok=False, method=None, status=None, url=target, error="url must be https"
        )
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

    async def _with_429_retries(
        client: httpx.AsyncClient, method: str, *, attempts: int = 3
    ) -> httpx.Response:
        last: httpx.Response | None = None
        for attempt in range(attempts):
            last = await _once(client, method)
            if last.status_code != 429:
                return last
            wait = 65 if attempt == 0 else 70
            logger.warning(
                "Ukraine Alarm %s webhook 429 — wait %ss (attempt %s)",
                method,
                wait,
                attempt + 1,
            )
            await asyncio.sleep(wait)
        assert last is not None
        return last

    async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
        # 1) PATCH першим — оновлює URL уже існуючої підписки (типовий prod-кейс).
        patch = await _with_429_retries(client, "PATCH")
        if patch.status_code in (200, 201, 204):
            logger.info("Ukraine Alarm webhook updated (PATCH): %s", target)
            _set_register_info(ok=True, method="PATCH", status=patch.status_code, url=target)
            return True

        patch_body = (patch.text or "")[:240]
        # Немає підписки / некоректний стан → створюємо POST.
        if patch.status_code in (400, 404, 409, 422):
            logger.info(
                "Ukraine Alarm PATCH %s — creating via POST. body=%s",
                patch.status_code,
                patch_body,
            )
        elif patch.status_code == 429:
            logger.error("Ukraine Alarm PATCH still 429 after retries")
            _set_register_info(
                ok=False,
                method="PATCH",
                status=429,
                url=target,
                error=patch_body or "429",
            )
            return False
        else:
            logger.warning(
                "Ukraine Alarm PATCH webhook %s: %s — trying POST",
                patch.status_code,
                patch_body,
            )

        # Пауза: той самий ключ ділить ліміт із GET /alerts.
        await asyncio.sleep(2)
        post = await _with_429_retries(client, "POST")
        if post.status_code in (200, 201, 204):
            logger.info("Ukraine Alarm webhook registered (POST): %s", target)
            _set_register_info(ok=True, method="POST", status=post.status_code, url=target)
            return True

        # POST «вже існує» → ще раз PATCH після паузи на ліміт.
        if post.status_code in (400, 409, 422):
            logger.info(
                "Ukraine Alarm POST %s (already subscribed?) — retry PATCH. body=%s",
                post.status_code,
                (post.text or "")[:240],
            )
            await asyncio.sleep(65)
            patch2 = await _with_429_retries(client, "PATCH")
            if patch2.status_code in (200, 201, 204):
                logger.info("Ukraine Alarm webhook updated (PATCH retry): %s", target)
                _set_register_info(
                    ok=True, method="PATCH", status=patch2.status_code, url=target
                )
                return True
            _set_register_info(
                ok=False,
                method="PATCH",
                status=patch2.status_code,
                url=target,
                error=(patch2.text or "")[:240],
            )
            logger.error(
                "Ukraine Alarm webhook register failed after POST+PATCH: %s %s",
                patch2.status_code,
                (patch2.text or "")[:240],
            )
            return False

        _set_register_info(
            ok=False,
            method="POST",
            status=post.status_code,
            url=target,
            error=(post.text or "")[:240],
        )
        logger.error(
            "Ukraine Alarm POST webhook failed %s: %s",
            post.status_code,
            (post.text or "")[:300],
        )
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


def _is_meaningful_webhook_payload(payload: Any) -> bool:
    """True якщо є regionId (старт або відбій). Ping / сміття — False."""
    if isinstance(payload, list):
        return any(
            isinstance(item, dict)
            and (item.get("regionId") is not None or item.get("region_id") is not None)
            for item in payload
        )
    if isinstance(payload, dict):
        return payload.get("regionId") is not None or payload.get("region_id") is not None
    return False


def _wake() -> asyncio.Event:
    global _wake_event
    if _wake_event is None:
        _wake_event = asyncio.Event()
    return _wake_event


async def _webhook_worker_loop() -> None:
    """
    Черга без cancel: burst зливається паузою ~1.2s, payload ніколи не губиться.
    На відміну від старого debounce.cancel() — не зриває apply посеред пакету.
    """
    from utils.alerts_service import apply_webhook_regions, process_alert_changes

    ev = _wake()
    while True:
        await ev.wait()
        ev.clear()
        # Coalesce burst
        await asyncio.sleep(1.2)
        while ev.is_set():
            ev.clear()
            await asyncio.sleep(0.35)

        async with _process_lock:
            payloads = list(_pending_webhook_payloads)
            _pending_webhook_payloads.clear()
            meaningful = [p for p in payloads if _is_meaningful_webhook_payload(p)]
            skipped = len(payloads) - len(meaningful)
            if skipped:
                logger.info(
                    "ukraine-alarm webhook: ignored %s ping/empty payload(s)", skipped
                )
            if not meaningful:
                # НЕ робимо GET /alerts — це масово генерувало хибні «Відбій»
                continue

            applied = 0
            for payload in meaningful:
                try:
                    events = apply_webhook_regions(payload)
                    applied += len(events)
                except Exception:
                    logger.exception("apply_webhook_regions failed")
            if applied:
                logger.info(
                    "ukraine-alarm webhook applied %s region event(s) from cache",
                    applied,
                )
                try:
                    await process_alert_changes(use_network=False)
                except Exception:
                    logger.exception("process_alert_changes after webhook failed")
            else:
                logger.warning(
                    "ukraine-alarm webhook: %s payload(s) had regionId but normalize yielded 0",
                    len(meaningful),
                )


def _ensure_webhook_worker() -> None:
    global _worker_task
    if _worker_task is not None and not _worker_task.done():
        return
    _worker_task = asyncio.create_task(
        _webhook_worker_loop(), name="ukraine-alarm-webhook-worker"
    )


def _schedule_process(payload: Any = None) -> None:
    """Додає payload у чергу й будить воркер (без cancel попередньої обробки)."""
    if payload is not None and _is_meaningful_webhook_payload(payload):
        _pending_webhook_payloads.append(payload)
    elif payload is not None:
        logger.debug("ukraine-alarm webhook: skip non-region payload")
        return
    _ensure_webhook_worker()
    _wake().set()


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
        logger.info("ukraine-alarm webhook: ping/empty (ignored for sync)")

    _schedule_process(payload)
    return web.json_response({"ok": True})


async def handle_health(request: web.Request) -> web.Response:
    share_url = None
    try:
        from utils.referral_share_web import referral_share_web_url

        share_url = referral_share_web_url()
    except Exception:
        pass
    return web.json_response(
        {
            "ok": True,
            "service": "skypost-alerts",
            "webhook": alerts_webhook_url(),
            "webhook_register": last_webhook_register_info(),
            "status_page": alerts_webhook_url(),
            "referral_share": share_url,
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
        headers={"Cache-Control": "no-store"},
    )


async def handle_alerts_status_json(request: web.Request) -> web.Response:
    from utils.alerts_status_page import load_alerts_snapshot, snapshot_to_live_payload

    view = await load_alerts_snapshot()
    return web.json_response(
        snapshot_to_live_payload(view),
        headers={"Cache-Control": "no-store"},
    )


def build_alerts_app() -> web.Application:
    app = web.Application()
    path = alerts_webhook_path()
    app.router.add_post(path, handle_ukraine_alarm_webhook)
    # GET — сторінка статусу (провайдер може пінгнути; повертаємо 200 HTML)
    app.router.add_get(path, handle_alerts_status_page)
    app.router.add_get(f"{path}/json", handle_alerts_status_json)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/", handle_alerts_status_page)
    try:
        from utils.referral_share_web import register_referral_share_routes

        register_referral_share_routes(app)
    except Exception:
        logger.exception("Failed to register referral share routes")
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
    _ensure_webhook_worker()
    logger.info(
        "Alerts HTTP listening on %s:%s → public %s",
        host,
        port,
        alerts_webhook_url(),
    )


async def stop_alerts_http_server() -> None:
    global _runner, _site, _worker_task
    if _worker_task and not _worker_task.done():
        _worker_task.cancel()
        try:
            await _worker_task
        except asyncio.CancelledError:
            pass
        _worker_task = None
    if _site is not None:
        await _site.stop()
        _site = None
    if _runner is not None:
        await _runner.cleanup()
        _runner = None
