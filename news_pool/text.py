"""Робота з текстом: HTML→текст, чистка шаблонного сміття, визначення мови."""
from __future__ import annotations

import html
import re
from typing import Iterable, Optional

from bs4 import BeautifulSoup

_WS = re.compile(r"[ \t\u00a0\u200b\u2009]+")

# Рядки-«сміття», які часто лишаються після екстракції (рівень абзацу).
BOILERPLATE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"^(читайте|дивіться|дивитись|читать|смотрите)\s+(також|теж|также)\b.*",
        r"^(підписуйтесь|підписуйтеся|підписывайтесь|підписатися|підпишіться)\b.*",
        r"^(слідкуйте|стежте)\s+за\s+нам.*",
        r"^(фото|відео|ілюстративне фото|фото:|джерело|источник)\s*[:：].{0,120}$",
        r"^(read more|related|more:|sign up|subscribe|advertisement|follow us|watch:|listen:)\b.*",
        r"^(lesen sie auch|mehr dazu|mehr zum thema|anzeige)\b.*",
        r"^(lire aussi|à lire aussi|abonnez-vous)\b.*",
        r"^(reporting by|editing by|additional reporting|our standards:).*",
        r"^©.*",
        r"^\(?(реклама|на правах реклами)\)?$",
        r"^(share|поділитися|поширити|tweet|facebook|telegram)$",
    )
)


def html_to_text(fragment: str) -> str:
    """Перетворює HTML-фрагмент (опис з RSS) на чистий текст із абзацами."""
    if not fragment:
        return ""
    if "<" not in fragment and "&" not in fragment:
        return normalize_ws(fragment)
    soup = BeautifulSoup(fragment, "lxml")
    for t in soup(["script", "style", "iframe", "noscript", "figure", "img"]):
        t.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    paras = []
    blocks = soup.find_all(["p", "li", "h1", "h2", "h3", "h4", "blockquote"])
    if blocks:
        for b in blocks:
            txt = normalize_ws(b.get_text(" ", strip=True))
            if txt:
                paras.append(txt)
    else:
        paras = [normalize_ws(x) for x in soup.get_text("\n").split("\n") if x.strip()]
    return "\n\n".join(paras)


def normalize_ws(s: str) -> str:
    s = html.unescape(s or "")
    s = _WS.sub(" ", s)
    s = re.sub(r"\s*\n\s*", "\n", s)
    return s.strip()


def clean_article_text(text: str, title: str = "", extra_patterns: Iterable[re.Pattern[str]] = ()) -> str:
    """Прибирає дублікат заголовка на початку, службові рядки, повтори абзаців."""
    if not text:
        return ""
    lines = [normalize_ws(x) for x in re.split(r"\n+", text)]
    pats = (*BOILERPLATE_PATTERNS, *extra_patterns)
    out: list[str] = []
    seen: set[str] = set()
    tnorm = _simple(title)
    for i, ln in enumerate(lines):
        if not ln or len(ln) < 2:
            continue
        if i < 2 and tnorm and _simple(ln) == tnorm:
            continue
        if any(p.match(ln) for p in pats):
            continue
        key = _simple(ln)
        if key in seen:
            continue
        seen.add(key)
        out.append(ln)
    return "\n\n".join(out)


def _simple(s: str) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


_UK_ONLY = set("іїєґ")
_RU_ONLY = set("ыэъё")


def detect_language(text: str, default: Optional[str] = None) -> Optional[str]:
    """Легка евристика без залежностей: uk/ru за літерами, en/de/fr — за замовчуванням джерела."""
    sample = (text or "")[:1500].lower()
    cyr = sum(1 for c in sample if "а" <= c <= "я" or c in "іїєґёъыэ")
    lat = sum(1 for c in sample if "a" <= c <= "z")
    if cyr > lat and cyr > 10:
        uk = sum(1 for c in sample if c in _UK_ONLY)
        ru = sum(1 for c in sample if c in _RU_ONLY)
        return "uk" if uk >= ru else "ru"
    if lat > cyr and lat > 10:
        if default in ("en", "de", "fr", "pl"):
            return default
        return "en"
    return default
