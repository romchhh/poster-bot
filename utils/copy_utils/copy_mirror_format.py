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
from database_functions.copy_mirror_feeds_db import get_scope_rss, get_scope_threads
from database_functions.copy_mirror_news_db import get_scope_news_api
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
        from database_functions.folders_db import get_folder_by_id

        folder_row = get_folder_by_id(int(scope_id))
        if folder_row:
            scope_name = folder_row[1] or str(scope_id)
        else:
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
        f"{scope_human}: <b>{scope_name}</b>"
    )

    if dest_row:
        gid, gtitle = dest_row[0], dest_row[1]
        parts.append(
            f"\n{E.folder} <b>Чат апруву:</b> {html.escape(gtitle or str(gid))}\n"
            "<i>Сюди падають пости донорів на підтвердження.</i>"
        )
    else:
        parts.append(f"\n{E.warn} <b>Чат апруву ще не обрано</b> — спочатку оберіть групу.")

    news = get_scope_news_api(user_id, scope_type, scope_id)
    if news and news.get("active"):
        geos = news.get("selected_geos") or []
        raw_title = (news.get("news_chat_title") or "").strip()
        chat_id = news.get("news_chat_id")
        if not raw_title or raw_title in {str(chat_id), str(chat_id or "")}:
            ntitle = html.escape(f"окремий чат {chat_id}")
        else:
            ntitle = html.escape(raw_title)
        parts.append(
            f"\n{E.news} <b>База новин GEO:</b> ✅ · {len(geos)} регіон(ів) · {ntitle}"
        )
    elif news and news.get("news_chat_id"):
        parts.append(f"\n{E.news} <b>База новин GEO:</b> вимкнено")
    else:
        parts.append(f"\n{E.news} <b>База новин GEO:</b> не налаштовано")

    rss = get_scope_rss(user_id, scope_type, scope_id)
    if rss and rss.get("active"):
        src_ids = rss.get("selected_sources") or []
        n = len(src_ids)
        names = []
        try:
            from news_pool.sources import SOURCES_BY_ID

            for sid in src_ids[:4]:
                src = SOURCES_BY_ID.get(sid)
                names.append(src.name if src else sid)
        except Exception:
            names = list(src_ids[:4])
        more = f" +{n - 4}" if n > 4 else ""
        src_line = ", ".join(names) + more if names else "—"
        ntitle = html.escape(rss.get("news_chat_title") or "чат")
        parts.append(
            f"\n{E.news} <b>RSS / сайти:</b> ✅ · {n} джерел · {ntitle}\n"
            f"<i>{html.escape(src_line)}</i>"
        )
    elif rss and rss.get("news_chat_id"):
        parts.append(f"\n{E.news} <b>RSS / сайти:</b> вимкнено")
    else:
        parts.append(f"\n{E.news} <b>RSS / сайти:</b> не налаштовано")

    thr = get_scope_threads(user_id, scope_type, scope_id)
    if thr and thr.get("active"):
        ntitle = html.escape(thr.get("news_chat_title") or "чат")
        bits = []
        if thr.get("keywords"):
            bits.append(f"ключі {len(thr['keywords'])}")
        if thr.get("topics"):
            bits.append(f"теми {len(thr['topics'])}")
        if thr.get("profiles"):
            bits.append(f"профілі {len(thr['profiles'])}")
        bits_line = ", ".join(bits) if bits else "—"
        parts.append(
            f"\n{E.editors} <b>Threads:</b> ✅ · {html.escape(bits_line)} · {ntitle}"
        )
    elif thr and thr.get("news_chat_id"):
        parts.append(f"\n{E.editors} <b>Threads:</b> вимкнено")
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
