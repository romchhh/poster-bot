"""Багатоетапна дедуплікація новин між усіма джерелами.

Етапи (від дешевого до дорогого):
  0. точний збіг canonical URL (робить сховище);
  1. «відбиток» (fingerprint): токени заголовка, початок тексту, імена та числа;
  2. порівняння з новинами за останні N годин → dup / maybe / different;
  3. «maybe» → AI-суддя (необов'язковий): duplicate | update | different.
     «update» = та сама подія, але з реально новими подробицями → новина ПРОХОДИТЬ.

Міжмовне порівняння (EN↔UK↔DE) спирається на імена/числа: кирилиця
транслітерується й зводиться до «скелета» приголосних (Зеленський≈Zelensky,
Трамп≈Trump), після чого збіги віддаються судді.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional, Protocol

from .models import Article

# ───────────── токенізація ─────────────

_STOP = {
    "uk": set("та але що як для при про від під над між після перед його її їх він вона вони це той ця ці які який яка яке чи або ще вже також був була було були буде є не ні так"
              " але лише тільки може можуть мають має".split()),
    "ru": set("и но что как для при про от под над между после перед его ее их он она они это тот эта эти какой какая какое или либо еще уже также был была было были будет не нет так только может могут".split()),
    "en": set("the a an and or but of to in on at for with by from as is are was were be been it its this that these those after before over under into about says said will would has have had not new".split()),
    "de": set("der die das und oder aber von zu in auf an für mit bei aus als ist sind war waren wird nicht ein eine einem einen einer nach vor über unter sagt".split()),
}
_ALL_STOP = set().union(*_STOP.values())
_WORD = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
_NUM = re.compile(r"\d[\d\s.,]*\d|\d")
_CAP = re.compile(r"\b([A-ZА-ЯІЇЄҐ][a-zа-яіїєґ'’\-]{2,})")
_CAP_STOP = {w.capitalize() for w in _ALL_STOP} | {
    "Але", "Якщо", "Після", "Коли", "Також", "Раніше", "Українська", "Україна", "Ukraine", "The", "This", "That",
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
    "Понеділок", "Вівторок", "Середа", "Четвер", "Пʼятниця", "Субота", "Неділя",
}

_TR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "є": "e", "ж": "z", "з": "z",
    "и": "y", "і": "i", "ї": "i", "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p",
    "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "c", "ш": "s", "щ": "s",
    "ь": "", "ъ": "", "ы": "y", "э": "e", "ю": "u", "я": "a", "ё": "e", "'": "", "’": "", "ʼ": "",
}
_SKEL_MAP = str.maketrans({"h": "g", "c": "k", "q": "k", "w": "v", "x": "k"})


def _stem(tok: str) -> str:
    return tok[:5]


def tokenize(text: str) -> list[str]:
    return [t for t in _WORD.findall((text or "").lower()) if t not in _ALL_STOP]


def skeleton(word: str) -> str:
    """Зворотно-незалежний «скелет» імені: трансліт → приголосні → перші 5."""
    w = "".join(_TR.get(ch, ch) for ch in word.lower())
    w = re.sub(r"[^a-z]", "", w).translate(_SKEL_MAP)
    w = re.sub(r"[aeiouy]", "", w)
    w = re.sub(r"(.)\1+", r"\1", w)
    return w[:5]


def _numbers(text: str) -> set[str]:
    out = set()
    for m in _NUM.findall(text or ""):
        n = re.sub(r"[\s.,]", "", m)
        if len(n) >= 2 and not (len(n) == 4 and 1990 <= int(n) <= 2035):
            out.add(n)
    return out


def _entities(text: str) -> set[str]:
    out = set()
    for w in _CAP.findall(text or ""):
        if w in _CAP_STOP:
            continue
        s = skeleton(w)
        if len(s) >= 3:
            out.add(s)
    return out


@dataclass
class Fingerprint:
    lang: str
    title_stems: frozenset[str]
    lead_stems: frozenset[str]
    entities: frozenset[str]
    numbers: frozenset[str]

    def to_json(self) -> str:
        return json.dumps({
            "lang": self.lang, "t": sorted(self.title_stems), "l": sorted(self.lead_stems),
            "e": sorted(self.entities), "n": sorted(self.numbers)}, ensure_ascii=False)

    @classmethod
    def from_json(cls, s: str) -> "Fingerprint":
        d = json.loads(s)
        return cls(d["lang"], frozenset(d["t"]), frozenset(d["l"]), frozenset(d["e"]), frozenset(d["n"]))


def fingerprint(title: str, text: str, summary: str, lang: Optional[str]) -> Fingerprint:
    body = text or summary or ""
    lead = body[:900]
    return Fingerprint(
        lang=lang or "xx",
        title_stems=frozenset(_stem(t) for t in tokenize(title)),
        lead_stems=frozenset(_stem(t) for t in tokenize(lead)),
        entities=frozenset(_entities(title + ". " + lead[:500])),
        numbers=frozenset(_numbers(title + " " + lead[:500])),
    )


def _jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@dataclass
class Comparison:
    verdict: str                       # dup | maybe | different
    score: float
    title: float = 0.0
    lead: float = 0.0
    common_entities: int = 0
    common_numbers: int = 0
    cross_lang: bool = False


def compare(a: Fingerprint, b: Fingerprint) -> Comparison:
    cross = a.lang != b.lang and "xx" not in (a.lang, b.lang)
    ents = a.entities & b.entities
    nums = a.numbers & b.numbers
    ent_ov = len(ents) / max(1, min(len(a.entities), len(b.entities)))
    if cross:
        score = min(1.0, 0.25 * len(ents) + 0.2 * len(nums))
        if (len(ents) >= 2 and len(nums) >= 1) or (len(ents) >= 3 and ent_ov >= 0.5):
            return Comparison("maybe", score, 0, 0, len(ents), len(nums), True)
        return Comparison("different", score, 0, 0, len(ents), len(nums), True)

    t = _jaccard(a.title_stems, b.title_stems)
    l = _jaccard(a.lead_stems, b.lead_stems)
    score = max(t, 0.5 * t + 0.5 * l, l * 0.9)
    if t >= 0.8 or (t >= 0.55 and l >= 0.5) or l >= 0.75:
        return Comparison("dup", score, t, l, len(ents), len(nums))
    if t >= 0.35 or l >= 0.3 or (len(ents) >= 3 and ent_ov >= 0.5):
        return Comparison("maybe", score, t, l, len(ents), len(nums))
    return Comparison("different", score, t, l, len(ents), len(nums))


# ───────────── AI-суддя ─────────────

Verdict = str  # "duplicate" | "update" | "different"


class DuplicateJudge(Protocol):
    async def __call__(self, new: Article, existing: Article) -> Verdict: ...


JUDGE_PROMPT = """Ти редактор новинної стрічки. Визнач, чи описують дві публікації ОДНУ подію.

Публікація A (вже в базі, джерело: {a_src}):
Заголовок: {a_title}
Текст: {a_text}

Публікація B (нова, джерело: {b_src}):
Заголовок: {b_title}
Текст: {b_text}

Відповідай РІВНО одним словом:
duplicate — та сама подія, B не містить суттєво нової інформації;
update    — та сама подія, але B додає реально нові факти/цифри/наслідки;
different — це різні події (навіть якщо тема й учасники однакові).
Відповідь:"""


def build_judge_prompt(new: Article, existing: Article, max_chars: int = 900) -> str:
    return JUDGE_PROMPT.format(
        a_src=existing.source_name, a_title=existing.title, a_text=(existing.body or "")[:max_chars],
        b_src=new.source_name, b_title=new.title, b_text=(new.body or "")[:max_chars])


def parse_verdict(answer: str) -> Verdict:
    a = (answer or "").strip().lower()
    for key in ("duplicate", "update", "different"):
        if a.startswith(key) or re.search(rf"\b{key}\b", a):
            return key
    return "different"          # невпевнена відповідь = не губимо новину


def make_llm_judge(llm_call: Callable[[str], Awaitable[str]]) -> DuplicateJudge:
    """Обгортка: передайте async-функцію, яка приймає prompt і повертає текст відповіді AI."""
    async def judge(new: Article, existing: Article) -> Verdict:
        return parse_verdict(await llm_call(build_judge_prompt(new, existing)))
    return judge


# ───────────── індекс останніх новин ─────────────

@dataclass
class IndexedItem:
    article_id: str
    story_id: str
    source_id: str
    fp: Fingerprint
    published_at: Optional[datetime]
    discovered_at: datetime
    title: str = ""


@dataclass
class DedupResult:
    decision: str                       # new | duplicate | update
    story_id: Optional[str] = None      # існуюча подія (для duplicate/update)
    matched_article_id: Optional[str] = None
    reason: str = ""
    judged: bool = False


class RecentIndex:
    """Лінійний скан по новинах за вікно (кілька тисяч — мілісекунди)."""

    def __init__(self) -> None:
        self.items: list[IndexedItem] = []

    def add(self, item: IndexedItem) -> None:
        self.items.append(item)

    def prune(self, cutoff: datetime) -> None:
        self.items = [i for i in self.items if i.discovered_at >= cutoff]

    def candidates(self, fp: Fingerprint, exclude_id: str | None = None, top: int = 3
                   ) -> list[tuple[IndexedItem, Comparison]]:
        scored: list[tuple[IndexedItem, Comparison]] = []
        for it in self.items:
            if it.article_id == exclude_id:
                continue
            c = compare(fp, it.fp)
            if c.verdict != "different":
                scored.append((it, c))
        scored.sort(key=lambda x: (x[1].verdict == "dup", x[1].score), reverse=True)
        return scored[:top]
