"""Telegram Stars (XTR) catalog for token packs and plan renewals."""

from __future__ import annotations

import os
from typing import Any

from database_functions.billing_db import PLAN_RANK, PLANS, TOKEN_PACKS


def _int_env(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


# Defaults ≈ TZ USD packs; override via env.
_DEFAULT_TOKEN_STARS = {50: 1750, 150: 4450, 500: 12450}

TOKEN_PACK_STARS: dict[int, int] = {
    int(n): _int_env(f"STARS_TOKENS_{n}", _DEFAULT_TOKEN_STARS.get(int(n), 1750))
    for n in TOKEN_PACKS
}

PLAN_STARS: dict[str, dict[str, Any]] = {
    "start": {
        "days": 30,
        "stars": _int_env("STARS_PLAN_START_30", 1500),
        "title": "START · 30 днів",
        "blurb": "Публікація без ліміту каналів · 1 premium-емодзі",
    },
    "pro": {
        "days": 30,
        "stars": _int_env("STARS_PLAN_PRO_30", 3500),
        "title": "PRO · 30 днів",
        "blurb": "AI + 150 токенів · 3 premium-емодзі",
    },
    "ultra": {
        "days": 30,
        "stars": _int_env("STARS_PLAN_ULTRA_30", 7500),
        "title": "ULTRA · 30 днів",
        "blurb": "AI + редактори + 500 токенів · 10 premium-емодзі",
    },
}


def parse_payload(payload: str) -> dict[str, Any] | None:
    """payload formats: tok:50 | plan:pro:30"""
    parts = (payload or "").split(":")
    if len(parts) == 2 and parts[0] == "tok":
        try:
            amount = int(parts[1])
        except ValueError:
            return None
        if amount not in TOKEN_PACK_STARS:
            return None
        return {"kind": "tokens", "tokens": amount, "stars": TOKEN_PACK_STARS[amount]}
    if len(parts) == 3 and parts[0] == "plan":
        plan, days_s = parts[1], parts[2]
        if plan not in PLAN_STARS:
            return None
        try:
            days = int(days_s)
        except ValueError:
            return None
        spec = PLAN_STARS[plan]
        if days != int(spec["days"]):
            return None
        return {
            "kind": "plan",
            "plan": plan,
            "days": days,
            "stars": int(spec["stars"]),
            "title": spec["title"],
            "blurb": spec.get("blurb") or "",
        }
    return None


def token_catalog_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for tokens in TOKEN_PACKS:
        stars = TOKEN_PACK_STARS[int(tokens)]
        rows.append(
            {
                "kind": "tokens",
                "label": f"+{tokens} токенів · {stars}⭐",
                "payload": f"tok:{tokens}",
                "stars": stars,
                "title": f"SkyPost · {tokens} токенів",
                "description": (
                    f"Пакет +{tokens} токенів для AI-текстів, зображень і пошуку. "
                    f"Оплата Telegram Stars."
                ),
            }
        )
    return rows


def plan_catalog_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for plan, spec in PLAN_STARS.items():
        blurb = spec.get("blurb") or ""
        rows.append(
            {
                "kind": "plan",
                "plan": plan,
                "label": f"{spec['title']} · {spec['stars']}⭐",
                "payload": f"plan:{plan}:{spec['days']}",
                "stars": int(spec["stars"]),
                "title": f"SkyPost · {spec['title']}",
                "description": f"{blurb}. Підписка на {spec['days']} днів через Stars.",
                "blurb": blurb,
            }
        )
    return rows


def catalog_rows() -> list[dict[str, Any]]:
    return token_catalog_rows() + plan_catalog_rows()


def find_catalog_item(payload: str) -> dict[str, Any] | None:
    return next((c for c in catalog_rows() if c["payload"] == payload), None)


def plan_purchase_effect(current_plan: str, *, active: bool, buy_plan: str) -> str:
    """same | upgrade | renew_keep — що станеться після оплати."""
    if not active or current_plan in (None, "none"):
        return "activate"
    if buy_plan == current_plan:
        return "renew"
    if PLAN_RANK.get(buy_plan, 0) > PLAN_RANK.get(current_plan, 0):
        return "upgrade"
    if PLAN_RANK.get(buy_plan, 0) < PLAN_RANK.get(current_plan, 0):
        return "extend_keep"
    return "renew"


def plan_features_html() -> str:
    lines = []
    for key in ("start", "pro", "ultra"):
        spec = PLAN_STARS[key]
        meta = PLANS[key]
        ai = "AI ✓" if meta["ai"] else "без AI"
        editors = "редактори ✓" if meta["editors"] else "без редакторів"
        lines.append(
            f"• <b>{meta['title']}</b> — {spec['blurb']} ({ai}, {editors})"
        )
    return "\n".join(lines)
