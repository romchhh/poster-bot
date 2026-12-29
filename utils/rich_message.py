"""HTML для одного rich-повідомлення: медіа і довгий текст разом."""

from __future__ import annotations

import html as html_lib
import re

TELEGRAM_MEDIA_CAPTION_LIMIT = 1024
TELEGRAM_RICH_TEXT_LIMIT = 32768

_TAG_RE = re.compile(r"<[^>]+>")


def telegram_visible_text_length(html_or_text: str) -> int:
    """Довжина видимого тексту в UTF-16, як її рахує Telegram для caption."""
    raw = html_or_text or ""
    if "<" in raw and ">" in raw:
        raw = html_lib.unescape(_TAG_RE.sub("", raw))
    return len(raw.encode("utf-16-le")) // 2


def caption_needs_rich(html_or_text: str, *, has_media: bool) -> bool:
    if not has_media or not (html_or_text or "").strip():
        return False
    return telegram_visible_text_length(html_or_text) > TELEGRAM_MEDIA_CAPTION_LIMIT


def rich_paragraphs(body_html: str) -> str:
    """Текст одним блоком. Перенос рядка — <br/>, як у звичайному підписі."""
    text = (body_html or "").replace("\r\n", "\n").replace("\r", "\n")
    try:
        from utils.channel_caption_format import normalize_caption_html

        text = normalize_caption_html(text)
    except Exception:
        text = text.strip()
    if not text:
        return ""
    if telegram_visible_text_length(text) > TELEGRAM_RICH_TEXT_LIMIT:
        from utils.copy_utils.copy_mirror_bot_delivery import fit_telegram_html

        text = fit_telegram_html(text, TELEGRAM_RICH_TEXT_LIMIT)
    return f"<p>{text.replace(chr(10), '<br/>')}</p>"


def rich_media_tag(media_type: str, media_id: str, *, has_spoiler: bool = False) -> str:
    spoiler = (
        " tg-spoiler"
        if has_spoiler and media_type in ("photo", "video", "animation")
        else ""
    )
    if media_type == "document":
        return f'<tg-document src="tg://document?id={media_id}"></tg-document>'
    if media_type == "photo":
        return f'<img src="tg://photo?id={media_id}"{spoiler}/>'
    return f'<video src="tg://video?id={media_id}"{spoiler}></video>'


def build_rich_post_html(
    media_type: str,
    body_html: str,
    *,
    has_spoiler: bool = False,
    media_id: str = "m1",
) -> str:
    return rich_media_tag(media_type, media_id, has_spoiler=has_spoiler) + rich_paragraphs(
        body_html
    )


def build_rich_album_html(
    media_types: list[str],
    body_html: str,
    *,
    has_spoiler: bool = False,
) -> str:
    tags = [
        rich_media_tag(
            media_type,
            f"m{index}",
            has_spoiler=has_spoiler and index == 1,
        )
        for index, media_type in enumerate(media_types, start=1)
    ]
    return "<tg-collage>" + "".join(tags) + "</tg-collage>" + rich_paragraphs(body_html)
