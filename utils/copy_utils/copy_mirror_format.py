"""Тексти екрана керування «Копіювання» (спільно для хендлерів і фонових задач)."""

from __future__ import annotations

from utils.ui_emoji import E
import html

from database_functions.channels_db import get_all_channels
from database_functions.copy_mirror_db import (
    SCOPE_FOLDER,
    get_copy_destination,
    list_copy_donors,
)
from database_functions.copy_mirror_news_db import get_scope_news_api
from database_functions.copy_mirror_feeds_db import get_scope_rss, get_scope_threads
from utils.news_api import get_geo_name
from database_functions.folders_db import get_user_folders


def format_manage_html(
    user_id: int,
    scope_type: str,
    scope_id: int,
    *,
    success_dest_html: str | None = None,
) -> str:
    dest_row = get_copy_destination(user_id, scope_type, scope_id)

    if scope_type == SCOPE_FOLDER:
        scope_human = "Папка"
        scope_name = None
        for f in get_user_folders(user_id):
            if f[0] == scope_id:
                scope_name = f[1] or str(scope_id)
                break
        scope_name = scope_name or str(scope_id)
        scope_name = html.escape(scope_name)
    else:
        scope_human = "Канал/група SkyPost"
        cn = None
        for r in get_all_channels(user_id=user_id, only_active=True):
            if r[1] == scope_id:
                cn = r[2] or str(scope_id)
                break
        cn = cn or str(scope_id)
        scope_name = html.escape(cn)

    parts = []
    if success_dest_html:
        parts.append(success_dest_html)
    parts.append(
        f"{E.list} <b>Копіювання</b>\n"
        f"{scope_human}: <b>{scope_name}</b>\n"
        f"<code>id {scope_id}</code>"
    )

    if dest_row:
        gid, gtitle = dest_row[0], dest_row[1]
        parts.append(
            f"\n{E.folder} <b>Чат апруву (донори):</b>\n"
            f"• {html.escape(gtitle or str(gid))}\n"
            f"<code>{gid}</code>\n\n"
            "<i>Сюди падають пости з каналів-донорів на підтвердження.</i>"
        )
    else:
        parts.append(f"\n{E.warn} <b>Чат апруву ще не обрано.</b>")

    news = get_scope_news_api(user_id, scope_type, scope_id)
    if news and news.get("active"):
        geos = ", ".join(get_geo_name(g) for g in news.get("selected_geos") or []) or "—"
        nchat = news.get("news_chat_id")
        ntitle = html.escape(news.get("news_chat_title") or str(nchat or "—"))
        parts.append(
            f"\n{E.news} <b>База новин GEO:</b> увімкнено\n"
            f"Регіони: {html.escape(geos)}\n"
            f"Чат новин: {ntitle}"
            + (f"\n<code>{nchat}</code>" if nchat else "")
        )
    elif news and news.get("news_chat_id"):
        parts.append(
            f"\n{E.news} <b>База новин GEO:</b> вимкнено\n"
            f"Чат новин: <code>{news['news_chat_id']}</code>"
        )
    else:
        parts.append(f"\n{E.news} <b>База новин GEO:</b> не налаштована")

    rss = get_scope_rss(user_id, scope_type, scope_id)
    if rss and rss.get("active"):
        src_ids = rss.get("selected_sources") or []
        n = len(src_ids)
        names = []
        try:
            from news_pool.sources import SOURCES_BY_ID

            for sid in src_ids[:6]:
                src = SOURCES_BY_ID.get(sid)
                names.append(src.name if src else sid)
        except Exception:
            names = list(src_ids[:6])
        more = f" +{n - 6}" if n > 6 else ""
        src_line = ", ".join(names) + more if names else "—"
        nchat = rss.get("news_chat_id")
        ntitle = html.escape(rss.get("news_chat_title") or str(nchat or "—"))
        parts.append(
            f"\n{E.list} <b>Новини RSS:</b> увімкнено ({n})\n"
            f"Джерела: {html.escape(src_line)}\n"
            f"Чат RSS: {ntitle}"
            + (f"\n<code>{nchat}</code>" if nchat else "")
        )
    elif rss and rss.get("news_chat_id"):
        parts.append(
            f"\n{E.list} <b>Новини RSS:</b> вимкнено\n"
            f"Чат RSS: <code>{rss['news_chat_id']}</code>"
        )
    else:
        parts.append(f"\n{E.list} <b>Новини RSS:</b> не налаштовані")

    thr = get_scope_threads(user_id, scope_type, scope_id)
    if thr and thr.get("active"):
        nchat = thr.get("news_chat_id")
        ntitle = html.escape(thr.get("news_chat_title") or str(nchat or "—"))
        bits = []
        if thr.get("keywords"):
            bits.append(f"ключі {len(thr['keywords'])}")
        if thr.get("topics"):
            bits.append(f"теми {len(thr['topics'])}")
        if thr.get("profiles"):
            bits.append(f"профілі {len(thr['profiles'])}")
        bits_line = ", ".join(bits) if bits else "—"
        parts.append(
            f"\n{E.editors} <b>Threads:</b> увімкнено ({html.escape(bits_line)})\n"
            f"Чат Threads: {ntitle}"
            + (f"\n<code>{nchat}</code>" if nchat else "")
        )
    elif thr and thr.get("news_chat_id"):
        parts.append(
            f"\n{E.editors} <b>Threads:</b> вимкнено\n"
            f"Чат Threads: <code>{thr['news_chat_id']}</code>"
        )
    else:
        parts.append(f"\n{E.editors} <b>Threads:</b> не налаштовано")

    donors = list_copy_donors(user_id, scope_type, scope_id)
    if donors:
        parts.append(
            f"\n{E.channel} <b>Канали-донори:</b> оберіть донора в <b>кнопках нижче</b>."
        )
    else:
        parts.append(f"\n{E.channel} <b>Канали-донори:</b> поки немає.")

    return "\n".join(parts)
