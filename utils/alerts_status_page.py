"""Публічна HTML-сторінка статусу тривог (GET на webhook URL)."""

from __future__ import annotations

import html
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from content.alert_regions import (
    OBLAST_ID_TO_KEY,
    REGION_ID_TO_OBLAST,
    region_names,
)
from utils.alerts_service import aggregate_alerts_by_oblast, get_ukraine_alerts

ALERT_TYPE_UA: dict[str, str] = {
    "AIR": "Повітряна",
    "ARTILLERY": "Артилерія",
    "URBAN_FIGHTS": "Вуличні бої",
    "CHEMICAL": "Хімічна",
    "NUCLEAR": "Ядерна",
    "INFO": "Інфо",
    "UNKNOWN": "Невідомо",
}

_CACHE_TTL_SEC = 45.0
_cache_payload: list | None = None
_cache_at: float = 0.0
_cache_error: str | None = None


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


async def load_alerts_snapshot() -> dict[str, Any]:
    """Повертає знімок для сторінки з коротким кешем (анти-429)."""
    global _cache_payload, _cache_at, _cache_error

    now = time.monotonic()
    stale_ok = _cache_payload is not None and (now - _cache_at) < _CACHE_TTL_SEC
    if stale_ok:
        return _build_view(_cache_payload, cached=True, error=_cache_error)

    data = await get_ukraine_alerts()
    if data is not None:
        _cache_payload = data
        _cache_at = now
        _cache_error = None
        return _build_view(data, cached=False, error=None)

    if _cache_payload is not None:
        _cache_error = "API тимчасово недоступне (ліміт/мережа) — показано останній знімок"
        return _build_view(_cache_payload, cached=True, error=_cache_error)

    return _build_view([], cached=False, error="Не вдалося отримати дані Ukraine Alarm API")


def _build_view(
    alerts: list,
    *,
    cached: bool,
    error: str | None,
) -> dict[str, Any]:
    agg = aggregate_alerts_by_oblast(alerts, REGION_ID_TO_OBLAST)

    # Також показуємо «сирі» регіони API, що не звелися до області
    known_ids = set()
    for status in agg.values():
        for sub in status.get("active_regions") or []:
            known_ids.add(str(sub.get("id")))

    orphan_active: list[dict] = []
    for region in alerts or []:
        rid = str(region.get("regionId", ""))
        active = region.get("activeAlerts") or []
        if not active:
            continue
        oblast = REGION_ID_TO_OBLAST.get(rid) or OBLAST_ID_TO_KEY.get(rid)
        if oblast:
            continue
        if rid in known_ids:
            continue
        orphan_active.append(
            {
                "id": rid,
                "name": region.get("regionName") or rid,
                "types": sorted({a.get("type") or "UNKNOWN" for a in active}),
                "last_update": region.get("lastUpdate"),
                "alerts": active,
            }
        )

    oblasts_on: list[dict] = []
    oblasts_off: list[dict] = []
    for key, status in agg.items():
        title = region_names.get(key, key)
        types = sorted(status.get("types") or [])
        subs = status.get("active_regions") or []
        # збагачуємо last_update з сирих записів
        for sub in subs:
            # already has id/name/types
            pass
        row = {
            "key": key,
            "title": title,
            "types": types,
            "subs": sorted(subs, key=lambda s: s.get("name") or ""),
            "sub_count": len(subs),
        }
        if status.get("has_alert"):
            oblasts_on.append(row)
        else:
            oblasts_off.append(row)

    oblasts_on.sort(key=lambda r: r["title"])
    oblasts_off.sort(key=lambda r: r["title"])

    # Деталі по кожному activeAlerts з сирого payload (час старту тощо)
    detail_by_region: dict[str, list[dict]] = {}
    for region in alerts or []:
        rid = str(region.get("regionId", ""))
        active = region.get("activeAlerts") or []
        if not active:
            continue
        detail_by_region[rid] = [
            {
                "type": a.get("type") or "UNKNOWN",
                "last_update": a.get("lastUpdate") or region.get("lastUpdate"),
                "region_type": a.get("regionType") or region.get("regionType"),
            }
            for a in active
        ]

    return {
        "generated_at": _kyiv_now().strftime("%d.%m.%Y %H:%M:%S"),
        "cached": cached,
        "error": error,
        "total_api_regions": len(alerts or []),
        "active_oblasts": len(oblasts_on),
        "quiet_oblasts": len(oblasts_off),
        "oblasts_on": oblasts_on,
        "oblasts_off": oblasts_off,
        "orphans": orphan_active,
        "detail_by_region": detail_by_region,
    }


def render_alerts_status_html(view: dict[str, Any]) -> str:
    e = html.escape
    err_banner = ""
    if view.get("error"):
        err_banner = f'<div class="banner warn">{e(view["error"])}</div>'

    cache_note = "кеш" if view.get("cached") else "live"
    cards_on = []
    for row in view["oblasts_on"]:
        types_html = "".join(
            f'<span class="tag tag-{e(t.lower())}">{e(_type_label(t))}</span>'
            for t in row["types"]
        ) or '<span class="tag">—</span>'
        subs_rows = []
        for sub in row["subs"]:
            rid = str(sub.get("id") or "")
            details = view["detail_by_region"].get(rid) or []
            detail_bits = []
            for d in details:
                detail_bits.append(
                    f'{e(_type_label(d["type"]))} · {_fmt_iso(d.get("last_update"))}'
                )
            detail_line = "; ".join(detail_bits) if detail_bits else "—"
            sub_types = ", ".join(_type_label(t) for t in (sub.get("types") or []))
            subs_rows.append(
                "<tr>"
                f"<td>{e(sub.get('name') or rid)}</td>"
                f"<td class='mono'>{e(rid)}</td>"
                f"<td>{e(sub_types)}</td>"
                f"<td class='mono muted'>{detail_line}</td>"
                "</tr>"
            )
        subs_table = (
            "<table class='subs'><thead><tr>"
            "<th>Громада / район</th><th>ID</th><th>Типи</th><th>Оновлення</th>"
            "</tr></thead><tbody>"
            + "".join(subs_rows)
            + "</tbody></table>"
            if subs_rows
            else "<p class='muted'>Немає деталізації громад</p>"
        )
        cards_on.append(
            f"""
            <article class="card danger">
              <header>
                <h2>{e(row['title'])}</h2>
                <div class="meta">{row['sub_count']} зон · {types_html}</div>
              </header>
              {subs_table}
            </article>
            """
        )

    quiet = "".join(
        f"<li><span>{e(r['title'])}</span><span class='ok'>тихо</span></li>"
        for r in view["oblasts_off"]
    )

    orphans = ""
    if view["orphans"]:
        items = []
        for o in view["orphans"]:
            types = ", ".join(_type_label(t) for t in o["types"])
            items.append(
                f"<li><b>{e(o['name'])}</b> <span class='mono muted'>{e(o['id'])}</span>"
                f" — {e(types)} · {_fmt_iso(o.get('last_update'))}</li>"
            )
        orphans = (
            "<section class='block'><h2>Інші активні зони</h2>"
            f"<ul class='orphan'>{''.join(items)}</ul></section>"
        )

    active_block = (
        "".join(cards_on)
        if cards_on
        else "<p class='empty'>Зараз активних тривог по областях немає.</p>"
    )

    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <meta http-equiv="refresh" content="60"/>
  <title>SkyPost · Тривоги</title>
  <link rel="preconnect" href="https://fonts.googleapis.com"/>
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin/>
  <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=Archivo+Black&display=swap" rel="stylesheet"/>
  <style>
    :root {{
      --bg: #0b0d0c;
      --panel: #121614;
      --line: #2a332c;
      --text: #e8efe6;
      --muted: #8a9688;
      --accent: #e23b2f;
      --ok: #3dba6e;
      --warn: #d4a017;
      --air: #e23b2f;
      --artillery: #d47a17;
      --urban_fights: #c44ad6;
      --chemical: #17a0d4;
      --nuclear: #f0e14a;
      --info: #6b7c6e;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      min-height: 100vh;
      background:
        radial-gradient(1200px 600px at 10% -10%, #1a221c 0%, transparent 55%),
        linear-gradient(180deg, #0e1210 0%, var(--bg) 40%);
      color: var(--text);
      font-family: "IBM Plex Mono", ui-monospace, monospace;
      font-size: 13px;
      line-height: 1.45;
    }}
    .wrap {{ max-width: 1100px; margin: 0 auto; padding: 28px 18px 64px; }}
    .brand {{
      font-family: "Archivo Black", sans-serif;
      font-size: clamp(2rem, 6vw, 3.4rem);
      letter-spacing: -0.04em;
      line-height: 0.92;
      text-transform: uppercase;
      margin: 0 0 8px;
    }}
    .brand span {{ color: var(--accent); }}
    .sub {{
      color: var(--muted);
      text-transform: uppercase;
      letter-spacing: 0.12em;
      font-size: 11px;
      margin-bottom: 22px;
    }}
    .stats {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 10px;
      margin-bottom: 22px;
    }}
    .stat {{
      border: 1px solid var(--line);
      background: var(--panel);
      padding: 14px 12px;
    }}
    .stat .n {{
      font-family: "Archivo Black", sans-serif;
      font-size: 2rem;
      line-height: 1;
      letter-spacing: -0.03em;
    }}
    .stat .n.hot {{ color: var(--accent); }}
    .stat .l {{ color: var(--muted); margin-top: 6px; text-transform: uppercase; letter-spacing: 0.08em; font-size: 10px; }}
    .banner {{
      border: 1px solid var(--warn);
      color: #f3e2a8;
      background: #2a220c;
      padding: 10px 12px;
      margin-bottom: 16px;
    }}
    .card {{
      border: 1px solid var(--line);
      background: var(--panel);
      margin-bottom: 12px;
      padding: 14px;
    }}
    .card.danger {{ border-left: 3px solid var(--accent); }}
    .card header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 8px 16px;
      margin-bottom: 10px;
      align-items: baseline;
    }}
    .card h2 {{
      font-family: "Archivo Black", sans-serif;
      font-size: 1.15rem;
      letter-spacing: -0.02em;
      text-transform: uppercase;
      margin: 0;
    }}
    .meta {{ color: var(--muted); }}
    .tag {{
      display: inline-block;
      border: 1px solid var(--line);
      padding: 2px 7px;
      margin: 0 4px 0 0;
      font-size: 10px;
      letter-spacing: 0.06em;
      text-transform: uppercase;
    }}
    .tag-air {{ border-color: var(--air); color: #ffb4ae; }}
    .tag-artillery {{ border-color: var(--artillery); color: #ffd0a0; }}
    .tag-urban_fights {{ border-color: var(--urban_fights); color: #efc0f7; }}
    .tag-chemical {{ border-color: var(--chemical); color: #aee7ff; }}
    .tag-nuclear {{ border-color: var(--nuclear); color: #fff3a3; }}
    table.subs {{
      width: 100%;
      border-collapse: collapse;
      font-size: 12px;
    }}
    table.subs th, table.subs td {{
      border-top: 1px solid var(--line);
      padding: 7px 6px;
      text-align: left;
      vertical-align: top;
    }}
    table.subs th {{
      color: var(--muted);
      font-weight: 500;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      font-size: 10px;
    }}
    .quiet {{
      border: 1px solid var(--line);
      background: var(--panel);
      padding: 14px;
      margin-top: 18px;
    }}
    .quiet h2, .block h2 {{
      font-family: "Archivo Black", sans-serif;
      font-size: 1rem;
      text-transform: uppercase;
      margin: 0 0 10px;
      letter-spacing: -0.02em;
    }}
    .quiet ul, .orphan {{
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
      border-bottom: 1px dashed #1e2620;
      padding: 4px 0;
    }}
    .ok {{ color: var(--ok); text-transform: uppercase; font-size: 10px; letter-spacing: 0.08em; }}
    .muted {{ color: var(--muted); }}
    .mono {{ font-variant-numeric: tabular-nums; }}
    .empty {{ color: var(--muted); border: 1px dashed var(--line); padding: 18px; }}
    footer {{
      margin-top: 28px;
      color: var(--muted);
      font-size: 11px;
      letter-spacing: 0.04em;
    }}
    @media (max-width: 720px) {{
      .stats {{ grid-template-columns: 1fr; }}
      table.subs th:nth-child(2), table.subs td:nth-child(2) {{ display: none; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1 class="brand">Sky<span>Post</span> · Alerts</h1>
    <div class="sub">Ukraine Alarm · оновлено {e(view['generated_at'])} (Київ) · {e(cache_note)} · auto-refresh 60s</div>
    {err_banner}
    <div class="stats">
      <div class="stat"><div class="n hot">{view['active_oblasts']}</div><div class="l">Областей з тривогою</div></div>
      <div class="stat"><div class="n">{view['quiet_oblasts']}</div><div class="l">Без тривоги</div></div>
      <div class="stat"><div class="n">{view['total_api_regions']}</div><div class="l">Активних зон в API</div></div>
    </div>

    <section>
      {active_block}
    </section>

    {orphans}

    <section class="quiet">
      <h2>Регіони без активної тривоги</h2>
      <ul>{quiet}</ul>
    </section>

    <footer>
      Джерело: api.ukrainealarm.com · SkyPost webhook status page · не є офіційним каналом ДСНС
    </footer>
  </div>
</body>
</html>
"""
