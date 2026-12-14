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


def canonical_url(url: str) -> str:
    """Прибирає трекінг-параметри, фрагмент, www, зайвий слеш; http→https."""
    url = (url or "").strip()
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
    link = link.strip()
    if not link or link.startswith(("data:", "javascript:", "about:", "#")):
        return None
    if link.startswith("//"):
        link = "https:" + link
    return urljoin(base, link)


def host_of(url: str) -> str:
    return urlsplit(url).netloc.lower()


def media_key(url: str) -> str:
    """Ключ для дедуплікації картинок: хост+шлях без параметрів розміру."""
    p = urlsplit(url)
    path = re.sub(r"/(\d{2,4})(x\d{2,4})?/", "/_/", p.path)
    return f"{p.netloc.lower()}{path}"
