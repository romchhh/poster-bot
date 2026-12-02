"""Telegram Stars (XTR) catalog for token packs and plan renewals (§10 / §13)."""

from __future__ import annotations

import os
from typing import Any

# Defaults approximate USD packs from TZ ($35 / $89 / $249) via ~$0.013–0.02/star.
# Override with STARS_TOKENS_50 / STARS_PLAN_PRO_30 etc.


def _int_env(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


TOKEN_PACK_STARS: dict[int, int] = {
    50: _int_env("STARS_TOKENS_50", 1750),
    150: _int_env("STARS_TOKENS_150", 4450),
    500: _int_env("STARS_TOKENS_500", 12450),
}

PLAN_STARS: dict[str, dict[str, Any]] = {
    "start": {
        "days": 30,
        "stars": _int_env("STARS_PLAN_START_30", 1500),
        "title": "START · 30 днів",
    },
    "pro": {
        "days": 30,
        "stars": _int_env("STARS_PLAN_PRO_30", 3500),
        "title": "PRO · 30 днів",
    },
    "ultra": {
        "days": 30,
        "stars": _int_env("STARS_PLAN_ULTRA_30", 7500),
        "title": "ULTRA · 30 днів",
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
        }
    return None


def catalog_rows() -> list[dict[str, Any]]:
    rows = []
    for tokens, stars in TOKEN_PACK_STARS.items():
        rows.append(
            {
                "kind": "tokens",
                "label": f"+{tokens} токенів · {stars}⭐",
                "payload": f"tok:{tokens}",
                "stars": stars,
                "title": f"SkyPost · {tokens} токенів",
                "description": f"Пакет на {tokens} токенів для AI / пошуку зображень.",
            }
        )
    for plan, spec in PLAN_STARS.items():
        rows.append(
            {
                "kind": "plan",
                "label": f"{spec['title']} · {spec['stars']}⭐",
                "payload": f"plan:{plan}:{spec['days']}",
                "stars": int(spec["stars"]),
                "title": f"SkyPost · {spec['title']}",
                "description": f"Підписка {plan.upper()} на {spec['days']} днів.",
            }
        )
    return rows
