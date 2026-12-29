import json
import asyncio
import html
import logging
import os
import re
from datetime import datetime
from typing import List, Dict, Optional, Set

import httpx
import pytz

from utils.admin_notifications import notify_http_api_error, notify_service_unavailable

logger = logging.getLogger(__name__)

AVAILABLE_GEOS = ["ua", "world", "us", "eu", "ru"]
geo_flags = {
    "ua": "🇺🇦",
    "world": "🌍",
    "us": "🇺🇸",
    "eu": "🇪🇺",
    "ru": "🇷🇺",
}
geo_names = {
    "ua": "Україна",
    "world": "Світ",
    "us": "США",
    "eu": "Європа",
    "ru": "Росія",
}

ODB_NEWS_API_BASE_URL = (
    os.getenv("ODB_NEWS_API_BASE_URL", "https://odb-one.vercel.app") or ""
).rstrip("/")
ODB_NEWS_API_KEY = (os.getenv("ODB_NEWS_API_KEY") or "").strip()
ODB_NEWS_FETCH_LIMIT = int(os.getenv("ODB_NEWS_FETCH_LIMIT", "30") or "30")
ODB_NEWS_MIN_TRUST = int(os.getenv("ODB_NEWS_MIN_TRUST", "60") or "60")
ODB_NEWS_REQUEST_TIMEOUT = float(os.getenv("ODB_NEWS_REQUEST_TIMEOUT", "25") or "25")
ODB_NEWS_MAX_SEND_PER_POLL = int(os.getenv("ODB_NEWS_MAX_SEND_PER_POLL", "5") or "5")
ODB_NEWS_POLL_INTERVAL_MINUTES = float(
    os.getenv("ODB_NEWS_POLL_INTERVAL_MINUTES", "2") or "2"
)

# Псевдо donor chat_id у copy_mirror_pending_publish для новин ODB.
NEWS_API_PSEUDO_DONOR_CHAT_ID = -900_000_000_000_01
NEWS_API_PUBLISH_DONOR_ID = "news_api_publish"

_http_client: Optional[httpx.AsyncClient] = None


async def get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=ODB_NEWS_REQUEST_TIMEOUT)
    return _http_client


EU_LEGACY_CODES = frozenset({
    'at', 'be', 'bg', 'hr', 'cz', 'ee', 'fi', 'fr', 'de', 'gr', 'hu',
    'ie', 'it', 'lv', 'lt', 'lu', 'mt', 'nl', 'pl', 'pt', 'ro', 'sk', 'si',
    'es', 'ch', 'gb', 'eu',
})

_IMAGE_FIELD_KEYS = (
    "image_url",
    "cover_url",
    "image",
    "thumbnail_url",
    "og_image_url",
    "photo_url",
    "media_url",
)

_odb_api_semaphore: Optional[asyncio.Semaphore] = None


def _get_odb_api_semaphore() -> asyncio.Semaphore:
    global _odb_api_semaphore
    if _odb_api_semaphore is None:
        _odb_api_semaphore = asyncio.Semaphore(2)
    return _odb_api_semaphore


def normalize_selected_geos(selected_geos: List[str]) -> List[str]:
    if not selected_geos:
        return []

    normalized = []
    needs_world = False

    for geo in selected_geos:
        code = geo.strip().lower()
        if not code:
            continue
        if code in AVAILABLE_GEOS:
            if code not in normalized:
                normalized.append(code)
        elif code in EU_LEGACY_CODES:
            if 'eu' not in normalized:
                normalized.append('eu')
        else:
            needs_world = True

    if needs_world and 'world' not in normalized:
        normalized.append('world')

    return [region for region in AVAILABLE_GEOS if region in normalized]


def _region_to_api_param(geo: str) -> str:
    code = geo.strip().lower()
    if code == "world":
        return "world"
    return code.upper()


def _normalize_region_key(region: Optional[str]) -> str:
    if not region:
        return "world"
    code = region.strip().lower()
    if code in ("world", "global"):
        return "world"
    aliases = {
        "ua": "ua",
        "ukraine": "ua",
        "us": "us",
        "usa": "us",
        "eu": "eu",
        "europe": "eu",
        "ru": "ru",
        "russia": "ru",
    }
    return aliases.get(code, code)


def _parse_since(last_checked_at: Optional[str]) -> Optional[str]:
    if not last_checked_at:
        return None

    if "T" in last_checked_at:
        return last_checked_at

    kyiv_tz = pytz.timezone("Europe/Kiev")
    for fmt in ("%d.%m.%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(last_checked_at, fmt)
            return kyiv_tz.localize(dt).astimezone(pytz.UTC).isoformat().replace("+00:00", "Z")
        except ValueError:
            continue
    return None


def get_max_published_at(news_items: List[Dict]) -> Optional[str]:
    published_dates = [item.get("published_at") for item in news_items if item.get("published_at")]
    return max(published_dates) if published_dates else None


def _normalize_image_url(url: Optional[str]) -> Optional[str]:
    if not url or not isinstance(url, str):
        return None

    normalized = url.strip()
    if not normalized:
        return None
    if normalized.startswith("//"):
        return f"https:{normalized}"
    if normalized.startswith("/"):
        return f"{ODB_NEWS_API_BASE_URL.rstrip('/')}{normalized}"
    if normalized.startswith("http://") or normalized.startswith("https://"):
        return normalized
    return None


def _image_from_html(text: Optional[str]) -> Optional[str]:
    if not text or not isinstance(text, str) or "<img" not in text.lower():
        return None

    match = re.search(r"""<img[^>]+src=["']([^"']+)["']""", text, flags=re.IGNORECASE)
    if not match:
        return None
    return _normalize_image_url(match.group(1))


def get_news_image_url(news_item: Dict) -> Optional[str]:
    if not news_item:
        return None

    media = news_item.get("media")
    if isinstance(media, dict):
        media_type = str(media.get("type") or "").lower()
        if media_type == "photo":
            normalized = _normalize_image_url(media.get("url"))
            if normalized:
                return normalized

    for key in _IMAGE_FIELD_KEYS:
        normalized = _normalize_image_url(news_item.get(key))
        if normalized:
            return normalized

    images = news_item.get("images")
    if isinstance(images, list):
        for image in images:
            if isinstance(image, str):
                normalized = _normalize_image_url(image)
                if normalized:
                    return normalized
            elif isinstance(image, dict):
                for nested_key in ("url", "image_url", "src"):
                    normalized = _normalize_image_url(image.get(nested_key))
                    if normalized:
                        return normalized

    for html_field in ("summary", "brief", "content", "description"):
        html_image = _image_from_html(news_item.get(html_field))
        if html_image:
            return html_image

    return None


_STRIP_HTML_TAGS_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str) -> str:
    """Прибирає теги, але лишає абзаци: <p> і <br> стають переносами."""
    if not text:
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = re.sub(r"<\s*br\s*/?\s*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</\s*p\s*>", "\n\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<\s*p\b[^>]*>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</\s*(?:div|li|h[1-6]|blockquote)\s*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = _STRIP_HTML_TAGS_RE.sub("", cleaned)
    cleaned = html.unescape(cleaned)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in cleaned.split("\n")]
    kept: List[str] = []
    blank = 0
    for line in lines:
        if not line:
            blank += 1
            if blank == 1 and kept:
                kept.append("")
            continue
        blank = 0
        kept.append(line)
    return "\n".join(kept).strip()


def _clean_news_title(title: str) -> str:
    if not title:
        return ""

    cleaned = title.strip()
    if cleaned.startswith("**") and cleaned.endswith("**"):
        cleaned = cleaned[2:-2].strip()
    elif cleaned.startswith("**"):
        cleaned = cleaned[2:].strip()
    elif cleaned.endswith("**"):
        cleaned = cleaned[:-2].strip()
    return cleaned


def _news_text_tokens(text: str) -> set[str]:
    if not text:
        return set()
    return {
        token
        for token in re.findall(r"[0-9A-Za-zА-Яа-яІіЇїЄєҐґ']+", text.lower())
        if len(token) >= 3
    }


def _news_text_similarity(left: str, right: str) -> float:
    left_tokens = _news_text_tokens(left)
    right_tokens = _news_text_tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    intersection = left_tokens & right_tokens
    union = left_tokens | right_tokens
    return len(intersection) / len(union)


def _are_redundant_news_paraphrases(primary: str, secondary: str) -> bool:
    if not primary or not secondary:
        return False
    if secondary in primary or primary in secondary:
        return True

    similarity = _news_text_similarity(primary, secondary)
    if similarity >= 0.45:
        return True

    longer, shorter = (primary, secondary) if len(primary) >= len(secondary) else (secondary, primary)
    if len(shorter) < len(longer) * 0.75 and similarity >= 0.2:
        return True
    return False


def _dedupe_news_text_candidates(candidates: List[str]) -> List[str]:
    unique: List[str] = []
    for candidate in candidates:
        normalized = candidate.strip()
        if not normalized:
            continue
        if any(_are_redundant_news_paraphrases(normalized, existing) for existing in unique):
            continue
        unique.append(normalized)
    return unique


_DATE_RANGE_TITLE_RE = re.compile(
    r"^\d{1,2}\.\d{1,2}\s*[–\-—]\s*\d{1,2}\.\d{1,2}\.\d{4}$"
)


def _is_date_range_title(title: str) -> bool:
    return bool(_DATE_RANGE_TITLE_RE.match((title or "").strip()))


def _get_brief_text(news_item: Dict) -> str:
    """ODB рекомендує brief; summary лишено лише для старих payload."""
    brief = _strip_html((news_item.get("brief") or "").strip())
    if brief:
        return brief
    return _strip_html(
        (news_item.get("summary_800") or news_item.get("summary") or "").strip()
    )


def _format_source_line(news_item: Dict) -> str:
    source = (news_item.get("source") or "").strip()
    url = (news_item.get("url") or "").strip()
    if not source:
        return ""
    if url:
        return f'<a href="{html.escape(url, quote=True)}">{html.escape(source)}</a>'
    return html.escape(source)


def build_news_message_text(news_item: Dict) -> str:
    """
    Збирає текст новини з полів ODB API.

    Актуальний формат (ODB partner API):
    title + brief + source (з посиланням url, якщо є).
    summary навмисно не використовується — дублює brief.
    """
    if not news_item:
        return ""

    title = _clean_news_title(news_item.get("ua_title") or news_item.get("title") or "")
    brief = _get_brief_text(news_item)
    # Source line goes into the approve confirmation, not the published post body.

    if _is_date_range_title(title) and brief:
        title = ""

    parts: List[str] = []
    if title:
        parts.append(f"<b>{html.escape(title)}</b>")
    if brief and brief != title:
        parts.append(html.escape(brief))
    elif not title and brief:
        parts.append(html.escape(brief))

    long_candidates = _collect_long_text_candidates(news_item)
    for candidate in long_candidates:
        if candidate and candidate not in parts:
            if not any(_are_redundant_news_paraphrases(existing, candidate) for existing in parts):
                parts.append(candidate)

    if parts:
        return "\n\n".join(parts)

    return title or brief or ""


def news_user_text_override(news_data: Dict) -> bool:
    """Користувач відредагував текст поста з новинного API — не збирати його заново."""
    if not news_data:
        return False
    raw_payload = news_data.get("news_api_data")
    if not raw_payload:
        return False
    try:
        parsed = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
    except (TypeError, ValueError, json.JSONDecodeError):
        return False
    return isinstance(parsed, dict) and bool(parsed.get("user_text_override"))


def resolve_news_message_text(news_data: Dict) -> str:
    """Повертає актуальний текст новини з news_api_data або message_text."""
    if not news_data:
        return ""

    if news_user_text_override(news_data):
        saved = (news_data.get("message_text") or "").strip()
        if saved:
            return saved

    raw_payload = news_data.get("news_api_data")
    if raw_payload:
        try:
            parsed = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
            if isinstance(parsed, dict) and (
                parsed.get("title")
                or parsed.get("ua_title")
                or parsed.get("brief")
                or parsed.get("summary")
            ):
                rebuilt = build_news_message_text(parsed)
                if rebuilt:
                    return rebuilt
        except (TypeError, ValueError, json.JSONDecodeError):
            logger.debug("Failed to rebuild news text from news_api_data")

    return (news_data.get("message_text") or "").strip()


def _collect_long_text_candidates(news_item: Dict) -> List[str]:
    candidates: List[str] = []
    for key in ("content", "description"):
        raw_value = news_item.get(key)
        if not raw_value or not isinstance(raw_value, str):
            continue
        cleaned = _strip_html(raw_value.strip())
        if cleaned:
            candidates.append(cleaned)
    return _dedupe_news_text_candidates(candidates)


def _normalize_news_item(item: Dict, source_geo: str) -> Dict:
    region = _normalize_region_key(item.get("region") or source_geo or "unknown")
    title = item.get("title", "")
    brief = item.get("brief") or ""
    image_url = get_news_image_url(item)
    source_url = item.get("url") or ""

    normalized = {
        **item,
        "id": item.get("id"),
        "uuid": item.get("id"),
        "title": title,
        "ua_title": title,
        "brief": brief,
        "summary_800": brief,
        "url": source_url,
        "source": item.get("source") or "",
        "media": item.get("media"),
        "title_is_raw": bool(item.get("title_is_raw")),
        "importance": item.get("importance"),
        "curated_at": item.get("curated_at"),
        "locale": region,
        "source_geo": region,
    }
    if image_url:
        normalized["image_url"] = image_url
    return normalized


async def _request_odb_news(
    client,
    params: Dict,
    max_retries: int,
) -> List[Dict]:
    retry_count = 0

    while retry_count < max_retries:
        try:
            async with _get_odb_api_semaphore():
                response = await client.get(
                    f"{ODB_NEWS_API_BASE_URL}/api/v1/news",
                    headers={"x-api-key": ODB_NEWS_API_KEY},
                    params=params,
                    timeout=ODB_NEWS_REQUEST_TIMEOUT,
                )

            if response.status_code == 200:
                payload = response.json()
                return payload.get("items") or []

            if response.status_code == 429:
                retry_count += 1
                retry_after = int(response.headers.get("Retry-After", 2 ** retry_count))
                if retry_count < max_retries:
                    logger.warning(
                        "ODB API rate limit, retry %s/%s in %ss",
                        retry_count,
                        max_retries,
                        retry_after,
                    )
                    await asyncio.sleep(retry_after)
                    continue
                logger.error("ODB API rate limit exceeded")
                await notify_http_api_error(
                    "ODB News API",
                    status_code=429,
                    detail=response.text[:400],
                    context="fetch news",
                )
                return []

            logger.error(
                "ODB API error %s: %s",
                response.status_code,
                response.text[:200],
            )
            await notify_http_api_error(
                "ODB News API",
                status_code=response.status_code,
                detail=response.text[:400],
                context="fetch news",
            )
            return []

        except Exception as e:
            retry_count += 1
            if retry_count < max_retries:
                wait_time = 2 ** retry_count
                logger.warning(
                    "ODB API request failed (%s), retry %s/%s in %ss",
                    e,
                    retry_count,
                    max_retries,
                    wait_time,
                )
                await asyncio.sleep(wait_time)
                continue
            logger.error("ODB API request failed: %s", e)
            await notify_service_unavailable(
                "ODB News API",
                str(e),
                context="network/request error",
            )
            return []

    return []


def _build_fetch_params(
    selected_regions: Set[str],
    limit: int,
    since: Optional[str],
    min_trust: Optional[int] = None,
) -> Dict:
    request_limit = min(max(limit, 1), 100)
    trust = int(min_trust) if min_trust is not None else int(ODB_NEWS_MIN_TRUST)
    # API відхиляє значення < 60 (HTTP 400)
    trust = max(60, trust)
    params = {"limit": request_limit, "min_trust": trust}
    if since:
        params["since"] = since
    if len(selected_regions) == 1:
        params["region"] = _region_to_api_param(next(iter(selected_regions)))
    return params


async def fetch_news_from_api(
    geos: List[str],
    limit: int = ODB_NEWS_FETCH_LIMIT,
    last_checked_at: Optional[str] = None,
    max_retries: int = 3,
) -> List[Dict]:
    if not ODB_NEWS_API_KEY:
        logger.error("ODB_NEWS_API_KEY is not configured")
        await notify_service_unavailable(
            "ODB News API",
            "ODB_NEWS_API_KEY не налаштований у .env",
            alert_key="odb_news_no_key",
        )
        return []

    selected_regions = set(normalize_selected_geos(geos))
    if not selected_regions:
        logger.warning("No ODB regions selected")
        return []

    since = _parse_since(last_checked_at)
    client = await get_http_client()
    raw_items: List[Dict] = []
    seen_raw_ids: Set[str] = set()

    if len(selected_regions) == 1:
        params = _build_fetch_params(selected_regions, limit, since)
        raw_items = await _request_odb_news(client, params, max_retries)
    else:
        # Окремий запит на регіон — стабільніше, ніж один «загальний» limit без region=
        per_region_limit = max(5, min(limit, 100 // max(len(selected_regions), 1)))
        for geo in sorted(selected_regions):
            params = _build_fetch_params({geo}, per_region_limit, since)
            batch = await _request_odb_news(client, params, max_retries)
            for item in batch or []:
                item_id = item.get("id")
                if item_id:
                    if item_id in seen_raw_ids:
                        continue
                    seen_raw_ids.add(item_id)
                raw_items.append(item)

    if not raw_items:
        logger.info("No news items returned from ODB API")
        return []

    all_news: List[Dict] = []
    seen_ids: Set[str] = set()

    for item in raw_items:
        region = _normalize_region_key(item.get("region"))
        if region not in selected_regions:
            continue

        item_id = item.get("id")
        if item_id:
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)

        all_news.append(_normalize_news_item(item, region))

    news_with_date = [n for n in all_news if n.get("published_at")]
    news_without_date = [n for n in all_news if not n.get("published_at")]
    news_with_date.sort(key=lambda x: x.get("published_at"), reverse=True)

    logger.info(
        "Fetched %s news items for regions: %s",
        len(all_news),
        ", ".join(sorted(selected_regions)),
    )
    return news_with_date + news_without_date


def format_news_for_content_plan(news_item: Dict, folder_id: int, user_id: int) -> Optional[Dict]:
    try:
        news_uuid = news_item.get("uuid") or news_item.get("id")
        if not news_uuid:
            logger.warning("News item has no ID")
            return None

        source_geo = news_item.get("locale") or news_item.get("source_geo", "unknown")

        donor_id = f"news_api_{source_geo}_{news_uuid}"
        donor_title = f"Новини API ({get_geo_name(source_geo)})"
        donor_link = news_item.get("url") or "https://t.me/"

        message_text = build_news_message_text(news_item)
        if not (message_text or "").strip():
            title = _clean_news_title(news_item.get("ua_title") or news_item.get("title") or "")
            if title:
                message_text = title
            else:
                logger.warning("Skipping news item %s: empty text", news_uuid)
                return None

        image_url = news_item.get("image_url") or get_news_image_url(news_item)
        media_type = "photo" if image_url else None
        media_file_id = image_url

        try:
            message_id = (
                int(news_uuid.replace("-", "")[:10], 16)
                if len(news_uuid.replace("-", "")) >= 10
                else hash(news_uuid) % (10**10)
            )
        except Exception:
            message_id = abs(hash(news_uuid)) % (10**10)

        return {
            "user_id": user_id,
            "folder_id": folder_id,
            "donor_id": donor_id,
            "donor_title": donor_title,
            "donor_link": donor_link,
            "message_id": message_id,
            "message_text": message_text,
            "message_entities": None,
            "media_type": media_type,
            "media_file_id": media_file_id,
            "media_group_id": None,
            "is_from_news_api": True,
            "news_api_data": json.dumps(news_item, ensure_ascii=False),
        }

    except Exception as e:
        logger.exception("Failed to format news item: %s", e)
        return None


def get_geo_flag(geo_code: str) -> str:
    return geo_flags.get(geo_code.lower(), "🌍")


def get_geo_name(geo_code: str) -> str:
    return geo_names.get(geo_code.lower(), geo_code.upper())


async def probe_odb_news_api_on_startup() -> bool:
    """
    Легка перевірка доступності ODB при старті бота (лог + алерт при збої).
    """
    if not ODB_NEWS_API_KEY:
        logger.warning("ODB News API: ключ ODB_NEWS_API_KEY не заданий — новини не надходитимуть")
        return False
    try:
        client = await get_http_client()
        params = {"limit": 1, "min_trust": max(60, int(ODB_NEWS_MIN_TRUST)), "region": "UA"}
        items = await _request_odb_news(client, params, max_retries=2)
        if items is not None:
            logger.info(
                "ODB News API OK (%s, probe returned %s item(s))",
                ODB_NEWS_API_BASE_URL,
                len(items),
            )
            return True
        logger.error("ODB News API probe: empty/unexpected response from %s", ODB_NEWS_API_BASE_URL)
        return False
    except Exception as e:
        logger.error("ODB News API probe failed: %s", e)
        await notify_service_unavailable(
            "ODB News API",
            f"Стартова перевірка не вдалась: {e}",
            context="startup probe",
            alert_key="odb_news_startup_probe",
        )
        return False
