"""Витягування постів з JSON, який віддає веб-версія Threads.

Замість CSS-селекторів (вони постійно міняються) рекурсивно обходимо весь JSON
і шукаємо об'єкти, схожі на пост. Якщо Meta змінить поля — правити тільки тут.
"""
import json
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

from .models import Author, Media, Post

SCRIPT_RE = re.compile(
    r'<script[^>]*type="application/json"[^>]*>(.*?)</script>', re.DOTALL)


def json_blobs_from_html(html: str):
    for raw in SCRIPT_RE.findall(html):
        if '"caption"' not in raw and '"text_post_app_info"' not in raw:
            continue
        try:
            yield json.loads(raw)
        except json.JSONDecodeError:
            continue


def json_blobs_from_response(body: str):
    """GraphQL-відповідь: один JSON або кілька, по одному на рядок."""
    body = body.removeprefix("for (;;);")
    try:
        yield json.loads(body)
        return
    except json.JSONDecodeError:
        pass
    for line in body.splitlines():
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def _is_post(node: dict) -> bool:
    user = node.get("user")
    return (bool(node.get("pk") or node.get("id"))
            and bool(node.get("code"))
            and isinstance(user, dict) and bool(user.get("username"))
            and ("caption" in node or "text_post_app_info" in node))


def walk_posts(node):
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if _is_post(cur):
                yield cur          # вкладені цитати/репости не вважаємо результатами
                continue
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))


def _best_image(item: dict, kind: str) -> Media | None:
    candidates = (item.get("image_versions2") or {}).get("candidates") or []
    candidates = [c for c in candidates if c.get("url")]
    if not candidates:
        return None
    best = max(candidates, key=lambda c: (c.get("width") or 0) * (c.get("height") or 0))
    return Media(best["url"], kind, best.get("width"), best.get("height"))


def _media(post: dict) -> list[Media]:
    items = post.get("carousel_media") or [post]
    result = []
    for item in items:
        kind = "video_thumbnail" if item.get("video_versions") else "image"
        media = _best_image(item, kind)
        if media:
            result.append(media)
    return result


def _unwrap_link(url: str | None) -> str | None:
    """l.threads.com/?u=<справжній url> -> справжній url."""
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.netloc in ("l.threads.com", "l.threads.net"):
        return parse_qs(parsed.query).get("u", [url])[0]
    return url


def parse_post(node: dict, query: str | None = None) -> Post:
    user = node["user"]
    info = node.get("text_post_app_info") or {}

    text = (node.get("caption") or {}).get("text") or ""
    if not text:
        fragments = (info.get("text_fragments") or {}).get("fragments") or []
        text = "".join(f.get("plaintext") or "" for f in fragments)

    media = _media(node)
    link = info.get("link_preview_attachment") or {}
    if link.get("image_url"):
        media.append(Media(link["image_url"], "link_preview"))

    taken = node.get("taken_at")
    username, code = user["username"], node["code"]
    return Post(
        id=str(node.get("pk") or node.get("id")).split("_")[0],
        code=code,
        url=f"https://www.threads.com/@{username}/post/{code}",
        text=text,
        author=Author(
            username=username,
            id=str(user.get("pk") or user.get("id") or "") or None,
            full_name=user.get("full_name"),
            is_verified=bool(user.get("is_verified")),
            avatar_url=user.get("profile_pic_url"),
        ),
        published_at=datetime.fromtimestamp(taken, tz=timezone.utc) if taken else None,
        media=media,
        likes=node.get("like_count") or 0,
        replies=info.get("direct_reply_count") or 0,
        reposts=info.get("repost_count") or 0,
        quotes=info.get("quote_count") or 0,
        link_url=_unwrap_link(link.get("url")),
        link_title=link.get("title"),
        is_reply=bool(info.get("is_reply")),
        query=query,
    )


def extract_posts(blob, query: str | None = None) -> list[Post]:
    return [parse_post(n, query) for n in walk_posts(blob)]
