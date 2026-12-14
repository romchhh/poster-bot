"""Каталог джерел.

Статус URL стрічок (перевірено пошуком у грудні 2026; «live-перевірка» —
команда `python -m news_pool check` на вашому сервері):
  [web]    URL знайдено в публічних джерелах/на самому сайті
  [memory] URL відомий зі стандартних схем, потребує live-перевірки
  [google] офіційного RSS немає — використовується Google News RSS (`site:` пошук)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

GN = "https://news.google.com/rss/search?q=when:1d+site:{site}&hl={hl}&gl={gl}&ceid={ceid}"


def google_news(site: str, hl: str = "en-US", gl: str = "US", ceid: str = "US:en") -> str:
    return GN.format(site=site, hl=hl, gl=gl, ceid=ceid)


@dataclass(frozen=True)
class FeedSpec:
    url: str
    kind: str = "rss"          # rss | google_news
    fallback: bool = False     # пробувати лише якщо основні стрічки не працюють
    label: str = ""


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    group: str                  # "ua" | "world"
    country: str
    language: str               # основна мова контенту: uk | ru | en | de | fr
    home: str
    feeds: tuple[FeedSpec, ...]
    paywalled: bool = False
    page_fetch: str = "auto"    # auto | always | never
    skip_url_patterns: tuple[str, ...] = ()   # підрядки URL, які пропускаємо (відео-хаби, платні розділи тощо)
    only_url_patterns: tuple[str, ...] = ()   # якщо задано — беремо лише URL з цими підрядками
    headers: Mapping[str, str] = field(default_factory=dict)
    enabled: bool = True
    note: str = ""


SOURCES: tuple[Source, ...] = (
    # ───────────── Українські ─────────────
    Source(
        id="ukrinform", name="Укрінформ", group="ua", country="UA", language="uk",
        home="https://www.ukrinform.ua/",
        feeds=(FeedSpec("https://www.ukrinform.ua/rss/block-lastnews", label="останні новини [web]"),),
        skip_url_patterns=("/block-photo", "/block-video", "/block-infographics"),
    ),
    Source(
        id="suspilne", name="Суспільне Новини", group="ua", country="UA", language="uk",
        home="https://suspilne.media/",
        feeds=(FeedSpec("https://suspilne.media/rss/all.rss", label="усі новини [web]"),),
        skip_url_patterns=("mediateka.suspilne.media",),
    ),
    Source(
        id="interfax", name="Інтерфакс-Україна", group="ua", country="UA", language="uk",
        home="https://interfax.com.ua/",
        feeds=(FeedSpec("https://interfax.com.ua/news/last.rss", label="last.rss [web]"),),
    ),
    Source(
        id="korrespondent", name="Кореспондент", group="ua", country="UA", language="uk",
        home="https://ua.korrespondent.net/",
        feeds=(
            FeedSpec("http://k.img.com.ua/rss/ua/all_news2.0.xml", label="all_news [memory]"),
            FeedSpec(google_news("ua.korrespondent.net", "uk", "UA", "UA:uk"), kind="google_news",
                     fallback=True, label="Google News [google]"),
        ),
        note="Якщо основна стрічка не відповідає — спрацює автовиявлення RSS з головної сторінки.",
    ),
    Source(
        id="unian", name="УНІАН", group="ua", country="UA", language="uk",
        home="https://www.unian.ua/",
        feeds=(FeedSpec("https://rss.unian.net/site/news_ukr.rss", label="news_ukr [web]"),),
        note="Ви дали unian.net (російська версія). Використовується українська: unian.ua.",
    ),
    Source(
        id="focus", name="Фокус", group="ua", country="UA", language="uk",
        home="https://focus.ua/",
        feeds=(
            FeedSpec("https://focus.ua/modules/rss.php", label="modules/rss.php [web]"),
            FeedSpec(google_news("focus.ua", "uk", "UA", "UA:uk"), kind="google_news",
                     fallback=True, label="Google News [google]"),
        ),
    ),
    # ───────────── Міжнародні ─────────────
    Source(
        id="bbc", name="BBC News", group="world", country="GB", language="en",
        home="https://www.bbc.com/news",
        feeds=(
            FeedSpec("https://feeds.bbci.co.uk/news/world/rss.xml", label="world [memory]"),
            FeedSpec("https://feeds.bbci.co.uk/news/rss.xml", label="top stories [memory]"),
        ),
        skip_url_patterns=("/news/videos/", "/news/live/", "/sport/"),
    ),
    Source(
        id="reuters", name="Reuters", group="world", country="GB", language="en",
        home="https://www.reuters.com/world/",
        feeds=(FeedSpec(google_news("reuters.com/world"), kind="google_news", label="Google News [google]"),),
        paywalled=True,
        note="Власного RSS у Reuters немає з 2020 р. Сайт блокує ботів → зазвичай лише заголовок.",
    ),
    Source(
        id="nyt", name="The New York Times", group="world", country="US", language="en",
        home="https://www.nytimes.com/",
        feeds=(
            FeedSpec("https://rss.nytimes.com/services/xml/rss/nyt/World.xml", label="World [memory]"),
            FeedSpec("https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml", label="HomePage [memory]"),
        ),
        paywalled=True, skip_url_patterns=("/interactive/", "/video/", "/slideshow/", "/live/"),
        note="Paywall: у стрічці заголовок + анонс + фото, повний текст недоступний.",
    ),
    Source(
        id="ft", name="Financial Times", group="world", country="GB", language="en",
        home="https://www.ft.com/",
        feeds=(
            FeedSpec("https://www.ft.com/world?format=rss", label="world [memory]"),
            FeedSpec("https://www.ft.com/rss/home", label="home [memory]", fallback=True),
        ),
        paywalled=True, page_fetch="never",
        note="Жорсткий paywall: лише заголовок + анонс.",
    ),
    Source(
        id="france24", name="France 24", group="world", country="FR", language="en",
        home="https://www.france24.com/",
        feeds=(FeedSpec("https://www.france24.com/en/rss", label="en [memory]"),),
        skip_url_patterns=("/video/", "/live", "/programs/"),
    ),
    Source(
        id="thetimes", name="The Times", group="world", country="GB", language="en",
        home="https://www.thetimes.com/",
        feeds=(
            FeedSpec(google_news("thetimes.com"), kind="google_news", label="Google News [google]"),
            FeedSpec(google_news("thetimes.co.uk"), kind="google_news", fallback=True,
                     label="Google News (.co.uk) [google]"),
        ),
        paywalled=True, page_fetch="never",
        note="Офіційного RSS немає, жорсткий paywall: лише заголовок.",
    ),
    Source(
        id="bild", name="Bild", group="world", country="DE", language="de",
        home="https://www.bild.de/",
        feeds=(
            FeedSpec("https://www.bild.de/rssfeeds/vw-alles/vw-alles-26970192,sort=1,view=rss2.bild.xml",
                     label="alles [memory]"),
            FeedSpec(google_news("bild.de", "de", "DE", "DE:de"), kind="google_news",
                     fallback=True, label="Google News [google]"),
        ),
        skip_url_patterns=("/bild-plus/", "/video/", "/sport/"),
    ),
)

SOURCES_BY_ID: dict[str, Source] = {s.id: s for s in SOURCES}


def default_sources() -> list[Source]:
    return [s for s in SOURCES if s.enabled]
