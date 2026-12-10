"""Parse @povitryanatrivogaaa direction / threat posts into oblast keys."""

from __future__ import annotations

import re
from dataclasses import dataclass

from content.alert_regions import region_names

# Донор напрямків (Telethon peer id без -100 / з -100).
DIRECTION_DONOR_USERNAME = "povitryanatrivogaaa"
DIRECTION_DONOR_CHAT_IDS = frozenset({1547049625, -1001547049625})

# Довші аліаси першими (Київщина перед Київ).
_REGION_ALIASES: list[tuple[str, str]] = [
    ("київська область", "kyiv_oblast"),
    ("київська обл.", "kyiv_oblast"),
    ("київська обл", "kyiv_oblast"),
    ("київщина", "kyiv_oblast"),
    ("м. київ", "kyiv_city"),
    ("місто київ", "kyiv_city"),
    ("києві", "kyiv_city"),
    ("київ", "kyiv_city"),
    ("вінницька область", "vinnytsia"),
    ("вінниччина", "vinnytsia"),
    ("вінниця", "vinnytsia"),
    ("волинська", "volyn"),
    ("волинщина", "volyn"),
    ("волин", "volyn"),
    ("дніпропетровська", "dnipropetrovsk"),
    ("дніпропетровщина", "dnipropetrovsk"),
    ("дніпропетровськ", "dnipropetrovsk"),
    ("дніпро", "dnipropetrovsk"),
    ("донецька", "donetsk"),
    ("донеччина", "donetsk"),
    ("донецьк", "donetsk"),
    ("житомирська", "zhytomyr"),
    ("житомирщина", "zhytomyr"),
    ("житомир", "zhytomyr"),
    ("закарпатська", "zakarpattia"),
    ("закарпаття", "zakarpattia"),
    ("запорізька область", "zaporizhzhia"),
    ("запорізька обл.", "zaporizhzhia"),
    ("запорізька обл", "zaporizhzhia"),
    ("запорізька", "zaporizhzhia"),
    ("запоріжжя", "zaporizhzhia"),
    ("івано-франківська", "ivano-frankivsk"),
    ("івано-франківщина", "ivano-frankivsk"),
    ("франківщина", "ivano-frankivsk"),
    ("кіровоградська", "kirovohrad"),
    ("кіровоградщина", "kirovohrad"),
    ("кіровоград", "kirovohrad"),
    ("луганська", "luhansk"),
    ("луганщина", "luhansk"),
    ("львівська", "lviv"),
    ("львівщина", "lviv"),
    ("львів", "lviv"),
    ("миколаївська", "mykolaiv"),
    ("миколаївщина", "mykolaiv"),
    ("миколаїв", "mykolaiv"),
    ("одеська", "odesa"),
    ("одещина", "odesa"),
    ("одеса", "odesa"),
    ("полтавська", "poltava"),
    ("полтавщина", "poltava"),
    ("полтава", "poltava"),
    ("рівненська", "rivne"),
    ("рівненщина", "rivne"),
    ("рівне", "rivne"),
    ("сумська", "sumy"),
    ("сумщина", "sumy"),
    ("суми", "sumy"),
    ("тернопільська", "ternopil"),
    ("тернопільщина", "ternopil"),
    ("тернопіль", "ternopil"),
    ("харківська", "kharkiv"),
    ("харківщина", "kharkiv"),
    ("харків", "kharkiv"),
    ("херсонська", "kherson"),
    ("херсонщина", "kherson"),
    ("херсон", "kherson"),
    ("хмельницька", "khmelnytskyi"),
    ("хмельниччина", "khmelnytskyi"),
    ("хмельницький", "khmelnytskyi"),
    ("черкаська", "cherkasy"),
    ("черкащина", "cherkasy"),
    ("черкаси", "cherkasy"),
    ("чернівецька", "chernivtsi"),
    ("буковина", "chernivtsi"),
    ("чернівці", "chernivtsi"),
    ("чернігівська", "chernihiv"),
    ("чернігівщина", "chernihiv"),
    ("чернігів", "chernihiv"),
    ("крим", "crimea"),
]

# Додати офіційні назви з region_names
for _key, _ua in region_names.items():
    _alias = (_ua or "").strip().lower()
    if _alias and (_alias, _key) not in _REGION_ALIASES:
        _REGION_ALIASES.append((_alias, _key))

_REGION_ALIASES.sort(key=lambda x: len(x[0]), reverse=True)

_SKIP_PATTERNS = (
    re.compile(r"карта\s+повітряних\s+тривог", re.I),
)

_DIRECTION_HINT = re.compile(
    r"(✈️|🛩|🛸|бпла|бплa|шахед|shahed|ракет|баліст|дрон|крилат|кинжал|"
    r"каб\b|авіабомб|напрям|руха\w*|летит|йде\s+на|→)",
    re.I,
)
_EXPLOSION_HINT = re.compile(r"(💥|вибух)", re.I)

_SECTION_RE = re.compile(
    r"^(?P<head>✈️|🛩|🛸|💥)?\s*(?P<title>[^\n:]{2,60}?)\s*:\s*$",
    re.M,
)


@dataclass(frozen=True)
class DirectionSlice:
    oblast_key: str
    text: str


def _norm_ua(text: str) -> str:
    return re.sub(
        r"\s+",
        " ",
        (text or "").lower().replace("ʼ", "'").replace("’", "'"),
    ).strip()


def match_oblast_key(fragment: str) -> str | None:
    low = _norm_ua(fragment).strip(" .,:;—-")
    if not low:
        return None
    for alias, key in _REGION_ALIASES:
        if alias in low:
            return key
    return None


def find_oblast_keys_in_text(text: str) -> list[str]:
    """Усі області в тексті без перекриття коротших аліасів (Київ ⊂ Київщина)."""
    low = _norm_ua(text)
    if not low:
        return []
    covered = [False] * len(low)
    found: list[str] = []
    for alias, key in _REGION_ALIASES:
        start = 0
        while True:
            i = low.find(alias, start)
            if i < 0:
                break
            j = i + len(alias)
            if not any(covered[i:j]):
                for k in range(i, j):
                    covered[k] = True
                if key not in found:
                    found.append(key)
            start = i + 1
    return found


def is_direction_or_threat_post(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    for pat in _SKIP_PATTERNS:
        if pat.search(raw) and len(raw) < 80:
            return False
    if _DIRECTION_HINT.search(raw):
        return True
    if _EXPLOSION_HINT.search(raw):
        return True
    return False


def _normalize_block(text: str) -> str:
    lines = [ln.rstrip() for ln in (text or "").splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines).strip()


def split_direction_by_regions(text: str) -> list[DirectionSlice]:
    """
    Розбиває пост донора на шматки по областях.
    Мультиблок:
      ✈️Київщина:
      →Іванків/...
      ✈️Одещина:
      →...
    Однорядкові:
      ✈️ Є БПЛA→Вінниця/р-н
      💥 Клевань (Рівненщина) - вибухи
    """
    raw = _normalize_block(text)
    if not raw or not is_direction_or_threat_post(raw):
        return []

    lines = raw.splitlines()
    sections: list[tuple[str | None, list[str]]] = []
    current_key: str | None = None
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf, current_key
        body = _normalize_block("\n".join(buf))
        if body:
            sections.append((current_key, [body]))
        buf = []

    for line in lines:
        m = _SECTION_RE.match(line.strip())
        if m:
            flush()
            title = m.group("title") or ""
            current_key = match_oblast_key(title)
            # Зберігаємо заголовок секції в тілі
            buf = [line.rstrip()]
            continue
        buf.append(line.rstrip())
    flush()

    out: list[DirectionSlice] = []
    seen: set[tuple[str, str]] = set()

    if len(sections) == 1 and sections[0][0] is None:
        found_keys = find_oblast_keys_in_text(raw)
        if not found_keys:
            return []
        for key in found_keys:
            item = (key, raw)
            if item not in seen:
                seen.add(item)
                out.append(DirectionSlice(oblast_key=key, text=raw))
        return out

    for key, bodies in sections:
        body = bodies[0] if bodies else ""
        if not body:
            continue
        keys: list[str] = []
        if key:
            keys.append(key)
        # Призначення в стрілках / шляхах (→…/Київщина)
        for dest_key in find_oblast_keys_in_text(body):
            if dest_key not in keys:
                keys.append(dest_key)
        if not keys:
            continue
        for k in keys:
            item = (k, body)
            if item in seen:
                continue
            seen.add(item)
            out.append(DirectionSlice(oblast_key=k, text=body))
    return out


def filter_slices_for_channel(
    slices: list[DirectionSlice],
    *,
    regions: list[str] | None,
    parse_all: bool,
) -> list[DirectionSlice]:
    if parse_all:
        return list(slices)
    selected = set(regions or [])
    if not selected:
        return []
    return [s for s in slices if s.oblast_key in selected]
