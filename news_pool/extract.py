"""Витягування повного тексту, фото, відео та метаданих зі сторінки статті."""
from __future__ import annotations

import copy
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from bs4 import BeautifulSoup, Tag

from .models import MediaItem
from .text import clean_article_text, detect_language, normalize_ws
from .urls import absolutize, media_key

log = logging.getLogger("news_pool.extract")

_BAD_IMG = re.compile(
    r"(logo|icon|avatar|sprite|pixel|tracking|spacer|blank|placeholder|emoji|badge|"
    r"banner|/ads?/|advert|promo|button|share|social|gravatar|1x1|loader|spinner|"
    r"/author|/profile|/flags?/|app-store|google-play)", re.I)
_BAD_CONTAINER = ("aside", "nav", "footer", "header", "form", "script", "style", "noscript")
_BAD_CLASS = re.compile(
    r"(related|recommend|more-news|read-also|sidebar|widget|newsletter|subscribe|"
    r"advert|promo|comment|share|social|breadcrumb|footer|trending|popular)", re.I)

_YT = re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:embed|v)/|youtu\.be/)([\w-]{6,})")
_EMBED_HOSTS = ("vimeo.com", "dailymotion.com", "facebook.com/plugins/video", "player.", "rutube.ru")


@dataclass
class PageData:
    title: str = ""
    description: str = ""
    text: str = ""
    published_at: Optional[datetime] = None
    authors: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    section: Optional[str] = None
    language: Optional[str] = None
    canonical: Optional[str] = None
    site_name: Optional[str] = None
    images: list[MediaItem] = field(default_factory=list)
    videos: list[MediaItem] = field(default_factory=list)
    paywalled: bool = False


# ───────────── допоміжне ─────────────

def _meta(soup: BeautifulSoup, *names: str) -> list[str]:
    vals: list[str] = []
    for n in names:
        for m in soup.find_all("meta", attrs={"property": n}) + soup.find_all("meta", attrs={"name": n}):
            c = (m.get("content") or "").strip()
            if c:
                vals.append(c)
    return vals


def _parse_dt(s: Any) -> Optional[datetime]:
    if not s or not isinstance(s, str):
        return None
    s = s.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%a, %d %b %Y %H:%M:%S %z"):
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                dt = None  # type: ignore[assignment]
        if dt is None:
            return None
    if dt.tzinfo is None:
        return None          # без пояса не вгадуємо — краще довіритись даті зі стрічки
    return dt.astimezone(timezone.utc)


def _as_list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else ([] if v is None else [v])


def _jsonld_objects(soup: BeautifulSoup) -> list[dict[str, Any]]:
    objs: list[dict[str, Any]] = []

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            if "@graph" in o:
                walk(o["@graph"])
            objs.append(o)
        elif isinstance(o, list):
            for i in o:
                walk(i)

    for sc in soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)}):
        raw = (sc.string or sc.get_text() or "").strip()
        if not raw:
            continue
        try:
            walk(json.loads(raw))
        except json.JSONDecodeError:
            try:
                walk(json.loads(re.sub(r"[\x00-\x1f]+", " ", raw)))
            except json.JSONDecodeError:
                continue
    return objs


def _is_type(o: dict[str, Any], *names: str) -> bool:
    t = o.get("@type")
    types = [str(x) for x in _as_list(t)]
    return any(any(n.lower() in x.lower() for n in names) for x in types)


def _img_url(v: Any) -> list[str]:
    out: list[str] = []
    for i in _as_list(v):
        if isinstance(i, str):
            out.append(i)
        elif isinstance(i, dict):
            u = i.get("url") or i.get("contentUrl")
            if isinstance(u, str):
                out.append(u)
    return out


def _srcset_best(srcset: str) -> Optional[str]:
    best, best_w = None, -1
    for part in srcset.split(","):
        bits = part.strip().split()
        if not bits:
            continue
        w = 0
        if len(bits) > 1:
            m = re.match(r"(\d+)(w|x)", bits[1])
            if m:
                w = int(m.group(1)) * (1000 if m.group(2) == "x" else 1)
        if w >= best_w:
            best, best_w = bits[0], w
    return best


def _img_src(img: Tag) -> Optional[str]:
    for attr in ("data-src", "data-original", "data-lazy-src", "data-full-src", "data-orig-file"):
        if img.get(attr):
            return img[attr]
    ss = img.get("srcset") or img.get("data-srcset")
    if ss:
        b = _srcset_best(ss)
        if b:
            return b
    return img.get("src")


def _small(img: Tag, min_side: int) -> bool:
    for a in ("width", "height"):
        v = str(img.get(a, "")).strip().rstrip("px")
        if v.isdigit() and int(v) < min_side:
            return True
    return False


def _youtube_watch(url: str) -> str:
    m = _YT.search(url)
    return f"https://www.youtube.com/watch?v={m.group(1)}" if m else url


# ───────────── контейнер статті ─────────────

def _article_container(soup: BeautifulSoup) -> Tag:
    cands: list[Tag] = []
    cands += soup.find_all("article")
    cands += soup.find_all(attrs={"itemprop": "articleBody"})
    cands += soup.select("[class*=article-body], [class*=article__body], [class*=post-content], "
                         "[class*=entry-content], [class*=story-body], [class*=news-text], [class*=content__text]")
    best, best_score = None, 0
    for c in cands:
        score = sum(len(p.get_text(" ", strip=True)) for p in c.find_all("p"))
        if score > best_score:
            best, best_score = c, score
    return best or soup.find("main") or soup.body or soup  # type: ignore[return-value]


def _clean_container(container: Tag) -> Tag:
    c = copy.copy(container)
    for t in c.find_all(_BAD_CONTAINER):
        t.decompose()
    for t in c.find_all(class_=_BAD_CLASS):
        t.decompose()
    for t in c.find_all(attrs={"id": _BAD_CLASS}):
        t.decompose()
    return c


def _soup_text(container: Tag) -> str:
    paras = [normalize_ws(p.get_text(" ", strip=True)) for p in container.find_all(["p", "h2", "h3", "blockquote", "li"])]
    paras = [p for p in paras if len(p) > 25]
    return "\n\n".join(paras)


# ───────────── головна функція ─────────────

def extract_page(content: bytes, url: str, *, default_lang: Optional[str] = None,
                 min_image_side: int = 200, max_images: int = 8, max_videos: int = 2) -> PageData:
    soup = BeautifulSoup(content, "lxml")
    pd = PageData()
    ld = _jsonld_objects(soup)
    ld_art = next((o for o in ld if _is_type(o, "Article", "NewsArticle", "ReportageNewsArticle", "BlogPosting")), None)

    # --- метадані ---
    pd.title = normalize_ws((_meta(soup, "og:title", "twitter:title") or [""])[0]
                            or (ld_art or {}).get("headline", "")
                            or (soup.title.get_text() if soup.title else ""))
    pd.description = normalize_ws((_meta(soup, "og:description", "description", "twitter:description") or [""])[0])
    pd.site_name = (_meta(soup, "og:site_name") or [None])[0]
    can = soup.find("link", rel="canonical")
    pd.canonical = absolutize(url, can.get("href")) if can else None
    pd.published_at = (
        _parse_dt((_meta(soup, "article:published_time", "og:article:published_time", "pubdate",
                         "date", "DC.date.issued", "parsely-pub-date") or [None])[0])
        or _parse_dt((ld_art or {}).get("datePublished"))
    )
    pd.section = (_meta(soup, "article:section") or [None])[0] or ((ld_art or {}).get("articleSection") if isinstance((ld_art or {}).get("articleSection"), str) else None)
    tags = _meta(soup, "article:tag") + [t.strip() for k in _meta(soup, "news_keywords", "keywords") for t in k.split(",")]
    if ld_art and ld_art.get("keywords"):
        kw = ld_art["keywords"]
        tags += [t.strip() for t in (kw.split(",") if isinstance(kw, str) else map(str, kw))]
    pd.tags = list(dict.fromkeys(t for t in tags if 2 < len(t) < 60))[:12]
    auth: list[str] = []
    if ld_art:
        for a in _as_list(ld_art.get("author")):
            n = a.get("name") if isinstance(a, dict) else a
            if isinstance(n, str) and n.strip():
                auth.append(n.strip())
    auth += [a for a in _meta(soup, "author", "article:author") if not a.startswith("http")]
    pd.authors = list(dict.fromkeys(auth))[:4]
    html_tag = soup.find("html")
    lang_attr = (html_tag.get("lang") if html_tag else None) or (_meta(soup, "og:locale") or [None])[0]
    free = (ld_art or {}).get("isAccessibleForFree")
    pd.paywalled = str(free).lower() == "false" or any(
        v.lower() in ("locked", "metered") for v in _meta(soup, "article:content_tier"))

    # --- текст ---
    text = ""
    try:
        import trafilatura
        doc = trafilatura.bare_extraction(content, url=url, include_comments=False, include_tables=False,
                                          include_images=False, favor_precision=True, with_metadata=False)
        if doc is not None:
            text = (doc.get("text") if isinstance(doc, dict) else getattr(doc, "text", "")) or ""
    except Exception as e:  # noqa: BLE001
        log.debug("trafilatura failed for %s: %s", url, e)
    container = _clean_container(_article_container(soup))
    soup_text = _soup_text(container)
    ld_body = normalize_ws((ld_art or {}).get("articleBody", "") or "") if ld_art else ""
    ld_body = re.sub(r"\s*(?<=[.!?])\s{2,}", "\n\n", ld_body) if ld_body else ""
    # беремо найповніший з трьох варіантів, але не «весь сайт»
    options = [t for t in (text, ld_body, soup_text) if t]
    if options:
        text = max(options, key=len) if len(max(options, key=len)) < 3 * len(options[0]) + 500 else options[0]
    pd.text = clean_article_text(text, pd.title)
    pd.language = detect_language(pd.text or pd.description, default_lang or (lang_attr or "")[:2] or None)

    # --- зображення ---
    imgs: list[MediaItem] = []
    og_imgs = _meta(soup, "og:image", "og:image:secure_url", "twitter:image", "twitter:image:src")
    for u in og_imgs:
        a = absolutize(url, u)
        if a:
            imgs.append(MediaItem("image", a, pd.description[:200] or None, "og"))
    if ld_art:
        for u in _img_url(ld_art.get("image")) + _img_url(ld_art.get("thumbnailUrl")):
            a = absolutize(url, u)
            if a:
                imgs.append(MediaItem("image", a, None, "jsonld"))
    for fig in container.find_all(["figure", "picture", "img"]):
        img = fig if fig.name == "img" else fig.find("img")
        if not img or (fig.name == "picture" and fig.find_parent("figure")):
            continue
        src = _img_src(img)
        a = absolutize(url, src)
        if not a or a.lower().split("?")[0].endswith(".svg"):
            continue
        if _BAD_IMG.search(a) or _small(img, min_image_side):
            continue
        cap_tag = (fig if fig.name == "figure" else img.find_parent("figure"))
        cap = None
        if cap_tag is not None and cap_tag.find("figcaption"):
            cap = normalize_ws(cap_tag.find("figcaption").get_text(" ", strip=True))
        cap = cap or normalize_ws(img.get("alt") or "") or None
        imgs.append(MediaItem("image", a, cap[:300] if cap else None, "body"))
    seen: set[str] = set()
    for m in imgs:
        if _BAD_IMG.search(m.url) and m.origin != "og":
            continue
        k = media_key(m.url)
        if k in seen:
            continue
        seen.add(k)
        pd.images.append(m)
        if len(pd.images) >= max_images:
            break

    # --- відео ---
    vids: list[MediaItem] = []
    for u in _meta(soup, "og:video", "og:video:url", "og:video:secure_url", "twitter:player:stream"):
        a = absolutize(url, u)
        if a:
            vids.append(MediaItem("video", _youtube_watch(a), None, "og"))
    for o in ld:
        if _is_type(o, "VideoObject"):
            for k in ("contentUrl", "embedUrl"):
                a = absolutize(url, o.get(k)) if isinstance(o.get(k), str) else None
                if a:
                    vids.append(MediaItem("video", _youtube_watch(a), o.get("name"), "jsonld"))
    for v in container.find_all("video"):
        srcs = [v.get("src")] + [s.get("src") for s in v.find_all("source")]
        for s in srcs:
            a = absolutize(url, s)
            if a:
                vids.append(MediaItem("video", a, None, "body"))
    for fr in container.find_all("iframe"):
        a = absolutize(url, fr.get("src") or fr.get("data-src"))
        if a and (_YT.search(a) or any(h in a for h in _EMBED_HOSTS)):
            vids.append(MediaItem("video", _youtube_watch(a), None, "embed"))
    vseen: set[str] = set()
    for m in vids:
        if m.url in vseen:
            continue
        vseen.add(m.url)
        pd.videos.append(m)
        if len(pd.videos) >= max_videos:
            break
    return pd
