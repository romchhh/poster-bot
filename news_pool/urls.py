"""Нормалізація URL та дрібні утиліти."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

_TRACKING_PREFIXES = ("utm_", "mc_", "pk_", "ga_", "hsa_")
_TRACKING_KEYS = {
    "fbclid", "gclid", "yclid", "dclid", "msclkid", "igshid", "ref", "ref_src", "referrer",
    "cmpid", "ocid", "ito", "smid", "smtyp", "partner", "source", "src", "taid", "mkt_tok",
    "_ga", "_gl", "amp", "outputtype", "output", "rss", "from", "feature", "ncid", "sr_share",
    "at_medium", "at_campaign", "cid", "cmp", "wt_mc", "xtor", "ns_mchannel", "ns_source",
    "ns_campaign", "ns_linkname", "ns_fee", "link_location", "scrolla",
}
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_HTTP_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_TRAIL_PUNCT = ".,;)]}>\"'"


def extract_http_urls(raw: str) -> list[str]:
    """Витягує http(s) URL з рядка; RSS інколи кладе кілька посилань через таб/пробіл."""
    text = (raw or "").strip()
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    chunks = re.split(r"[\s\x00-\x1f]+", text)
    candidates = chunks if any(c.lower().startswith(("http://", "https://")) for c in chunks) else _HTTP_URL_RE.findall(text)
    if not candidates:
        candidates = _HTTP_URL_RE.findall(text)
    for item in candidates:
        url = item.strip().strip(_TRAIL_PUNCT)
        url = _CTRL_RE.sub("", url)
        if not url.lower().startswith(("http://", "https://")):
            continue
        if url not in seen:
            seen.add(url)
            found.append(url)
    return found


def _host_key(url: str) -> str:
    host = urlsplit(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _has_article_path(url: str) -> bool:
    path = (urlsplit(url).path or "/").rstrip("/")
    return bool(path)


def sanitize_url(raw: str, *, prefer_host: str | None = None) -> str:
    """Очищає URL: прибирає керівні символи і з кількох посилань обирає придатне."""
    urls = extract_http_urls(raw)
    if not urls:
        cleaned = _CTRL_RE.sub("", (raw or "")).strip()
        return cleaned
    if len(urls) == 1:
        return urls[0]

    prefer = (prefer_host or "").lower()
    if prefer.startswith("www."):
        prefer = prefer[4:]

    def score(url: str) -> tuple[int, int, int]:
        host = _host_key(url)
        host_match = 1 if prefer and (host == prefer or host.endswith("." + prefer) or prefer.endswith("." + host)) else 0
        return (_has_article_path(url), host_match, -urls.index(url))

    return max(urls, key=score)


def is_http_url(url: str) -> bool:
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc) and " " not in (url or "") and "\t" not in (url or "")


def canonical_url(url: str) -> str:
    """Прибирає трекінг-параметри, фрагмент, www, зайвий слеш; http→https."""
    url = sanitize_url(url)
    if not url:
        return ""
    parts = urlsplit(url)
    scheme = "https" if parts.scheme in ("http", "https", "") else parts.scheme
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_KEYS and not k.lower().startswith(_TRACKING_PREFIXES)
    ]
    path = re.sub(r"/{2,}", "/", parts.path)
    if path.endswith("/amp") or path.endswith("/amp/"):
        path = path.rsplit("/amp", 1)[0]
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return urlunsplit((scheme, host, path, urlencode(sorted(query)), ""))


def absolutize(base: str, link: str | None) -> str | None:
    if not link:
        return None
    link = sanitize_url(link) if re.search(r"https?://", link, re.I) else _CTRL_RE.sub("", link).strip()
    if not link or link.startswith(("data:", "javascript:", "about:", "#")):
        return None
    if link.startswith("//"):
        link = "https:" + link
    joined = urljoin(sanitize_url(base) or base, link)
    return sanitize_url(joined) or joined


def host_of(url: str) -> str:
    return urlsplit(sanitize_url(url) or url).netloc.lower()


def media_key(url: str) -> str:
    """Ключ для дедуплікації картинок: хост+шлях без параметрів розміру."""
    p = urlsplit(url)
    path = re.sub(r"/(\d{2,4})(x\d{2,4})?/", "/_/", p.path)
    return f"{p.netloc.lower()}{path}"
