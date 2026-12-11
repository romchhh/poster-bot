"""Публічна HTML-сторінка статусу тривог (GET на webhook URL)."""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from content.alert_regions import REGION_ID_TO_OBLAST, region_names
from database_functions.alerts_db import get_ukraine_alarm_meta, list_ukraine_alarm_events
from utils.alerts_service import (
    ALERT_TYPE_UA,
    DANGER_LEVEL_UA,
    REGION_TYPE_UA,
    aggregate_alerts_by_oblast,
    list_active_regions,
    peek_cached_ukraine_alerts,
)

# id у static/ukraine_oblasts.svg (@svg-maps/ukraine) → наші ключі
_SVG_ID_TO_KEY: dict[str, str] = {
    "cherkasy": "cherkasy",
    "chernihiv": "chernihiv",
    "chernivtsi": "chernivtsi",
    "crimea": "crimea",
    "dnipropetrovsk": "dnipropetrovsk",
    "donetsk": "donetsk",
    "ivano-frankivsk": "ivano-frankivsk",
    "kharkiv": "kharkiv",
    "kherson": "kherson",
    "khmelnytskyi": "khmelnytskyi",
    "kirovohrad": "kirovohrad",
    "kyiv": "kyiv_oblast",
    "kyiv-city": "kyiv_city",
    "luhansk": "luhansk",
    "lviv": "lviv",
    "mykolaiv": "mykolaiv",
    "odessa": "odesa",
    "poltava": "poltava",
    "rivne": "rivne",
    "sumy": "sumy",
    "ternopil": "ternopil",
    "vinnytsia": "vinnytsia",
    "volyn": "volyn",
    "zakarpattia": "zakarpattia",
    "zaporizhia": "zaporizhzhia",
    "zhytomyr": "zhytomyr",
}


@lru_cache(maxsize=1)
def _load_ukraine_svg() -> str:
    path = Path(__file__).resolve().parent.parent / "static" / "ukraine_oblasts.svg"
    return path.read_text(encoding="utf-8")


def _danger_css_class(danger: str | None) -> str:
    d = (danger or "").lower()
    if d == "red":
        return "alert-red"
    if d == "yellow":
        return "alert-yellow"
    return "quiet"


def _danger_label(danger: str | None) -> str:
    d = (danger or "").lower()
    if d == "red":
        return "червона"
    if d == "yellow":
        return "жовта"
    return "тихо"


def _build_ukraine_map_html(oblasts_on: list[dict[str, Any]]) -> str:
    """Міні-карта областей: колір = max(жовта/червона) по громадах області."""
    try:
        svg = _load_ukraine_svg()
    except Exception:
        return '<p class="muted">Карта недоступна</p>'

    on_by_key = {r["key"]: r for r in oblasts_on}

    def _patch(match: re.Match[str]) -> str:
        body = match.group(1)
        svg_id = match.group(2)
        key = _SVG_ID_TO_KEY.get(svg_id)
        row = on_by_key.get(key) if key else None
        danger = row.get("danger") if row else None
        css = _danger_css_class(danger)
        title = region_names.get(key or "", svg_id)
        if row:
            n = row.get("sub_count") or len(row.get("subs") or [])
            title = f"{title} — {_danger_label(danger)} ({n} зон)"
        else:
            title = f"{title} — тихо"
        body = re.sub(
            r'aria-label="[^"]*"',
            f'aria-label="{html.escape(title, quote=True)}"',
            body,
        )
        return (
            f'<path class="oblast {css}"{body}id="{svg_id}">'
            f"<title>{html.escape(title)}</title></path>"
        )

    colored = re.sub(
        r'<path class="oblast"([\s\S]*?)id="([^"]+)"\s*/>',
        _patch,
        svg,
    )
    return f'<div class="map-frame" role="img" aria-label="Карта тривог України">{colored}</div>'


def _kyiv_now() -> datetime:
    try:
        return datetime.now(ZoneInfo("Europe/Kyiv"))
    except Exception:
        return datetime.now(timezone.utc)


def _fmt_iso(raw: str | None) -> str:
    if not raw:
        return "—"
    try:
        s = str(raw).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y %H:%M:%S")
    except Exception:
        return html.escape(str(raw)[:32])


def _type_label(code: str) -> str:
    return ALERT_TYPE_UA.get(code, code)


def _snapshot_age_seconds(updated_at: str | None) -> float | None:
    """Вік updated_at (формат dd.mm.YYYY HH:MM:SS, Київ) у секундах."""
    if not updated_at:
        return None
    try:
        dt = datetime.strptime(updated_at.strip(), "%d.%m.%Y %H:%M:%S")
        dt = dt.replace(tzinfo=ZoneInfo("Europe/Kyiv"))
        return max(0.0, (_kyiv_now() - dt).total_seconds())
    except Exception:
        return None


async def load_alerts_snapshot() -> dict[str, Any]:
    """Сторінка/карта — з локального знімка (webhook + periodic GET /alerts)."""
    data = peek_cached_ukraine_alerts() or []
    updated = get_ukraine_alarm_meta("updated_at")
    source = get_ukraine_alarm_meta("source") or "db"
    err = None
    if not data:
        err = (
            "У БД ще немає знімка тривог. Дочекайтесь webhook або першого sync API "
            "(сторінка більше не бʼє ліміт 429)."
        )
    else:
        age = _snapshot_age_seconds(updated)
        # Якщо знімок старший за ~15 хв — дані підозріло застарілі (нема sync/webhook).
        if age is not None and age > 15 * 60:
            mins = int(age // 60)
            err = (
                f"Знімок застарілий (~{mins} хв). Перевірте webhook і periodic GET /alerts."
            )
    view = _build_view(data, cached=True, error=err)
    if updated:
        view["db_updated_at"] = updated
        view["db_source"] = source
    try:
        view["events"] = list_ukraine_alarm_events(60)
    except Exception:
        view["events"] = []
    return view


def _build_view(
    alerts: list,
    *,
    cached: bool,
    error: str | None,
) -> dict[str, Any]:
    regions_on = list_active_regions(alerts)
    agg = aggregate_alerts_by_oblast(alerts, REGION_ID_TO_OBLAST)

    oblasts_on: list[dict] = []
    oblasts_off: list[dict] = []
    for key, status in agg.items():
        title = region_names.get(key, key)
        types = sorted(status.get("types") or [])
        subs = status.get("active_regions") or []
        row = {
            "key": key,
            "title": title,
            "types": types,
            "danger": status.get("danger"),
            "subs": sorted(subs, key=lambda s: s.get("name") or ""),
            "sub_count": len(subs),
        }
        if status.get("has_alert"):
            oblasts_on.append(row)
        else:
            oblasts_off.append(row)

    oblasts_on.sort(
        key=lambda r: (0 if r.get("danger") == "red" else 1, r["title"])
    )
    oblasts_off.sort(key=lambda r: r["title"])

    yellow_n = sum(1 for r in regions_on if r.get("danger") == "yellow")
    red_n = sum(1 for r in regions_on if r.get("danger") == "red")

    return {
        "generated_at": _kyiv_now().strftime("%d.%m.%Y %H:%M:%S"),
        "cached": cached,
        "error": error,
        "total_api_regions": len(alerts or []),
        "active_regions": len(regions_on),
        "yellow_regions": yellow_n,
        "red_regions": red_n,
        "active_oblasts": len(oblasts_on),
        "quiet_oblasts": len(oblasts_off),
        "regions_on": regions_on,
        "oblasts_on": oblasts_on,
        "oblasts_off": oblasts_off,
    }


def snapshot_to_live_payload(view: dict[str, Any]) -> dict[str, Any]:
    """JSON для live-оновлення карти/карток без reload."""
    regions = []
    for row in view.get("regions_on") or []:
        regions.append(
            {
                "id": row.get("id"),
                "name": row.get("name"),
                "region_type": row.get("region_type"),
                "types": list(row.get("types") or []),
                "danger": row.get("danger"),
                "levels": list(row.get("levels") or []),
                "oblast_key": row.get("oblast_key"),
                "oblast_name": row.get("oblast_name"),
                "last_update": row.get("last_update"),
            }
        )
    oblasts_on = []
    for row in view.get("oblasts_on") or []:
        oblasts_on.append(
            {
                "key": row.get("key"),
                "title": row.get("title"),
                "danger": row.get("danger"),
                "sub_count": row.get("sub_count") or len(row.get("subs") or []),
                "types": list(row.get("types") or []),
            }
        )
    return {
        "ok": not bool(view.get("error")),
        "generated_at": view.get("generated_at"),
        "db_updated_at": view.get("db_updated_at"),
        "db_source": view.get("db_source"),
        "cached": view.get("cached"),
        "error": view.get("error"),
        "yellow_regions": view.get("yellow_regions", 0),
        "red_regions": view.get("red_regions", 0),
        "active_regions": view.get("active_regions", 0),
        "active_oblasts": view.get("active_oblasts", 0),
        "quiet_oblasts": view.get("quiet_oblasts", 0),
        "total_api_regions": view.get("total_api_regions", 0),
        "oblasts_on": oblasts_on,
        "oblasts_off": [
            {"key": r["key"], "title": r["title"]} for r in (view.get("oblasts_off") or [])
        ],
        "regions_on": regions,
        "events": view.get("events") or [],
    }


def render_alerts_status_html(view: dict[str, Any]) -> str:
    e = html.escape
    err_banner = ""
    if view.get("error"):
        err_banner = (
            f'<div id="err-banner" class="banner warn">{e(view["error"])}</div>'
        )
    else:
        err_banner = '<div id="err-banner" class="banner warn" hidden></div>'

    db_ts = view.get("db_updated_at") or view.get("generated_at")
    db_src = view.get("db_source") or ("db" if view.get("cached") else "live")
    cache_note = f"БД · {db_src}"

    try:
        from utils.alerts_webhook import alerts_webhook_path

        json_path = alerts_webhook_path().rstrip("/") + "/json"
    except Exception:
        json_path = "/webhooks/ukraine-alarm/json"

    import json as _json

    svg_map_json = _json.dumps(_SVG_ID_TO_KEY, ensure_ascii=False)
    names_json = _json.dumps(region_names, ensure_ascii=False)
    type_ua_json = _json.dumps(ALERT_TYPE_UA, ensure_ascii=False)
    region_type_ua_json = _json.dumps(REGION_TYPE_UA, ensure_ascii=False)
    json_path_json = _json.dumps(json_path, ensure_ascii=False)

    # Картки регіонів як на map.ukrainealarm.com: громада/район + рівень AIR
    by_oblast: dict[str, list[dict]] = {}
    for row in view.get("regions_on") or []:
        key = row.get("oblast_name") or "Інше"
        by_oblast.setdefault(key, []).append(row)

    region_sections: list[str] = []
    for oblast_title in sorted(by_oblast.keys()):
        cards = []
        for row in by_oblast[oblast_title]:
            danger = row.get("danger") or "red"
            rtype = REGION_TYPE_UA.get(
                str(row.get("region_type") or ""), row.get("region_type") or ""
            )
            air_label = (
                "Повітряна тривога (червоний рівень)"
                if danger == "red" and "AIR" in (row.get("types") or [])
                else (
                    "Повітряна тривога (жовтий рівень)"
                    if danger == "yellow"
                    else "Повітряна тривога"
                    if "AIR" in (row.get("types") or [])
                    else ""
                )
            )
            other_types = [
                _type_label(t)
                for t in (row.get("types") or [])
                if str(t).upper() != "AIR"
            ]
            extras = ""
            if other_types:
                extras = (
                    "<div class='region-extra'>"
                    + "".join(f"<span class='tag'>{e(t)}</span>" for t in other_types)
                    + "</div>"
                )
            level_line = (
                f"<div class='region-level'>{e(air_label)}</div>" if air_label else ""
            )
            if not air_label and other_types:
                level_line = (
                    f"<div class='region-level'>{e(', '.join(other_types))}</div>"
                )
            cards.append(
                f"""
                <article class="region-card danger-{e(danger)}">
                  <div class="region-badge badge-{e(danger)}">{e(_danger_label(danger))}</div>
                  <div class="region-body">
                    <h3>{e(row.get('name') or row.get('id') or '')}</h3>
                    <div class="region-meta">{e(str(rtype))}
                      · {e(oblast_title)}</div>
                    {level_line}
                    {extras}
                    <div class="region-time mono muted">{_fmt_iso(row.get('last_update'))}</div>
                  </div>
                </article>
                """
            )
        region_sections.append(
            f"<div class='oblast-group'>"
            f"<h3 class='oblast-title'>{e(oblast_title)}"
            f" <span class='muted'>({len(cards)})</span></h3>"
            f"<div class='region-grid'>{''.join(cards)}</div></div>"
        )

    regions_table = (
        "".join(region_sections)
        if region_sections
        else "<p class='empty'>Зараз активних тривог по регіонах немає.</p>"
    )

    quiet = "".join(
        f"<li><span>{e(r['title'])}</span><span class='ok'>тихо</span></li>"
        for r in view.get("oblasts_off") or []
    )

    def _event_title(ev: dict) -> str:
        et = ev.get("event_type")
        danger = ev.get("danger_level") or ev.get("prev_danger")
        d_ua = DANGER_LEVEL_UA.get(str(danger or "").lower(), danger or "")
        if et == "start":
            return f"Тривога · {d_ua}".strip(" ·")
        if et == "level_change":
            prev = DANGER_LEVEL_UA.get(str(ev.get("prev_danger") or "").lower(), ev.get("prev_danger") or "")
            return f"Зміна рівня · {prev} → {d_ua}"
        if et == "end":
            return f"Відбій · була {d_ua}".strip()
        return str(et or "подія")

    event_items = []
    for ev in view.get("events") or []:
        et = ev.get("event_type") or ""
        cls = {
            "start": "ev-start",
            "level_change": "ev-level",
            "end": "ev-end",
        }.get(et, "ev-other")
        danger = ev.get("danger_level") or ev.get("prev_danger") or ""
        types = ", ".join(_type_label(t) for t in (ev.get("alert_types") or []))
        src = str(ev.get("source") or "")
        src_label = {
            "webhook": "webhook",
            "api": "api sync",
            "seed": "seed",
        }.get(src, src)
        event_items.append(
            f"<article class='event {cls}' data-id='{e(str(ev.get('id') or ''))}'>"
            f"<div class='event-when mono'>{e(str(ev.get('created_at') or '—'))}</div>"
            f"<div class='event-body'>"
            f"<div class='event-title'>{e(_event_title(ev))}</div>"
            f"<div class='event-name'>{e(ev.get('region_name') or ev.get('region_id') or '')}</div>"
            f"<div class='muted tiny'>"
            f"{e(REGION_TYPE_UA.get(str(ev.get('region_type') or ''), ev.get('region_type') or ''))}"
            f"{(' · ' + e(types)) if types else ''}"
            f"{(' · ' + e(str(danger))) if danger else ''}"
            f"{(' · ' + e(src_label)) if src_label else ''}"
            f"</div></div></article>"
        )
    events_html = (
        "".join(event_items)
        if event_items
        else "<p class='empty'>Поки немає подій у стрічці — зʼявляться після webhook/оновлення API.</p>"
    )

    map_html = _build_ukraine_map_html(view.get("oblasts_on") or [])

    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>SkyPost · Тривоги</title>
  <link rel="preconnect" href="https://fonts.googleapis.com"/>
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin/>
  <link href="https://fonts.googleapis.com/css2?family=Manrope:wght@500;600;700;800&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet"/>
  <style>
    :root {{
      --bg: #eef1f4;
      --bg-soft: #e4e9ef;
      --panel: #ffffff;
      --panel-inner: #ffffff;
      --line: #d8dee6;
      --line-soft: #e8edf3;
      --text: #1a2330;
      --muted: #6b7788;
      --accent: #e23b2f;
      --ok: #1f9d55;
      --warn: #c9920a;
      --yellow: #e6b422;
      --red: #e23b2f;
      --shadow: 0 1px 2px rgba(26, 35, 48, 0.04), 0 8px 24px rgba(26, 35, 48, 0.06);
      --radius: 14px;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      background:
        radial-gradient(900px 420px at 12% -8%, #f7fafc 0%, transparent 55%),
        radial-gradient(700px 380px at 88% 8%, #f3f6fa 0%, transparent 50%),
        linear-gradient(180deg, #f5f7fa 0%, var(--bg) 45%, var(--bg-soft) 100%);
      color: var(--text);
      font-family: Manrope, "Segoe UI", sans-serif;
      font-size: 14px;
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }}
    .wrap {{ max-width: 1100px; margin: 0 auto; padding: 32px 18px 72px; }}
    .brand {{
      font-family: Manrope, sans-serif;
      font-weight: 800;
      font-size: clamp(1.85rem, 5vw, 2.75rem);
      letter-spacing: -0.045em;
      line-height: 1.05;
      margin: 0 0 10px;
      color: var(--text);
    }}
    .brand span {{ color: var(--accent); }}
    .sub {{
      color: var(--muted);
      letter-spacing: 0.04em;
      font-size: 12px;
      font-weight: 600;
      margin-bottom: 24px;
    }}
    .stats {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 12px;
      margin-bottom: 18px;
    }}
    .stat {{
      border: 1px solid var(--line-soft);
      background: var(--panel);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
      padding: 16px 14px;
    }}
    .stat .n {{
      font-family: Manrope, sans-serif;
      font-weight: 800;
      font-size: 2rem;
      line-height: 1;
      letter-spacing: -0.04em;
    }}
    .stat .n.hot {{ color: var(--accent); }}
    .stat .l {{
      color: var(--muted);
      margin-top: 8px;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      font-size: 10px;
      font-weight: 700;
    }}
    .map-block,
    .regions-block,
    .feed-block,
    .quiet {{
      border: 1px solid var(--line-soft);
      background: var(--panel);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
      padding: 16px 16px 14px;
      margin-bottom: 16px;
    }}
    .map-block h2,
    .regions-block > h2,
    .feed-block h2,
    .quiet h2 {{
      font-family: Manrope, sans-serif;
      font-weight: 800;
      font-size: 0.95rem;
      letter-spacing: -0.02em;
      margin: 0 0 12px;
      color: var(--text);
    }}
    .map-frame {{
      width: 100%;
      max-width: 720px;
      margin: 0 auto;
    }}
    .map-frame svg {{
      width: 100%;
      height: auto;
      display: block;
      background: linear-gradient(180deg, #f8fafc 0%, #eef2f6 100%);
      border-radius: 12px;
      border: 1px solid var(--line-soft);
    }}
    .oblast {{
      stroke: #ffffff;
      stroke-width: 1.15;
      transition: fill 0.28s cubic-bezier(0.32, 0.72, 0, 1), filter 0.2s ease;
      cursor: default;
    }}
    .oblast.quiet {{ fill: #b7c8b4; }}
    .oblast.alert-yellow {{
      fill: #e6b422;
      animation: yellowPulse 1.8s ease-in-out infinite;
    }}
    .oblast.alert-red {{
      fill: #e23b2f;
      animation: redPulse 1.55s ease-in-out infinite;
    }}
    .oblast:hover {{ filter: brightness(0.94); stroke: #1a2330; stroke-width: 1.35; }}
    @keyframes redPulse {{
      0%, 100% {{ fill: #e23b2f; }}
      50% {{ fill: #ff5a4a; }}
    }}
    @keyframes yellowPulse {{
      0%, 100% {{ fill: #e6b422; }}
      50% {{ fill: #f5cc4a; }}
    }}
    .map-legend {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px 16px;
      margin-top: 12px;
      color: var(--muted);
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.06em;
    }}
    .map-legend i {{
      display: inline-block;
      width: 11px;
      height: 11px;
      margin-right: 6px;
      vertical-align: -1px;
      border-radius: 3px;
      border: 1px solid var(--line);
    }}
    .map-legend .lg-quiet {{ background: #b7c8b4; }}
    .map-legend .lg-yellow {{ background: #e6b422; }}
    .map-legend .lg-red {{ background: #e23b2f; }}
    .banner {{
      border: 1px solid #f0d48a;
      color: #7a5a08;
      background: #fff8e8;
      border-radius: 12px;
      padding: 12px 14px;
      margin-bottom: 16px;
      font-weight: 600;
    }}
    .oblast-group {{ margin-bottom: 18px; }}
    .oblast-title {{
      font-family: Manrope, sans-serif;
      font-weight: 800;
      font-size: 0.92rem;
      letter-spacing: -0.02em;
      margin: 0 0 10px;
      padding-bottom: 8px;
      border-bottom: 1px solid var(--line-soft);
    }}
    .region-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
      gap: 12px;
    }}
    .region-card {{
      display: flex;
      gap: 10px;
      border: 1px solid var(--line-soft);
      background: var(--panel-inner);
      border-radius: 12px;
      box-shadow: 0 1px 2px rgba(26, 35, 48, 0.03);
      padding: 12px;
      min-height: 96px;
    }}
    .region-card.danger-red {{ border-left: 3px solid var(--red); }}
    .region-card.danger-yellow {{ border-left: 3px solid var(--yellow); }}
    .region-badge {{
      flex: 0 0 auto;
      align-self: flex-start;
      padding: 4px 8px;
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      border-radius: 999px;
      border: 1px solid var(--line);
    }}
    .badge-red {{ border-color: #f3b4ae; color: #b42318; background: #fff1f0; }}
    .badge-yellow {{ border-color: #f0d48a; color: #8a6508; background: #fff8e8; }}
    .region-body h3 {{
      margin: 0 0 4px;
      font-size: 14px;
      font-weight: 700;
      line-height: 1.25;
    }}
    .region-meta {{ color: var(--muted); font-size: 12px; margin-bottom: 6px; }}
    .region-level {{
      font-size: 12px;
      margin-bottom: 4px;
      font-weight: 600;
    }}
    .danger-red .region-level {{ color: #b42318; }}
    .danger-yellow .region-level {{ color: #8a6508; }}
    .region-extra {{ margin: 4px 0; }}
    .region-time {{ font-size: 11px; margin-top: 6px; }}
    .tag {{
      display: inline-block;
      border: 1px solid var(--line);
      background: #f7f9fb;
      border-radius: 999px;
      padding: 2px 8px;
      margin: 0 4px 0 0;
      font-size: 10px;
      font-weight: 700;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .quiet {{ margin-top: 0; }}
    .quiet ul {{
      list-style: none;
      margin: 0;
      padding: 0;
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
      gap: 6px 14px;
    }}
    .quiet li {{
      display: flex;
      justify-content: space-between;
      gap: 10px;
      border-bottom: 1px dashed var(--line);
      padding: 6px 0;
    }}
    .ok {{ color: var(--ok); text-transform: uppercase; font-size: 10px; font-weight: 700; letter-spacing: 0.08em; }}
    .muted {{ color: var(--muted); }}
    .tiny {{ font-size: 11px; margin-top: 2px; }}
    .mono {{
      font-family: "JetBrains Mono", ui-monospace, monospace;
      font-variant-numeric: tabular-nums;
    }}
    .empty {{
      color: var(--muted);
      border: 1px dashed var(--line);
      background: #fafbfc;
      border-radius: 12px;
      padding: 18px;
    }}
    .n.yellow {{ color: #b8860b; }}
    .feed-list {{
      display: flex;
      flex-direction: column;
      gap: 8px;
      max-height: 420px;
      overflow: auto;
    }}
    .event {{
      display: grid;
      grid-template-columns: 140px 1fr;
      gap: 10px;
      border: 1px solid var(--line-soft);
      background: var(--panel-inner);
      border-radius: 12px;
      padding: 10px 12px;
      border-left: 3px solid var(--line);
    }}
    .event.ev-start {{ border-left-color: var(--red); }}
    .event.ev-level {{ border-left-color: var(--yellow); }}
    .event.ev-end {{ border-left-color: var(--ok); }}
    .event-when {{ color: var(--muted); font-size: 11px; }}
    .event-title {{ font-weight: 700; margin-bottom: 2px; }}
    .event-name {{ font-size: 13px; }}
    .live-dot {{
      display: inline-block;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--ok);
      margin-right: 6px;
      vertical-align: 1px;
      box-shadow: 0 0 0 0 rgba(31, 157, 85, 0.45);
      animation: livePulse 1.6s ease-out infinite;
    }}
    .live-dot.off {{ background: var(--warn); animation: none; }}
    @keyframes livePulse {{
      0% {{ box-shadow: 0 0 0 0 rgba(31, 157, 85, 0.45); }}
      70% {{ box-shadow: 0 0 0 8px rgba(31, 157, 85, 0); }}
      100% {{ box-shadow: 0 0 0 0 rgba(31, 157, 85, 0); }}
    }}
    footer {{
      margin-top: 28px;
      color: var(--muted);
      font-size: 12px;
      letter-spacing: 0.02em;
    }}
    @media (max-width: 720px) {{
      .stats {{ grid-template-columns: 1fr 1fr; }}
      .region-grid {{ grid-template-columns: 1fr; }}
      .event {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1 class="brand">Sky<span>Post</span> · Alerts</h1>
    <div class="sub" id="status-sub">
      <span class="live-dot" id="live-dot" title="live"></span>
      Ukraine Alarm · знімок БД <span id="db-ts">{e(str(db_ts))}</span>
      · <span id="cache-note">{e(cache_note)}</span>
      · live 5s
    </div>
    {err_banner}
    <div class="stats">
      <div class="stat"><div class="n hot" id="stat-red">{view.get('red_regions', 0)}</div><div class="l">Червона</div></div>
      <div class="stat"><div class="n yellow" id="stat-yellow">{view.get('yellow_regions', 0)}</div><div class="l">Жовта</div></div>
      <div class="stat"><div class="n" id="stat-active">{view.get('active_regions', 0)}</div><div class="l">Активних регіонів</div></div>
      <div class="stat"><div class="n" id="stat-quiet">{view.get('quiet_oblasts', 0)}</div><div class="l">Областей без тривоги</div></div>
    </div>

    <section class="map-block">
      <h2>Карта (агрегат по області)</h2>
      <div id="map-root">{map_html}</div>
      <div class="map-legend">
        <span><i class="lg-quiet"></i>тихо</span>
        <span><i class="lg-yellow"></i>жовта</span>
        <span><i class="lg-red"></i>червона</span>
      </div>
    </section>

    <section class="feed-block">
      <h2>Стрічка подій</h2>
      <div class="feed-list" id="events-root">{events_html}</div>
    </section>

    <section class="regions-block">
      <h2>Тривоги по регіонах</h2>
      <div id="regions-root">{regions_table}</div>
    </section>

    <section class="quiet">
      <h2>Області без активної тривоги</h2>
      <ul id="quiet-list">{quiet}</ul>
    </section>

    <footer>
      Джерело: api.ukrainealarm.com · пости бота — по громадах/районах ·
      карта областей: @svg-maps/ukraine (CC BY 4.0) · не офіційний канал ДСНС
    </footer>
  </div>
  <script>
  (function () {{
    const JSON_URL = {json_path_json};
    const SVG_ID_TO_KEY = {svg_map_json};
    const REGION_NAMES = {names_json};
    const TYPE_UA = {type_ua_json};
    const REGION_TYPE_UA = {region_type_ua_json};
    const POLL_MS = 5000;
    let lastSig = "";
    let failStreak = 0;

    function esc(s) {{
      return String(s == null ? "" : s)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }}
    function dangerClass(d) {{
      if (d === "red") return "alert-red";
      if (d === "yellow") return "alert-yellow";
      return "quiet";
    }}
    function dangerLabel(d) {{
      if (d === "red") return "червона";
      if (d === "yellow") return "жовта";
      return "тихо";
    }}
    function typeLabel(t) {{ return TYPE_UA[t] || t; }}
    function fmtTs(raw) {{
      if (!raw) return "—";
      try {{
        const s = String(raw).replace("Z", "+00:00");
        const dt = new Date(s);
        if (Number.isNaN(dt.getTime())) return esc(String(raw).slice(0, 32));
        return new Intl.DateTimeFormat("uk-UA", {{
          timeZone: "Europe/Kyiv",
          day: "2-digit", month: "2-digit", year: "numeric",
          hour: "2-digit", minute: "2-digit", second: "2-digit",
          hour12: false
        }}).format(dt).replace(",", "");
      }} catch (_) {{
        return esc(String(raw).slice(0, 32));
      }}
    }}

    function applyMap(oblastsOn) {{
      const byKey = Object.create(null);
      (oblastsOn || []).forEach(function (r) {{ byKey[r.key] = r; }});
      document.querySelectorAll("#map-root path.oblast").forEach(function (path) {{
        const svgId = path.id;
        const key = SVG_ID_TO_KEY[svgId];
        const row = key ? byKey[key] : null;
        const danger = row ? row.danger : null;
        path.setAttribute("class", "oblast " + dangerClass(danger));
        const name = REGION_NAMES[key] || svgId;
        let title = name + " — тихо";
        if (row) {{
          const n = row.sub_count || 0;
          title = name + " — " + dangerLabel(danger) + " (" + n + " зон)";
        }}
        path.setAttribute("aria-label", title);
        let tEl = path.querySelector("title");
        if (!tEl) {{
          tEl = document.createElementNS("http://www.w3.org/2000/svg", "title");
          path.insertBefore(tEl, path.firstChild);
        }}
        tEl.textContent = title;
      }});
    }}

    function airLabel(row) {{
      const types = row.types || [];
      const danger = row.danger || "red";
      const hasAir = types.indexOf("AIR") >= 0;
      if (danger === "yellow") return "Повітряна тривога (жовтий рівень)";
      if (hasAir && danger === "red") return "Повітряна тривога (червоний рівень)";
      if (hasAir) return "Повітряна тривога";
      return "";
    }}

    function renderRegions(regionsOn) {{
      const root = document.getElementById("regions-root");
      if (!root) return;
      const byOblast = Object.create(null);
      (regionsOn || []).forEach(function (row) {{
        const k = row.oblast_name || "Інше";
        if (!byOblast[k]) byOblast[k] = [];
        byOblast[k].push(row);
      }});
      const titles = Object.keys(byOblast).sort(function (a, b) {{
        return a.localeCompare(b, "uk");
      }});
      if (!titles.length) {{
        root.innerHTML = "<p class='empty'>Зараз активних тривог по регіонах немає.</p>";
        return;
      }}
      root.innerHTML = titles.map(function (oblastTitle) {{
        const cards = byOblast[oblastTitle].map(function (row) {{
          const danger = row.danger || "red";
          const rtype = REGION_TYPE_UA[row.region_type] || row.region_type || "";
          const air = airLabel(row);
          const other = (row.types || []).filter(function (t) {{ return t !== "AIR"; }})
            .map(typeLabel);
          let level = air ? "<div class='region-level'>" + esc(air) + "</div>" : "";
          if (!air && other.length) {{
            level = "<div class='region-level'>" + esc(other.join(", ")) + "</div>";
          }}
          const extras = other.length
            ? "<div class='region-extra'>" + other.map(function (t) {{
                return "<span class='tag'>" + esc(t) + "</span>";
              }}).join("") + "</div>"
            : "";
          return (
            "<article class='region-card danger-" + esc(danger) + "'>" +
              "<div class='region-badge badge-" + esc(danger) + "'>" + esc(dangerLabel(danger)) + "</div>" +
              "<div class='region-body'>" +
                "<h3>" + esc(row.name || row.id || "") + "</h3>" +
                "<div class='region-meta'>" + esc(rtype) + " · " + esc(oblastTitle) + "</div>" +
                level + extras +
                "<div class='region-time mono muted'>" + fmtTs(row.last_update) + "</div>" +
              "</div>" +
            "</article>"
          );
        }}).join("");
        return (
          "<div class='oblast-group'>" +
            "<h3 class='oblast-title'>" + esc(oblastTitle) +
            " <span class='muted'>(" + byOblast[oblastTitle].length + ")</span></h3>" +
            "<div class='region-grid'>" + cards + "</div>" +
          "</div>"
        );
      }}).join("");
    }}

    function renderQuiet(oblastsOff) {{
      const ul = document.getElementById("quiet-list");
      if (!ul) return;
      ul.innerHTML = (oblastsOff || []).map(function (r) {{
        return "<li><span>" + esc(r.title) + "</span><span class='ok'>тихо</span></li>";
      }}).join("");
    }}

    function eventTitle(ev) {{
      const et = ev.event_type;
      const danger = ev.danger_level || ev.prev_danger || "";
      const dUa = dangerLabel(danger);
      if (et === "start") return "Тривога · " + dUa;
      if (et === "level_change") {{
        return "Зміна рівня · " + dangerLabel(ev.prev_danger) + " → " + dUa;
      }}
      if (et === "end") return "Відбій · була " + dangerLabel(ev.prev_danger);
      return et || "подія";
    }}

    function renderEvents(events) {{
      const root = document.getElementById("events-root");
      if (!root) return;
      if (!events || !events.length) {{
        root.innerHTML = "<p class='empty'>Поки немає подій у стрічці — зʼявляться після webhook/оновлення API.</p>";
        return;
      }}
      root.innerHTML = events.map(function (ev) {{
        const et = ev.event_type || "";
        const cls = et === "start" ? "ev-start" : et === "level_change" ? "ev-level" : et === "end" ? "ev-end" : "ev-other";
        const danger = ev.danger_level || ev.prev_danger || "";
        const types = (ev.alert_types || []).map(typeLabel).join(", ");
        const rtype = REGION_TYPE_UA[ev.region_type] || ev.region_type || "";
        const srcMap = {{ webhook: "webhook", api: "api sync", seed: "seed" }};
        const src = srcMap[ev.source] || ev.source || "";
        return (
          "<article class='event " + cls + "' data-id='" + esc(ev.id) + "'>" +
            "<div class='event-when mono'>" + esc(ev.created_at || "—") + "</div>" +
            "<div class='event-body'>" +
              "<div class='event-title'>" + esc(eventTitle(ev)) + "</div>" +
              "<div class='event-name'>" + esc(ev.region_name || ev.region_id || "") + "</div>" +
              "<div class='muted tiny'>" + esc(rtype) +
                (types ? " · " + esc(types) : "") +
                (danger ? " · " + esc(danger) : "") +
                (src ? " · " + esc(src) : "") +
              "</div>" +
            "</div>" +
          "</article>"
        );
      }}).join("");
    }}

    function applyView(data) {{
      const sig = JSON.stringify({{
        y: data.yellow_regions, r: data.red_regions, a: data.active_regions,
        u: data.db_updated_at || data.generated_at,
        o: (data.oblasts_on || []).map(function (x) {{ return x.key + ":" + x.danger; }}),
        n: (data.regions_on || []).map(function (x) {{ return x.id + ":" + x.danger; }}),
        e: (data.events || []).map(function (x) {{ return x.id + ":" + x.event_type; }})
      }});
      const banner = document.getElementById("err-banner");
      if (banner) {{
        if (data.error) {{
          banner.hidden = false;
          banner.textContent = data.error;
        }} else {{
          banner.hidden = true;
          banner.textContent = "";
        }}
      }}
      const set = function (id, v) {{
        const el = document.getElementById(id);
        if (el) el.textContent = String(v == null ? 0 : v);
      }};
      set("stat-red", data.red_regions);
      set("stat-yellow", data.yellow_regions);
      set("stat-active", data.active_regions);
      set("stat-quiet", data.quiet_oblasts);
      const dbTs = document.getElementById("db-ts");
      if (dbTs) dbTs.textContent = data.db_updated_at || data.generated_at || "—";
      const note = document.getElementById("cache-note");
      if (note) note.textContent = "БД · " + (data.db_source || (data.cached ? "db" : "live"));
      if (sig === lastSig) return;
      lastSig = sig;
      applyMap(data.oblasts_on || []);
      renderEvents(data.events || []);
      renderRegions(data.regions_on || []);
      renderQuiet(data.oblasts_off || []);
    }}

    async function tick() {{
      const dot = document.getElementById("live-dot");
      try {{
        const res = await fetch(JSON_URL, {{ cache: "no-store" }});
        if (!res.ok) throw new Error("HTTP " + res.status);
        const data = await res.json();
        failStreak = 0;
        if (dot) dot.classList.remove("off");
        applyView(data);
      }} catch (err) {{
        failStreak += 1;
        if (dot && failStreak >= 2) dot.classList.add("off");
      }}
    }}

    tick();
    setInterval(tick, POLL_MS);
    document.addEventListener("visibilitychange", function () {{
      if (!document.hidden) tick();
    }});
  }})();
  </script>
</body>
</html>
"""
