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
from database_functions.alerts_db import get_ukraine_alarm_meta
from utils.alerts_service import (
    ALERT_TYPE_UA,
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


async def load_alerts_snapshot() -> dict[str, Any]:
    """Сторінка/карта — лише з БД (оновлюється webhook + рідкісний GET sync)."""
    data = peek_cached_ukraine_alerts() or []
    updated = get_ukraine_alarm_meta("updated_at")
    source = get_ukraine_alarm_meta("source") or "db"
    err = None
    if not data:
        err = (
            "У БД ще немає знімка тривог. Дочекайтесь webhook або першого sync API "
            "(сторінка більше не бʼє ліміт 429)."
        )
    view = _build_view(data, cached=True, error=err)
    if updated:
        view["db_updated_at"] = updated
        view["db_source"] = source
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


def render_alerts_status_html(view: dict[str, Any]) -> str:
    e = html.escape
    err_banner = ""
    if view.get("error"):
        err_banner = f'<div class="banner warn">{e(view["error"])}</div>'

    db_ts = view.get("db_updated_at") or view.get("generated_at")
    db_src = view.get("db_source") or ("db" if view.get("cached") else "live")
    cache_note = f"БД · {db_src}"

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

    map_html = _build_ukraine_map_html(view.get("oblasts_on") or [])

    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <meta http-equiv="refresh" content="90"/>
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
      --yellow: #d4a017;
      --red: #e23b2f;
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
      grid-template-columns: repeat(4, minmax(0, 1fr));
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
    .map-block {{
      border: 1px solid var(--line);
      background: var(--panel);
      padding: 14px 12px 10px;
      margin-bottom: 22px;
    }}
    .map-block h2 {{
      font-family: "Archivo Black", sans-serif;
      font-size: 1rem;
      text-transform: uppercase;
      letter-spacing: -0.02em;
      margin: 0 0 10px;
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
      background:
        radial-gradient(ellipse at 50% 40%, #152018 0%, #0c100e 70%);
      border-radius: 2px;
    }}
    .oblast {{
      stroke: #0b0d0c;
      stroke-width: 1.1;
      transition: fill 0.25s ease;
      cursor: default;
    }}
    .oblast.quiet {{ fill: #1b3d28; }}
    .oblast.alert-yellow {{
      fill: #d4a017;
      animation: yellowPulse 1.8s ease-in-out infinite;
    }}
    .oblast.alert-red {{
      fill: #e23b2f;
      animation: redPulse 1.55s ease-in-out infinite;
    }}
    .oblast:hover {{ filter: brightness(1.18); stroke: #e8efe6; stroke-width: 1.4; }}
    @keyframes redPulse {{
      0%, 100% {{ fill: #e23b2f; }}
      50% {{ fill: #ff6b5a; }}
    }}
    @keyframes yellowPulse {{
      0%, 100% {{ fill: #d4a017; }}
      50% {{ fill: #f0c84a; }}
    }}
    .map-legend {{
      display: flex;
      flex-wrap: wrap;
      gap: 10px 16px;
      margin-top: 12px;
      color: var(--muted);
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
    }}
    .map-legend i {{
      display: inline-block;
      width: 11px;
      height: 11px;
      margin-right: 6px;
      vertical-align: -1px;
      border: 1px solid var(--line);
    }}
    .map-legend .lg-quiet {{ background: #1b3d28; }}
    .map-legend .lg-yellow {{ background: #d4a017; }}
    .map-legend .lg-red {{ background: #e23b2f; }}
    .banner {{
      border: 1px solid var(--warn);
      color: #f3e2a8;
      background: #2a220c;
      padding: 10px 12px;
      margin-bottom: 16px;
    }}
    .regions-block {{
      border: 1px solid var(--line);
      background: var(--panel);
      padding: 14px;
      margin-bottom: 18px;
    }}
    .regions-block > h2 {{
      font-family: "Archivo Black", sans-serif;
      font-size: 1rem;
      text-transform: uppercase;
      margin: 0 0 14px;
      letter-spacing: -0.02em;
    }}
    .oblast-group {{ margin-bottom: 18px; }}
    .oblast-title {{
      font-family: "Archivo Black", sans-serif;
      font-size: 0.95rem;
      text-transform: uppercase;
      letter-spacing: -0.02em;
      margin: 0 0 10px;
      padding-bottom: 6px;
      border-bottom: 1px solid var(--line);
    }}
    .region-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
      gap: 10px;
    }}
    .region-card {{
      display: flex;
      gap: 10px;
      border: 1px solid var(--line);
      background: #0e1210;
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
      letter-spacing: 0.08em;
      text-transform: uppercase;
      border: 1px solid var(--line);
    }}
    .badge-red {{ border-color: var(--red); color: #ffb4ae; background: #2a1210; }}
    .badge-yellow {{ border-color: var(--yellow); color: #ffe08a; background: #2a220c; }}
    .region-body h3 {{
      margin: 0 0 4px;
      font-size: 14px;
      font-weight: 600;
      line-height: 1.25;
    }}
    .region-meta {{ color: var(--muted); font-size: 11px; margin-bottom: 6px; }}
    .region-level {{
      font-size: 12px;
      margin-bottom: 4px;
      letter-spacing: 0.02em;
    }}
    .danger-red .region-level {{ color: #ffb4ae; }}
    .danger-yellow .region-level {{ color: #ffe08a; }}
    .region-extra {{ margin: 4px 0; }}
    .region-time {{ font-size: 10px; margin-top: 6px; }}
    .tag {{
      display: inline-block;
      border: 1px solid var(--line);
      padding: 2px 7px;
      margin: 0 4px 0 0;
      font-size: 10px;
      letter-spacing: 0.06em;
      text-transform: uppercase;
    }}
    .quiet {{
      border: 1px solid var(--line);
      background: var(--panel);
      padding: 14px;
      margin-top: 18px;
    }}
    .quiet h2 {{
      font-family: "Archivo Black", sans-serif;
      font-size: 1rem;
      text-transform: uppercase;
      margin: 0 0 10px;
      letter-spacing: -0.02em;
    }}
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
      border-bottom: 1px dashed #1e2620;
      padding: 4px 0;
    }}
    .ok {{ color: var(--ok); text-transform: uppercase; font-size: 10px; letter-spacing: 0.08em; }}
    .muted {{ color: var(--muted); }}
    .tiny {{ font-size: 10px; margin-top: 2px; }}
    .mono {{ font-variant-numeric: tabular-nums; }}
    .empty {{ color: var(--muted); border: 1px dashed var(--line); padding: 18px; }}
    .n.yellow {{ color: var(--yellow); }}
    footer {{
      margin-top: 28px;
      color: var(--muted);
      font-size: 11px;
      letter-spacing: 0.04em;
    }}
    @media (max-width: 720px) {{
      .stats {{ grid-template-columns: 1fr 1fr; }}
      .region-grid {{ grid-template-columns: 1fr; }}
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <h1 class="brand">Sky<span>Post</span> · Alerts</h1>
    <div class="sub">Ukraine Alarm · знімок БД {e(str(db_ts))} · {e(cache_note)} · регіони API · auto-refresh 90s</div>
    {err_banner}
    <div class="stats">
      <div class="stat"><div class="n hot">{view.get('red_regions', 0)}</div><div class="l">Червона</div></div>
      <div class="stat"><div class="n yellow">{view.get('yellow_regions', 0)}</div><div class="l">Жовта</div></div>
      <div class="stat"><div class="n">{view.get('active_regions', 0)}</div><div class="l">Активних регіонів</div></div>
      <div class="stat"><div class="n">{view.get('quiet_oblasts', 0)}</div><div class="l">Областей без тривоги</div></div>
    </div>

    <section class="map-block">
      <h2>Карта (агрегат по області)</h2>
      {map_html}
      <div class="map-legend">
        <span><i class="lg-quiet"></i>тихо</span>
        <span><i class="lg-yellow"></i>жовта</span>
        <span><i class="lg-red"></i>червона</span>
      </div>
    </section>

    <section class="regions-block">
      <h2>Тривоги по регіонах</h2>
      {regions_table}
    </section>

    <section class="quiet">
      <h2>Області без активної тривоги</h2>
      <ul>{quiet}</ul>
    </section>

    <footer>
      Джерело: api.ukrainealarm.com · пости бота — по громадах/районах ·
      карта областей: @svg-maps/ukraine (CC BY 4.0) · не офіційний канал ДСНС
    </footer>
  </div>
</body>
</html>
"""
