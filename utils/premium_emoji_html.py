"""Reposter зберігає преміум-емодзі як символ(id). Bot API потребує <tg-emoji>."""

from __future__ import annotations

import html
import re

_TG_EMOJI_RE = re.compile(
    r"<tg-emoji\s+emoji-id=['\"]?(\d+)['\"]?>([^<]*)</tg-emoji>",
    re.IGNORECASE,
)
_CANONICAL_RE = re.compile(r"([^\s<(]+)\((\d{10,})\)")
_BROKEN_RE = re.compile(r"(?<![(\d])(\d{10,})\)")
_DEFAULT_FALLBACK = "⭐"


def _tg_emoji(emoji_id: str, fallback: str) -> str:
    char = html.escape((fallback or "").strip() or _DEFAULT_FALLBACK, quote=False)
    return f'<tg-emoji emoji-id="{emoji_id}">{char}</tg-emoji>'


def premium_emoji_canonical_to_html(text: str) -> str:
    """Перетворює ↪️(123) і зламане 123) на <tg-emoji>. Готовий HTML не ламає."""
    if not text:
        return text or ""

    placeholders: list[str] = []

    def _hold(match: re.Match[str]) -> str:
        placeholders.append(_tg_emoji(match.group(1), match.group(2)))
        return f"\x00TGEMOJI{len(placeholders) - 1}\x00"

    held = _TG_EMOJI_RE.sub(_hold, text)
    held = _CANONICAL_RE.sub(lambda m: _tg_emoji(m.group(2), m.group(1)), held)
    held = _BROKEN_RE.sub(lambda m: _tg_emoji(m.group(1), _DEFAULT_FALLBACK), held)
    for index, tag in enumerate(placeholders):
        held = held.replace(f"\x00TGEMOJI{index}\x00", tag)
    return held
