"""ElfDuck-style referral share: Mini App shareMessage + prepared inline photo."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from urllib.parse import parse_qsl, quote

from aiohttp import web
from aiogram.methods import SavePreparedInlineMessage
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultPhoto,
)

from texts.messages.referral import (
    INVITE_SHARE_BUTTON,
    invite_share_caption,
    invite_share_plain,
)
from utils.referral_share import referral_share_image_path

logger = logging.getLogger(__name__)


def referral_share_web_path() -> str:
    """Під існуючим nginx proxy webhook-шляху (без окремого location)."""
    from utils.alerts_webhook import alerts_webhook_path

    return f"{alerts_webhook_path()}/share"


def referral_share_web_url() -> str:
    from utils.alerts_webhook import public_base_url

    return f"{public_base_url()}{referral_share_web_path()}"


def referral_share_photo_url() -> str:
    return f"{referral_share_web_url()}.jpg"


def validate_webapp_init_data(init_data: str, bot_token: str, *, max_age: int = 86400) -> dict | None:
    """Перевіряє Telegram WebApp initData; повертає user dict або None."""
    if not init_data or not bot_token:
        return None
    try:
        parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None
    received_hash = parsed.pop("hash", None)
    if not received_hash:
        return None
    data_check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        return None
    try:
        auth_date = int(parsed.get("auth_date") or 0)
    except ValueError:
        return None
    if auth_date and max_age > 0 and abs(time.time() - auth_date) > max_age:
        return None
    raw_user = parsed.get("user")
    if not raw_user:
        return None
    try:
        user = json.loads(raw_user)
    except json.JSONDecodeError:
        return None
    if not isinstance(user, dict) or not user.get("id"):
        return None
    return user


def build_share_url_fallback(deep_link: str) -> str:
    text = invite_share_plain()
    return (
        "https://t.me/share/url"
        f"?url={quote(deep_link, safe='')}"
        f"&text={quote(text, safe='')}"
    )


def _mini_app_html() -> str:
    prepare_path = referral_share_web_path() + "/prepare"
    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1"/>
  <title>SkyPost — Поділитися</title>
  <script src="https://telegram.org/js/telegram-web-app.js"></script>
  <style>
    :root {{ color-scheme: light dark; }}
    body {{
      margin: 0; min-height: 100vh; display: flex; flex-direction: column;
      align-items: center; justify-content: center; gap: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--tg-theme-bg-color, #0f1115);
      color: var(--tg-theme-text-color, #f2f4f8);
      padding: 24px; box-sizing: border-box; text-align: center;
    }}
    h1 {{ font-size: 1.25rem; margin: 0; font-weight: 700; }}
    p {{ margin: 0; opacity: .75; font-size: .95rem; line-height: 1.4; max-width: 22rem; }}
    button {{
      appearance: none; border: 0; border-radius: 12px; padding: 14px 22px;
      font-size: 1rem; font-weight: 650; cursor: pointer;
      background: var(--tg-theme-button-color, #2aabee);
      color: var(--tg-theme-button-text-color, #fff);
      min-width: 220px;
    }}
    button:disabled {{ opacity: .55; cursor: default; }}
    .err {{ color: #ff8e8e; font-size: .9rem; min-height: 1.2em; }}
  </style>
</head>
<body>
  <h1>Поділитися</h1>
  <p>Надішліть запрошення з фото друзям — як у Telegram share.</p>
  <button id="btn" type="button">Поділитися</button>
  <div class="err" id="err"></div>
  <script>
    const tg = window.Telegram && window.Telegram.WebApp;
    const btn = document.getElementById("btn");
    const err = document.getElementById("err");
    if (tg) {{ tg.ready(); try {{ tg.expand(); }} catch (_) {{}} }}

    async function inviteFriend() {{
      if (!tg) {{
        err.textContent = "Відкрийте сторінку з Telegram.";
        return;
      }}
      btn.disabled = true;
      err.textContent = "";
      try {{
        const res = await fetch({json.dumps(prepare_path)}, {{
          method: "POST",
          headers: {{ "Content-Type": "application/json" }},
          body: JSON.stringify({{ initData: tg.initData || "" }}),
        }});
        const data = await res.json().catch(() => ({{}}));
        if (data && data.ok && data.id && typeof tg.shareMessage === "function") {{
          tg.shareMessage(data.id, function () {{
            btn.disabled = false;
          }});
          setTimeout(function () {{ btn.disabled = false; }}, 1200);
          return;
        }}
        const shareUrl = data && data.shareUrl;
        if (shareUrl) {{
          if (typeof tg.openTelegramLink === "function") tg.openTelegramLink(shareUrl);
          else window.open(shareUrl, "_blank");
          btn.disabled = false;
          return;
        }}
        err.textContent = (data && data.error) || "Не вдалося підготувати повідомлення";
        btn.disabled = false;
      }} catch (e) {{
        err.textContent = "Помилка мережі";
        btn.disabled = false;
      }}
    }}

    btn.addEventListener("click", inviteFriend);
    // Один тап у боті → одразу нативний share (як ElfDuck)
    inviteFriend();
  </script>
</body>
</html>"""


async def handle_referral_share_page(request: web.Request) -> web.Response:
    return web.Response(
        text=_mini_app_html(),
        content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "no-store"},
    )


async def handle_referral_share_photo(request: web.Request) -> web.Response:
    path = referral_share_image_path()
    if not path:
        return web.Response(status=404, text="photo missing")
    return web.FileResponse(
        path,
        headers={"Cache-Control": "public, max-age=86400"},
    )


async def handle_referral_share_prepare(request: web.Request) -> web.Response:
    from app.config import get_settings
    from app import runtime

    try:
        body = await request.json()
    except Exception:
        body = {}
    init_data = str((body or {}).get("initData") or "")
    settings = get_settings()
    user = validate_webapp_init_data(init_data, settings.token)
    if not user:
        return web.json_response(
            {"ok": False, "error": "INVALID_INIT_DATA"},
            status=401,
        )

    bot = runtime.bot
    if bot is None:
        return web.json_response({"ok": False, "error": "BOT_UNAVAILABLE"}, status=503)

    user_id = int(user["id"])
    me = await bot.get_me()
    username = me.username or ""
    if not username:
        return web.json_response({"ok": False, "error": "BOT_USERNAME_MISSING"}, status=500)

    deep_link = f"https://t.me/{username}?start=ref_{user_id}"
    share_url = build_share_url_fallback(deep_link)
    photo_url = referral_share_photo_url()
    caption = invite_share_caption()
    result_id = hashlib.sha256(f"{user_id}|{deep_link}|ua".encode()).hexdigest()[:32]
    markup = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=INVITE_SHARE_BUTTON, url=deep_link)]]
    )
    result = InlineQueryResultPhoto(
        id=result_id,
        photo_url=photo_url,
        thumbnail_url=photo_url,
        caption=caption,
        parse_mode="HTML",
        reply_markup=markup,
    )

    try:
        prepared = await bot(
            SavePreparedInlineMessage(
                user_id=user_id,
                result=result,
                allow_user_chats=True,
                allow_group_chats=True,
                allow_channel_chats=True,
                allow_bot_chats=True,
            )
        )
        prepared_id = getattr(prepared, "id", None)
        if prepared_id:
            return web.json_response(
                {
                    "ok": True,
                    "id": prepared_id,
                    "shareUrl": share_url,
                    "deepLink": deep_link,
                }
            )
        logger.warning("savePreparedInlineMessage empty id for user %s", user_id)
    except Exception as e:
        logger.warning("savePreparedInlineMessage URL photo failed for %s: %s", user_id, e)

    # Fallback: cached file_id (якщо публічний URL фото недоступний для Telegram)
    try:
        from aiogram.types import InlineQueryResultCachedPhoto

        from utils.referral_share import get_referral_photo_file_id

        file_id = await get_referral_photo_file_id(bot)
        if file_id:
            cached = InlineQueryResultCachedPhoto(
                id=result_id,
                photo_file_id=file_id,
                caption=caption,
                parse_mode="HTML",
                reply_markup=markup,
            )
            prepared = await bot(
                SavePreparedInlineMessage(
                    user_id=user_id,
                    result=cached,
                    allow_user_chats=True,
                    allow_group_chats=True,
                    allow_channel_chats=True,
                    allow_bot_chats=True,
                )
            )
            prepared_id = getattr(prepared, "id", None)
            if prepared_id:
                return web.json_response(
                    {
                        "ok": True,
                        "id": prepared_id,
                        "shareUrl": share_url,
                        "deepLink": deep_link,
                    }
                )
    except Exception:
        logger.exception("savePreparedInlineMessage cached fallback failed for %s", user_id)

    return web.json_response(
        {
            "ok": False,
            "error": "PREPARE_FAILED",
            "shareUrl": share_url,
            "deepLink": deep_link,
        },
        status=500,
    )


def register_referral_share_routes(app: web.Application) -> None:
    base = referral_share_web_path()
    app.router.add_get(base, handle_referral_share_page)
    app.router.add_post(f"{base}/prepare", handle_referral_share_prepare)
    app.router.add_get(f"{base}.jpg", handle_referral_share_photo)
