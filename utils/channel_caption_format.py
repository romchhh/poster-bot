"""Підготовка HTML підпису каналу: початкові емодзі, порожні якорі, абзаци."""

from __future__ import annotations

import re
from typing import Optional

# Початок рядка: один або кілька емодзі / tg-emoji
_LEADING_EMOJI_CHARS = (
    "["
    "\U0001F600-\U0001F64F"
    "\U0001F300-\U0001F5FF"
    "\U0001F680-\U0001F6FF"
    "\U0001F1E0-\U0001F1FF"
    "\U00002500-\U00002BEF"
    "\U00002702-\U000027B0"
    "\U000024C2-\U0001F251"
    "\U0001f926-\U0001f937"
    "\U00010000-\U0010ffff"
    "\u2640-\u2642"
    "\u2600-\u2B55"
    "\u200d"
    "\u23cf"
    "\u23e9"
    "\u231a"
    "\ufe0f"
    "\u3030"
    "\u2757"
    "\u203c"
    "]+"
)
_LEADING_EMOJI_RUN = re.compile(
    rf"^[\s\u00a0]*{_LEADING_EMOJI_CHARS}+[\s\u00a0]*",
    flags=re.UNICODE,
)
_TG_EMOJI_LEADING = re.compile(
    r"^<tg-emoji[^>]*>[^<]{0,64}</tg-emoji>\s*",
    flags=re.IGNORECASE,
)
_TG_EMOJI_HTML_RE = re.compile(
    r"<tg-emoji\b[^>]*>.*?</tg-emoji>",
    flags=re.IGNORECASE | re.DOTALL,
)
_PREMIUM_EMOJI_CANONICAL_RE = re.compile(r"([^\s<(]+)\((\d{10,})\)")
_OPEN_INLINE_TAG = re.compile(
    r"^(<(b|strong|i|em|u|s|strike|code)>)",
    re.IGNORECASE,
)
_EMPTY_ANCHOR_RE = re.compile(r"<a\b[^>]*>\s*</a>", re.IGNORECASE)
_EMPTY_INLINE_RE = re.compile(
    r"<(?:b|strong|i|em|u|ins|s|strike|del|code|tg-spoiler)(?:\s[^>]*)?>\s*"
    r"</(?:b|strong|i|em|u|ins|s|strike|del|code|tg-spoiler)>",
    re.IGNORECASE,
)
_INLINE_OPEN_WS_RE = re.compile(
    r"(<(?:b|strong|i|em|u|ins|s|strike|del|code|tg-spoiler)(?:\s[^>]*)?>)[ \t]*\n+",
    re.IGNORECASE,
)
_INLINE_CLOSE_WS_RE = re.compile(
    r"\n+[ \t]*(</(?:b|strong|i|em|u|ins|s|strike|del|code|tg-spoiler)>)",
    re.IGNORECASE,
)
_TRAILING_BREAK_RE = re.compile(r"(?:<br\s*/?>\s*)+$", re.IGNORECASE)
_TRAILING_CLOSE_TAG_RE = re.compile(r"\n+(</[^>]+>)\s*$")


def _normalize_emoji_for_compare(value: str) -> str:
    return value.replace("\ufe0f", "").strip()


def _strip_literal_channel_emoji_prefix(text: str, channel_emoji: str) -> str:
    if not text or not channel_emoji:
        return text

    stripped = text.lstrip("\u00a0 ")
    norm_ch = _normalize_emoji_for_compare(channel_emoji)
    if not norm_ch:
        return text

    max_len = min(len(stripped), len(channel_emoji) + 4)
    for size in range(max_len, 0, -1):
        prefix = stripped[:size]
        if _normalize_emoji_for_compare(prefix) == norm_ch:
            return stripped[size:].lstrip("\u00a0 ")
    return text


def _strip_one_leading_emoji_run(text: str) -> str:
    if not text:
        return text
    match = _LEADING_EMOJI_RUN.match(text)
    if match:
        return text[match.end() :]
    return text


def strip_leading_emojis_from_html(
    text: str, channel_emoji: Optional[str] = None
) -> str:
    """Знімає емодзі донора на початку, коли канал додає своє емодзі."""
    if not text:
        return text or ""

    channel_emoji = (channel_emoji or "").strip()
    if not channel_emoji:
        return text

    result = _strip_literal_channel_emoji_prefix(text, channel_emoji)

    for _ in range(12):
        before = result
        work = result.lstrip("\u00a0 ")

        tg = _TG_EMOJI_LEADING.match(work)
        if tg:
            result = work[tg.end() :]
            if result != before:
                continue

        tag = _OPEN_INLINE_TAG.match(work)
        if tag:
            open_tag = tag.group(1)
            inner = work[len(open_tag) :]
            inner_lead = inner.lstrip("\u00a0 ")
            tg_inner = _TG_EMOJI_LEADING.match(inner_lead)
            if tg_inner:
                result = open_tag + inner_lead[tg_inner.end() :]
                if result != before:
                    continue
            inner_stripped = _strip_one_leading_emoji_run(inner)
            if inner_stripped != inner:
                result = open_tag + inner_stripped
                if result != before:
                    continue

        work_stripped = _strip_one_leading_emoji_run(work)
        if work_stripped != work:
            result = work_stripped
            continue

        break

    return result


def remove_empty_markup(html: str) -> str:
    """Прибирає порожні inline-теги і якорі, що лишаються після чорного списку."""
    text = html or ""
    for _ in range(6):
        cleaned = _EMPTY_INLINE_RE.sub("", text)
        cleaned = _EMPTY_ANCHOR_RE.sub("", cleaned)
        if cleaned == text:
            break
        text = cleaned
    return text


def normalize_caption_html(html: str) -> str:
    """Один порожній рядок між абзацами, без переносу одразу всередині тега."""
    if not html:
        return html or ""
    text = html.replace("\r\n", "\n").replace("\r", "\n")
    text = remove_empty_markup(text)
    text = _INLINE_OPEN_WS_RE.sub(r"\1", text)
    text = _INLINE_CLOSE_WS_RE.sub(r"\1", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_TAG_RE = re.compile(r"<[^>]+>")
_WORD_RE = re.compile(r"\w", re.UNICODE)


def strip_foreign_premium_emoji_html(html: str) -> str:
    """Прибирає преміум-емодзі донора. Емодзі каналу і підпис додаються пізніше."""
    text = html or ""
    if not text:
        return ""
    text = _TG_EMOJI_HTML_RE.sub("", text)
    text = re.sub(r"</?tg-emoji\b[^>]*>", "", text, flags=re.IGNORECASE)
    text = _PREMIUM_EMOJI_CANONICAL_RE.sub("", text)
    text = remove_empty_markup(text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n[ \t]+", "\n", text)
    return text.strip()


def drop_trailing_symbol_only_lines(html: str) -> str:
    """Прибирає хвіст рядків без літер і цифр: залишок підпису донора після чорного списку."""
    import html as html_lib

    lines = (html or "").split("\n")
    while lines:
        plain = html_lib.unescape(_TAG_RE.sub("", lines[-1])).replace("\xa0", " ").strip()
        if plain and _WORD_RE.search(plain):
            break
        lines.pop()
    return "\n".join(lines).rstrip()


def trim_before_signature(html: str) -> str:
    """Лишає тіло без хвостових порожніх рядків перед автопідписом."""
    text = normalize_caption_html(html)
    previous = None
    while previous != text:
        previous = text
        text = text.rstrip()
        text = _TRAILING_CLOSE_TAG_RE.sub(r"\1", text)
        text = _TRAILING_BREAK_RE.sub("", text)
        text = remove_empty_markup(text)
    return text.rstrip()
