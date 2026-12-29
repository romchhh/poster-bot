"""Дублікат постів із Telethon до чатів через Bot API з HTML із сутностями Telegram."""

from __future__ import annotations

import html as html_lib
import logging
import re
from html.parser import HTMLParser
from io import BytesIO

from aiogram import Bot
from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
    Message,
)
from utils.telegram_link_preview import LINK_PREVIEW_DISABLED

from telethon.extensions import html as tl_html
from telethon.tl.types import (
    ReplyInlineMarkup,
    DocumentAttributeFilename,
    DocumentAttributeVideo,
)

# Telethon <1.45: KeyboardButtonUrl; >=1.45: KeyboardInlineButton + InlineButtonTypeUrl
try:
    from telethon.tl.types import KeyboardButtonUrl as _KeyboardButtonUrl
except ImportError:  # pragma: no cover
    _KeyboardButtonUrl = None
try:
    from telethon.tl.types import InlineButtonTypeUrl as _InlineButtonTypeUrl
except ImportError:  # pragma: no cover
    _InlineButtonTypeUrl = None

logger = logging.getLogger(__name__)

TELEGRAM_CAPTION_HTML_MAX = 1024
TELEGRAM_MESSAGE_HTML_MAX = 4096
TELEGRAM_BOT_UPLOAD_LIMIT = 50 * 1024 * 1024
VIDEO_SEND_TIMEOUT = 180
TAG_RE = re.compile(r"<[^>]+>")
_OVERSIZE_VIDEO_NOTE = (
    "⚠️ Відео більше 50 МБ — Telegram Bot API не дозволяє його надіслати."
)
_DEST_FAIL_MARKERS = (
    "chat not found",
    "bot was kicked",
    "not enough rights",
    "need administrator",
    "chat_write_forbidden",
    "have no rights",
    "group chat was upgraded",
    "peer_id_invalid",
    "bot is not a member",
    "forbidden",
    "retry after",
    "unauthorized",
)
_CAPTION_FAIL_MARKERS = (
    "can't parse",
    "can’t parse",
    "parse entities",
    "caption is too long",
    "message is too long",
)


def utf16_len(s: str) -> int:
    """Telegram Bot API counts message/caption length in UTF-16 code units."""
    return len((s or "").encode("utf-16-le")) // 2


def plain_text_utf16_len(html: str) -> int:
    """Visible text length after stripping HTML tags (UTF-16), as Telegram parses entities."""
    return utf16_len(TAG_RE.sub("", html or ""))


class _TelegramOpenTagStack(HTMLParser):
    """Тільки парні теги Bot API HTML, які може експортувати telethon.extensions.html.unparse."""

    _PAIRED = frozenset(
        {
            "b",
            "strong",
            "em",
            "i",
            "u",
            "ins",
            "s",
            "strike",
            "del",
            "code",
            "pre",
            "a",
            "tg-emoji",
            "blockquote",
            "span",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:  # type: ignore[override]
        if tag not in self._PAIRED:
            return
        if tag == "span":
            d = dict(attrs)
            cls = d.get("class", "")
            if isinstance(cls, list):
                cls = " ".join(cls)
            if "tg-spoiler" not in str(cls):
                return
        self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:  # type: ignore[override]
        if tag not in self._PAIRED:
            return
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i] == tag:
                self.stack = self.stack[:i]
                return


def _suffix_close_stack(stack: list[str]) -> str:
    parts: list[str] = []
    for t in reversed(stack):
        parts.append(f"</{t}>")
    return "".join(parts)


def _strip_incomplete_trailing_markup(s: str) -> str:
    """Прибирає фрагмент з останнього «<», у якому ще немає «>» (обрив усередині тега)."""
    while True:
        last_lt = s.rfind("<")
        if last_lt < 0:
            return s
        tail = s[last_lt:]
        if ">" not in tail:
            s = s[:last_lt].rstrip()
            continue
        return s


def _stack_after_feed(fragment: str) -> list[str] | None:
    p = _TelegramOpenTagStack()
    try:
        p.feed(fragment)
        p.close()
    except Exception:
        logger.debug(
            "telegram html stack parse failed, fragment truncated or malformed"
        )
        return None
    return p.stack


def fit_telegram_html(html: str, limit: int) -> str:
    """Fit HTML under Telegram's *parsed* UTF-16 length limit without cutting mid-tag.

    Bot API measures caption/text after entity parsing in UTF-16 code units
    (emoji outside BMP count as 2). Raw ``len(html)`` is not enough.
    """
    if not html or not html.strip():
        return ""
    html = html.strip()

    def _ok(fixed: str) -> bool:
        return plain_text_utf16_len(fixed) <= limit

    fast_stack = _stack_after_feed(html)
    if fast_stack is not None:
        fixed = html + _suffix_close_stack(fast_stack)
        if _ok(fixed):
            return fixed

    best = ""
    lo, hi = 0, len(html)
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = _strip_incomplete_trailing_markup(html[:mid])
        stack = _stack_after_feed(cand)
        if stack is None:
            hi = mid - 1
            continue
        fixed = cand + _suffix_close_stack(stack)
        if _ok(fixed):
            best = fixed
            lo = mid + 1
        else:
            hi = mid - 1

    if best:
        return best

    # Last resort: escape plain and trim by UTF-16 code units.
    plain = TAG_RE.sub("", html)
    raw = plain.encode("utf-16-le")
    cut = raw[: max(0, limit) * 2]
    if len(cut) % 2:
        cut = cut[:-1]
    if len(cut) >= 2:
        unit = int.from_bytes(cut[-2:], "little")
        if 0xD800 <= unit <= 0xDBFF:
            cut = cut[:-2]
    return html_lib.escape(cut.decode("utf-16-le", errors="ignore"))


def caption_html(message) -> str:
    raw = getattr(message, "message", None) or getattr(message, "raw_text", None) or ""
    if not raw or not raw.strip():
        return ""
    ents = getattr(message, "entities", None)
    if not ents:
        return html_lib.escape(raw)
    try:
        return tl_html.unparse(raw, ents)
    except Exception:
        logger.exception("caption_html tl_html.unparse")
        return html_lib.escape(raw)


def _telethon_button_url(button) -> str | None:
    """URL з кнопки донора (сумісно з Telethon 1.43 і 1.45+)."""
    if _KeyboardButtonUrl is not None and isinstance(button, _KeyboardButtonUrl):
        return getattr(button, "url", None) or None
    btype = getattr(button, "type", None)
    if _InlineButtonTypeUrl is not None and isinstance(btype, _InlineButtonTypeUrl):
        return getattr(btype, "url", None) or None
    # duck-typing fallback
    url = getattr(button, "url", None)
    if url:
        return url
    return getattr(btype, "url", None) or None


def _telethon_button_style(button) -> tuple[str | None, str | None]:
    """Колір і преміум-іконка з кнопки донора (Telethon 1.43 і 1.45+)."""
    style_obj = getattr(button, "style", None)
    if style_obj is None:
        return None, None
    style = None
    if getattr(style_obj, "bg_danger", None):
        style = "danger"
    elif getattr(style_obj, "bg_success", None):
        style = "success"
    elif getattr(style_obj, "bg_primary", None):
        style = "primary"
    icon = getattr(style_obj, "icon", None)
    return style, str(icon) if icon else None


def donor_inline_rows(message) -> list[list[InlineKeyboardButton]] | None:
    rm = getattr(message, "reply_markup", None)
    if not rm or not isinstance(rm, ReplyInlineMarkup):
        return None
    rows: list[list[InlineKeyboardButton]] = []
    for row in rm.rows:
        lst: list[InlineKeyboardButton] = []
        for b in row.buttons:
            url = _telethon_button_url(b)
            if not url:
                continue
            style, icon_id = _telethon_button_style(b)
            kwargs = {
                "text": (getattr(b, "text", None) or "Посилання")[:64],
                "url": url,
            }
            if style:
                kwargs["style"] = style
            if icon_id:
                kwargs["icon_custom_emoji_id"] = icon_id
            lst.append(InlineKeyboardButton(**kwargs))
        if lst:
            rows.append(lst)
    return rows or None


async def download_bytes(client, message) -> tuple[bytes, str]:
    buf = BytesIO()
    media = getattr(message, "media", None)
    if media is None:
        return b"", "empty"
    await client.download_media(media, file=buf)
    name = "media.bin"
    if getattr(message, "document", None) and getattr(
        message.document, "attributes", None
    ):
        for a in message.document.attributes:
            if isinstance(a, DocumentAttributeFilename) and getattr(
                a, "file_name", None
            ):
                name = str(a.file_name)
                break
    return buf.getvalue(), name


def bot_media_filename(fn: str | None, default: str = "video.mp4") -> str:
    name = str(fn or default).strip() or default
    name = name.replace("/", "_").replace("\\", "_")
    return name[-64:] if len(name) > 64 else name


def video_upload_filename(fn: str | None) -> str:
    name = bot_media_filename(fn, "video.mp4")
    if not name.lower().endswith((".mp4", ".mov", ".m4v", ".mkv", ".webm")):
        return "video.mp4"
    return name


def telethon_is_video_note(message) -> bool:
    return bool(getattr(message, "video_note", None))


def telethon_is_plain_video(message) -> bool:
    return bool(getattr(message, "video", None)) and not telethon_is_video_note(message)


def telethon_video_meta(message) -> dict[str, int]:
    """Duration / width / height from Telethon DocumentAttributeVideo."""
    doc = getattr(message, "video_note", None) or getattr(message, "video", None)
    doc = doc or getattr(message, "document", None)
    meta: dict[str, int] = {}
    for attr in getattr(doc, "attributes", None) or []:
        if not isinstance(attr, DocumentAttributeVideo):
            continue
        duration = int(getattr(attr, "duration", 0) or 0)
        width = int(getattr(attr, "w", 0) or 0)
        height = int(getattr(attr, "h", 0) or 0)
        if duration > 0:
            meta["duration"] = duration
        if width > 0:
            meta["width"] = width
        if height > 0:
            meta["height"] = height
        break
    return meta


def _exc_text(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}".lower()


def _is_dest_or_caption_error(exc: BaseException) -> bool:
    if isinstance(
        exc,
        (TelegramForbiddenError, TelegramUnauthorizedError, TelegramRetryAfter),
    ):
        return True
    text = _exc_text(exc)
    return any(m in text for m in _DEST_FAIL_MARKERS) or any(
        m in text for m in _CAPTION_FAIL_MARKERS
    )


def _is_transient_network_error(exc: BaseException) -> bool:
    if _is_upload_too_large(exc):
        return False
    if isinstance(exc, TelegramNetworkError):
        return True
    return "timeout" in _exc_text(exc)


def _is_upload_too_large(exc: BaseException) -> bool:
    text = _exc_text(exc)
    return (
        "entitytoolarge" in text
        or "too large" in text
        or "too big" in text
        or "request entity too large" in text
    )


async def _send_oversize_video_notice(
    bot: Bot,
    chat_id: int,
    *,
    caption: str | None,
    parse_mode: str | None,
    reply_markup=None,
    send_kwargs: dict | None = None,
) -> Message:
    extra = dict(send_kwargs or {})
    extra.pop("has_spoiler", None)
    body = (caption or "").strip()
    text = f"{body}\n\n{_OVERSIZE_VIDEO_NOTE}" if body else _OVERSIZE_VIDEO_NOTE
    text = fit_telegram_html(text, TELEGRAM_MESSAGE_HTML_MAX)
    return await bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode=parse_mode if body else None,
        reply_markup=reply_markup,
        link_preview_options=LINK_PREVIEW_DISABLED,
        **extra,
    )


async def send_video_resilient(
    bot: Bot,
    chat_id: int,
    raw: bytes,
    filename: str | None,
    *,
    caption: str | None = None,
    parse_mode: str | None = None,
    reply_markup=None,
    source_message=None,
    send_kwargs: dict | None = None,
) -> Message:
    """Upload a Telethon video via Bot API with timeout, size guard and document fallback."""
    extra = dict(send_kwargs or {})
    size = len(raw or b"")
    fn = video_upload_filename(filename)
    if size <= 0:
        raise RuntimeError(f"mirror video download empty filename={fn}")
    if size > TELEGRAM_BOT_UPLOAD_LIMIT:
        logger.warning(
            "mirror video too large chat=%s size=%s filename=%s",
            chat_id,
            size,
            fn,
        )
        return await _send_oversize_video_notice(
            bot,
            chat_id,
            caption=caption,
            parse_mode=parse_mode,
            reply_markup=reply_markup,
            send_kwargs=extra,
        )

    meta = telethon_video_meta(source_message) if source_message is not None else {}
    video_kw = {
        "chat_id": chat_id,
        "video": BufferedInputFile(raw, filename=fn),
        "caption": caption if caption else None,
        "parse_mode": parse_mode if caption else None,
        "reply_markup": reply_markup,
        "supports_streaming": True,
        "request_timeout": VIDEO_SEND_TIMEOUT,
        **meta,
        **extra,
    }
    try:
        return await bot.send_video(**video_kw)
    except Exception as exc:
        if _is_dest_or_caption_error(exc) or _is_transient_network_error(exc):
            raise
        if _is_upload_too_large(exc):
            logger.warning(
                "mirror send_video too large chat=%s size=%s filename=%s err=%s",
                chat_id,
                size,
                fn,
                exc,
            )
            return await _send_oversize_video_notice(
                bot,
                chat_id,
                caption=caption,
                parse_mode=parse_mode,
                reply_markup=reply_markup,
                send_kwargs=extra,
            )
        logger.warning(
            "mirror send_video failed chat=%s size=%s filename=%s err=%s; fallback document",
            chat_id,
            size,
            fn,
            exc,
        )
        doc_kw = dict(extra)
        try:
            return await bot.send_document(
                chat_id=chat_id,
                document=BufferedInputFile(raw, filename=fn),
                caption=caption if caption else None,
                parse_mode=parse_mode if caption else None,
                reply_markup=reply_markup,
                request_timeout=VIDEO_SEND_TIMEOUT,
                **doc_kw,
            )
        except Exception as doc_exc:
            if _is_upload_too_large(doc_exc):
                return await _send_oversize_video_notice(
                    bot,
                    chat_id,
                    caption=caption,
                    parse_mode=parse_mode,
                    reply_markup=reply_markup,
                    send_kwargs=extra,
                )
            raise


async def send_video_note_resilient(
    bot: Bot,
    chat_id: int,
    raw: bytes,
    *,
    reply_markup=None,
    source_message=None,
    send_kwargs: dict | None = None,
) -> Message:
    extra = dict(send_kwargs or {})
    extra.pop("has_spoiler", None)
    size = len(raw or b"")
    if size <= 0:
        raise RuntimeError("mirror video_note download empty")
    if size > TELEGRAM_BOT_UPLOAD_LIMIT:
        return await _send_oversize_video_notice(
            bot,
            chat_id,
            caption=None,
            parse_mode=None,
            reply_markup=reply_markup,
            send_kwargs=extra,
        )
    meta = telethon_video_meta(source_message) if source_message is not None else {}
    note_kw = {
        "chat_id": chat_id,
        "video_note": BufferedInputFile(raw, filename="videonote.mp4"),
        "reply_markup": reply_markup,
        "request_timeout": VIDEO_SEND_TIMEOUT,
        **extra,
    }
    if meta.get("duration"):
        note_kw["duration"] = meta["duration"]
    length = meta.get("width") or meta.get("height")
    if length:
        note_kw["length"] = length
    try:
        return await bot.send_video_note(**note_kw)
    except Exception as exc:
        if _is_dest_or_caption_error(exc) or _is_transient_network_error(exc):
            raise
        logger.warning(
            "mirror send_video_note failed chat=%s size=%s err=%s; fallback video",
            chat_id,
            size,
            exc,
        )
        return await send_video_resilient(
            bot,
            chat_id,
            raw,
            "videonote.mp4",
            reply_markup=reply_markup,
            source_message=source_message,
            send_kwargs=extra,
        )


class MirrorBotDelivery:
    """Telethon message → Bot API re-upload into a destination chat."""

    def __init__(self, bot: Bot, client) -> None:
        self.bot = bot
        self.client = client

    async def deliver(
        self,
        *,
        dest_chat_id: int,
        messages: list,
        extra_markup: InlineKeyboardMarkup | None = None,
        attach_markup_to_media: bool = True,
        has_spoiler: bool | None = None,
        first_caption_html: str | None = None,
        wm_owner_id: int | None = None,
        wm_channel_id: int | None = None,
        wm_extras: dict | None = None,
    ) -> list[Message]:
        """Дублює telethon-пости в чат. Повертає надіслані повідомлення Bot API.

        Для медіагрупи inline-кнопки завжди окремим повідомленням після групи.
        Для одного медіа: за attach_markup_to_media=False кнопки лише в окремому повідомленні.
        """
        from utils.media_meta import message_has_media_spoiler, spoiler_send_kwargs

        msgs = sorted(messages, key=lambda x: getattr(x, "id", 0))
        sent: list[Message] = []

        inline_on_media = (
            extra_markup
            if (extra_markup is not None and attach_markup_to_media and len(msgs) == 1)
            else None
        )
        trailing_markup = (
            extra_markup
            if extra_markup is not None
            and (not attach_markup_to_media or len(msgs) > 1)
            else None
        )

        album_visual = (
            len(msgs) > 1
            and all(
                getattr(x, "photo", None) or telethon_is_plain_video(x) for x in msgs
            )
        )

        def _spoiler_for(m, media_type: str) -> dict:
            flag = (
                bool(has_spoiler)
                if has_spoiler is not None
                else message_has_media_spoiler(m)
            )
            return spoiler_send_kwargs(media_type, flag)

        def _caption_for(m, *, is_first: bool) -> str:
            if is_first and first_caption_html is not None:
                return (first_caption_html or "").strip()
            raw = caption_html(m).strip()
            if not raw or wm_owner_id is None or wm_channel_id is None:
                return raw
            from services.posts.delivery import strip_copy_blacklist_html

            extras = wm_extras or {}
            return strip_copy_blacklist_html(
                int(wm_owner_id),
                int(wm_channel_id),
                raw,
                scope_type=extras.get("_blacklist_scope_type"),
                scope_id=extras.get("_blacklist_scope_id"),
                donor_channel_id=extras.get("_donor_channel_id")
                or extras.get("donor_channel_id"),
            )

        async def _wm_photo(raw: bytes) -> bytes:
            if wm_owner_id is None or wm_channel_id is None or not raw:
                return raw
            from utils.copy_utils.mirror_publish_delivery import (
                mirror_try_watermark_photo_bytes,
            )

            out = await mirror_try_watermark_photo_bytes(
                int(wm_owner_id), int(wm_channel_id), raw, extras=wm_extras
            )
            return out or raw

        async def _wm_video(raw: bytes) -> bytes:
            if wm_owner_id is None or wm_channel_id is None or not raw:
                return raw
            from utils.copy_utils.mirror_publish_delivery import (
                mirror_try_watermark_video_bytes,
            )

            out = await mirror_try_watermark_video_bytes(
                int(wm_owner_id), int(wm_channel_id), raw, extras=wm_extras
            )
            return out or raw

        async def _send_actions_bar() -> None:
            if trailing_markup:
                bar = await self.bot.send_message(
                    chat_id=dest_chat_id,
                    text="Дії для поста вище:",
                    reply_markup=extra_markup,
                )
                sent.append(bar)

        def _album_first_caption() -> str:
            """Перший caption + підписи з інших кадрів (plain), без дубля в медіагрупі."""
            import html as html_lib

            first = _caption_for(msgs[0], is_first=True)
            extras_plain: list[str] = []
            for m in msgs[1:]:
                if not (getattr(m, "message", "") or getattr(m, "raw_text", "")):
                    continue
                extra = _caption_for(m, is_first=False)
                if not extra:
                    continue
                # plain, щоб не ламати HTML першого caption
                plain = TAG_RE.sub(" ", extra)
                plain = html_lib.unescape(plain)
                plain = " ".join(plain.split()).strip()
                if plain:
                    extras_plain.append(plain)
            if not extras_plain:
                return first
            joined = "\n\n".join(html_lib.escape(p) for p in extras_plain)
            if first.strip():
                return f"{first}\n\n{joined}"
            return joined

        if album_visual:
            from utils.rich_message import caption_needs_rich
            from utils.telegram_rich_send import buffered_item, send_rich_media_post

            album_cap = _album_first_caption()
            rich_items = []
            media_items = []
            album_ok = True
            for i, m in enumerate(msgs):
                is_photo = bool(getattr(m, "photo", None))
                raw, fn = await download_bytes(self.client, m)
                if is_photo:
                    raw = await _wm_photo(raw)
                    filename = f"photo{i}.jpg"
                    media_type = "photo"
                else:
                    raw = await _wm_video(raw)
                    filename = video_upload_filename(fn) or f"video{i}.mp4"
                    media_type = "video"
                if not raw or (media_type == "video" and len(raw) > TELEGRAM_BOT_UPLOAD_LIMIT):
                    album_ok = False
                    break
                spoiler = bool(_spoiler_for(m, media_type))
                rich_items.append(
                    buffered_item(media_type, raw, filename, has_spoiler=spoiler)
                )
                inp = BufferedInputFile(raw, filename=filename)
                if media_type == "photo":
                    media_items.append(("photo", inp, _spoiler_for(m, "photo"), {}))
                else:
                    media_items.append(
                        (
                            "video",
                            inp,
                            _spoiler_for(m, "video"),
                            telethon_video_meta(m),
                        )
                    )
            if album_ok and caption_needs_rich(album_cap, has_media=True):
                rich = await send_rich_media_post(
                    self.bot,
                    int(dest_chat_id),
                    text_html=album_cap,
                    items=rich_items,
                )
                if rich is not None:
                    sent.append(rich)
                    await _send_actions_bar()
                    return sent
            if album_ok:
                imgs = []
                for i, (media_type, inp, spoiler_kw, meta) in enumerate(media_items):
                    caption_kw = {}
                    if i == 0 and album_cap:
                        caption_kw = {
                            "caption": fit_telegram_html(
                                album_cap, TELEGRAM_CAPTION_HTML_MAX
                            ),
                            "parse_mode": "HTML",
                        }
                    if media_type == "photo":
                        imgs.append(
                            InputMediaPhoto(media=inp, **caption_kw, **spoiler_kw)
                        )
                    else:
                        imgs.append(
                            InputMediaVideo(
                                media=inp,
                                supports_streaming=True,
                                **meta,
                                **caption_kw,
                                **spoiler_kw,
                            )
                        )
                try:
                    grp = await self.bot.send_media_group(
                        chat_id=dest_chat_id,
                        media=imgs,
                        request_timeout=VIDEO_SEND_TIMEOUT,
                    )
                    sent.extend(grp if isinstance(grp, list) else [grp])
                    await _send_actions_bar()
                    return sent
                except Exception as album_exc:
                    if _is_dest_or_caption_error(album_exc) or (
                        _is_transient_network_error(album_exc)
                    ):
                        raise
                    logger.warning(
                        "mirror album send_media_group failed dest=%s; sequential fallback",
                        dest_chat_id,
                        exc_info=True,
                    )
            for i, m in enumerate(msgs):
                tail = i == len(msgs) - 1
                sub = await self.deliver(
                    dest_chat_id=dest_chat_id,
                    messages=[m],
                    extra_markup=extra_markup if tail else None,
                    attach_markup_to_media=attach_markup_to_media if tail else True,
                    has_spoiler=has_spoiler,
                    first_caption_html=album_cap if i == 0 else None,
                    wm_owner_id=wm_owner_id,
                    wm_channel_id=wm_channel_id,
                    wm_extras=wm_extras,
                )
                sent.extend(sub)
            return sent

        album_docs = (
            len(msgs) > 1
            and all(
                getattr(x, "document", None)
                and not getattr(x, "photo", None)
                and not telethon_is_plain_video(x)
                and not getattr(x, "animation", None)
                for x in msgs
            )
        )
        if album_docs:
            from utils.telegram_rich_send import buffered_item, send_rich_if_caption_long

            album_cap = _album_first_caption()
            rich_items = []
            docs = []
            album_ok = True
            for i, m in enumerate(msgs):
                raw, fn = await download_bytes(self.client, m)
                if not raw:
                    album_ok = False
                    break
                filename = (fn or f"file{i}.bin")[-64:]
                rich_items.append(buffered_item("document", raw, filename))
                docs.append((BufferedInputFile(raw, filename=filename), filename))
            if album_ok:
                rich = await send_rich_if_caption_long(
                    self.bot,
                    int(dest_chat_id),
                    text_html=album_cap,
                    items=rich_items,
                )
                if rich is not None:
                    sent.append(rich)
                    await _send_actions_bar()
                    return sent
                media = []
                for i, (inp, _filename) in enumerate(docs):
                    caption_kw = {}
                    if i == 0 and album_cap:
                        caption_kw = {
                            "caption": fit_telegram_html(
                                album_cap, TELEGRAM_CAPTION_HTML_MAX
                            ),
                            "parse_mode": "HTML",
                        }
                    media.append(InputMediaDocument(media=inp, **caption_kw))
                try:
                    grp = await self.bot.send_media_group(
                        chat_id=dest_chat_id,
                        media=media,
                    )
                    sent.extend(grp if isinstance(grp, list) else [grp])
                    await _send_actions_bar()
                    return sent
                except Exception as album_exc:
                    if _is_dest_or_caption_error(album_exc) or (
                        _is_transient_network_error(album_exc)
                    ):
                        raise
                    logger.warning(
                        "mirror document album failed dest=%s; sequential fallback",
                        dest_chat_id,
                        exc_info=True,
                    )

        if len(msgs) > 1:
            for i, m in enumerate(msgs):
                tail = i == len(msgs) - 1
                sub = await self.deliver(
                    dest_chat_id=dest_chat_id,
                    messages=[m],
                    extra_markup=extra_markup if tail else None,
                    attach_markup_to_media=attach_markup_to_media if tail else True,
                    has_spoiler=has_spoiler,
                    first_caption_html=first_caption_html if i == 0 else None,
                    wm_owner_id=wm_owner_id,
                    wm_channel_id=wm_channel_id,
                    wm_extras=wm_extras,
                )
                sent.extend(sub)
            return sent

        m = msgs[0]
        cap = _caption_for(m, is_first=True)
        cap_photo = fit_telegram_html(cap, TELEGRAM_CAPTION_HTML_MAX) if cap else ""
        cap_text = fit_telegram_html(cap, TELEGRAM_MESSAGE_HTML_MAX) if cap else ""

        msg_out: Message | None = None

        if getattr(m, "photo", None):
            raw, _ = await download_bytes(self.client, m)
            raw = await _wm_photo(raw)
            from utils.telegram_rich_send import buffered_item, send_rich_if_caption_long

            rich = await send_rich_if_caption_long(
                self.bot,
                int(dest_chat_id),
                text_html=cap,
                items=[
                    buffered_item(
                        "photo",
                        raw,
                        "photo.jpg",
                        has_spoiler=bool(_spoiler_for(m, "photo")),
                    )
                ],
                reply_markup=inline_on_media if len(msgs) == 1 else None,
            )
            if rich is not None:
                sent.append(rich)
                await _send_actions_bar()
                return sent
            msg_out = await self.bot.send_photo(
                chat_id=dest_chat_id,
                photo=BufferedInputFile(raw, filename="photo.jpg"),
                caption=cap_photo if cap_photo else None,
                parse_mode="HTML" if cap_photo else None,
                reply_markup=inline_on_media if len(msgs) == 1 else None,
                **_spoiler_for(m, "photo"),
            )
            sent.append(msg_out)
            await _send_actions_bar()
            return sent

        if telethon_is_video_note(m):
            raw, fn = await download_bytes(self.client, m)
            msg_out = await send_video_note_resilient(
                self.bot,
                dest_chat_id,
                raw,
                reply_markup=inline_on_media,
                source_message=m,
            )
            sent.append(msg_out)
            if cap_text:
                txt = await self.bot.send_message(
                    chat_id=dest_chat_id,
                    text=cap_text,
                    parse_mode="HTML",
                    link_preview_options=LINK_PREVIEW_DISABLED,
                )
                sent.append(txt)
            await _send_actions_bar()
            return sent

        if telethon_is_plain_video(m):
            raw, fn = await download_bytes(self.client, m)
            raw = await _wm_video(raw)
            from utils.telegram_rich_send import buffered_item, send_rich_if_caption_long

            rich = await send_rich_if_caption_long(
                self.bot,
                int(dest_chat_id),
                text_html=cap,
                items=[
                    buffered_item(
                        "video",
                        raw,
                        video_upload_filename(fn) or "video.mp4",
                        has_spoiler=bool(_spoiler_for(m, "video")),
                    )
                ],
                reply_markup=inline_on_media,
            )
            if rich is not None:
                sent.append(rich)
                await _send_actions_bar()
                return sent
            msg_out = await send_video_resilient(
                self.bot,
                dest_chat_id,
                raw,
                fn,
                caption=cap_photo if cap_photo else None,
                parse_mode="HTML" if cap_photo else None,
                reply_markup=inline_on_media,
                source_message=m,
                send_kwargs=_spoiler_for(m, "video"),
            )
            sent.append(msg_out)
            await _send_actions_bar()
            return sent

        if getattr(m, "document", None):
            raw, fn = await download_bytes(self.client, m)
            from utils.telegram_rich_send import buffered_item, send_rich_if_caption_long

            rich = await send_rich_if_caption_long(
                self.bot,
                int(dest_chat_id),
                text_html=cap,
                items=[
                    buffered_item("document", raw, fn[-64:] or "file.bin")
                ],
                reply_markup=inline_on_media,
            )
            if rich is not None:
                sent.append(rich)
                await _send_actions_bar()
                return sent
            msg_out = await self.bot.send_document(
                chat_id=dest_chat_id,
                document=BufferedInputFile(raw, filename=fn[-64:] or "file.bin"),
                caption=cap_photo if cap_photo else None,
                parse_mode="HTML" if cap_photo else None,
                reply_markup=inline_on_media,
            )
            sent.append(msg_out)
            await _send_actions_bar()
            return sent

        if getattr(m, "animation", None):
            raw, fn = await download_bytes(self.client, m)
            raw = await _wm_video(raw)
            from utils.telegram_rich_send import buffered_item, send_rich_if_caption_long

            rich = await send_rich_if_caption_long(
                self.bot,
                int(dest_chat_id),
                text_html=cap,
                items=[
                    buffered_item(
                        "animation",
                        raw,
                        fn[-64:] or "anim.mp4",
                        has_spoiler=bool(_spoiler_for(m, "animation")),
                    )
                ],
                reply_markup=inline_on_media,
            )
            if rich is not None:
                sent.append(rich)
                await _send_actions_bar()
                return sent
            msg_out = await self.bot.send_animation(
                chat_id=dest_chat_id,
                animation=BufferedInputFile(raw, filename=fn[-64:] or "anim.mp4"),
                caption=cap_photo if cap_photo else None,
                parse_mode="HTML" if cap_photo else None,
                reply_markup=inline_on_media,
                **_spoiler_for(m, "animation"),
            )
            sent.append(msg_out)
            await _send_actions_bar()
            return sent

        if getattr(m, "audio", None):
            raw, fn = await download_bytes(self.client, m)
            msg_out = await self.bot.send_audio(
                chat_id=dest_chat_id,
                audio=BufferedInputFile(raw, filename=fn[-64:] or "audio.mp3"),
                caption=cap_photo if cap_photo else None,
                parse_mode="HTML" if cap_photo else None,
                reply_markup=inline_on_media,
            )
            sent.append(msg_out)
            await _send_actions_bar()
            return sent

        if getattr(m, "voice", None):
            raw, fn = await download_bytes(self.client, m)
            msg_out = await self.bot.send_voice(
                chat_id=dest_chat_id,
                voice=BufferedInputFile(raw, filename="voice.ogg"),
                caption=cap_photo if cap_photo else None,
                parse_mode="HTML" if cap_photo else None,
                reply_markup=inline_on_media,
            )
            sent.append(msg_out)
            await _send_actions_bar()
            return sent

        if getattr(m, "sticker", None):
            raw, fn = await download_bytes(self.client, m)
            ext = ".webp"
            try:
                msg_out = await self.bot.send_sticker(
                    chat_id=dest_chat_id,
                    sticker=BufferedInputFile(raw, filename=f"sticker{ext}"),
                    reply_markup=inline_on_media,
                )
            except Exception:
                msg_out = await self.bot.send_document(
                    chat_id=dest_chat_id,
                    document=BufferedInputFile(raw, filename=f"sticker{ext}"),
                    reply_markup=inline_on_media,
                )
            sent.append(msg_out)
            await _send_actions_bar()
            return sent

        if cap_text:
            msg_out = await self.bot.send_message(
                chat_id=dest_chat_id,
                text=cap_text,
                parse_mode="HTML",
                reply_markup=inline_on_media,
                link_preview_options=LINK_PREVIEW_DISABLED,
            )
            sent.append(msg_out)
            await _send_actions_bar()
            return sent

        return sent


async def deliver_messages_to_chat(
    bot: Bot,
    client,
    *,
    dest_chat_id: int,
    messages: list,
    extra_markup: InlineKeyboardMarkup | None = None,
    attach_markup_to_media: bool = True,
) -> list[Message]:
    return await MirrorBotDelivery(bot, client).deliver(
        dest_chat_id=dest_chat_id,
        messages=messages,
        extra_markup=extra_markup,
        attach_markup_to_media=attach_markup_to_media,
    )


def donor_markup_only(message) -> InlineKeyboardMarkup | None:
    rows = donor_inline_rows(message)
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)
