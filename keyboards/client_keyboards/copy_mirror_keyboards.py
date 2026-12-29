from utils.ui_emoji import Icon
from texts import Btn, Copy, Settings
from aiogram.types import (
    ChatAdministratorRights,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButtonRequestChat,
)

from database_functions.copy_mirror_db import SCOPE_CHANNEL, SCOPE_FOLDER, list_copy_donors

# Окремо від «Додати канал» (1) та «Додати групу» (2)
COPY_DESTINATION_GROUP_REQUEST_ID = 10
COPY_NEWS_CHAT_REQUEST_ID = 11
COPY_RSS_CHAT_REQUEST_ID = 12
COPY_THREADS_CHAT_REQUEST_ID = 13


def get_copy_mirror_scope_keyboard(
    folder_rows: list,
    channel_rows: list,
    *,
    configured_scopes: set[tuple[str, int]] | None = None,
) -> InlineKeyboardMarkup:
    if configured_scopes is None:
        configured_scopes = set()

    rows: list[list[InlineKeyboardButton]] = []

    for f in folder_rows:
        fid, name = f[0], f[1]
        count = f[5] if len(f) > 5 else 0
        label = name[:48] + "…" if len(name) > 48 else name
        configured = (SCOPE_FOLDER, int(fid)) in configured_scopes
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{label} ({count})",
                    callback_data=f"cpy_open_f_{fid}",
                    icon_custom_emoji_id=Icon.ok if configured else Icon.folder,
                )
            ]
        )

    for row in channel_rows:
        cid = row[1]
        title = (row[2] or Copy.fallback_chat)[:40]
        ctype = row[5] if len(row) > 5 and row[5] else "channel"
        configured = (SCOPE_CHANNEL, int(cid)) in configured_scopes
        base_icon = Icon.channel if ctype == "channel" else Icon.users
        rows.append(
            [
                InlineKeyboardButton(
                    text=title,
                    callback_data=f"cpy_open_c_{cid}",
                    icon_custom_emoji_id=Icon.ok if configured else base_icon,
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.cancel,
                callback_data="cpy_cancel",
                icon_custom_emoji_id=Icon.cancel,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_copy_donor_wait_keyboard(
    scope_type: str | None = None, scope_id: int | None = None
) -> InlineKeyboardMarkup:
    if scope_type in (SCOPE_FOLDER, SCOPE_CHANNEL) and scope_id is not None:
        st = "f" if scope_type == SCOPE_FOLDER else "c"
        cancel_data = f"cpy_cancel_donor_{st}_{int(scope_id)}"
    else:
        cancel_data = "cpy_cancel_donor"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Btn.cancel,
                    callback_data=cancel_data,
                    icon_custom_emoji_id=Icon.cancel,
                )
            ],
        ]
    )


def get_copy_manage_keyboard(
    scope_type: str,
    scope_id: int,
    *,
    user_id: int | None = None,
    back_callback: str = "cpy_back_scopes",
    back_text: str | None = None,
) -> InlineKeyboardMarkup:
    st = "f" if scope_type == SCOPE_FOLDER else "c"
    sid = str(scope_id)

    rss_active = False
    thr_active = False
    news_active = False
    if user_id is not None:
        try:
            from database_functions.copy_mirror_feeds_db import (
                get_scope_rss,
                get_scope_threads,
            )

            rss = get_scope_rss(int(user_id), scope_type, int(scope_id))
            thr = get_scope_threads(int(user_id), scope_type, int(scope_id))
            rss_active = bool(rss and rss.get("active"))
            thr_active = bool(thr and thr.get("active"))
        except Exception:
            pass
        try:
            from database_functions.copy_mirror_news_db import get_scope_news_api

            news = get_scope_news_api(int(user_id), scope_type, int(scope_id))
            news_active = bool(news and news.get("active"))
        except Exception:
            pass

    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=Copy.add_donor,
                callback_data=f"cpy_add_donor_{st}_{sid}",
                icon_custom_emoji_id=Icon.channel,
            ),
            InlineKeyboardButton(
                text=Copy.change_receiver_group,
                callback_data=f"cpy_chg_dest_{st}_{sid}",
                icon_custom_emoji_id=Icon.chat,
            ),
        ],
        [
            InlineKeyboardButton(
                text=Copy.news_base,
                callback_data=f"cpy_news_{st}_{sid}",
                icon_custom_emoji_id=Icon.ok if news_active else Icon.news,
            ),
        ],
        [
            InlineKeyboardButton(
                text=Copy.rss_base,
                callback_data=f"cpy_rss_{st}_{sid}",
                icon_custom_emoji_id=Icon.ok if rss_active else Icon.news,
            ),
            InlineKeyboardButton(
                text=Copy.threads_base,
                callback_data=f"cpy_thr_{st}_{sid}",
                icon_custom_emoji_id=Icon.ok if thr_active else Icon.chat,
            ),
        ],
    ]
    if user_id is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=(
                        Settings.channel_settings
                        if scope_type == SCOPE_CHANNEL
                        else Settings.folder_copy_settings
                    ),
                    callback_data=f"cpy_stg:{st}:{scope_id}:cpy",
                    icon_custom_emoji_id=Icon.settings,
                )
            ]
        )
        for drow in list_copy_donors(int(user_id), scope_type, int(scope_id)):
            did, dtitle = drow[0], drow[1]
            active = bool(drow[3]) if len(drow) > 3 else True
            raw = (dtitle or Copy.fallback_donor).strip() or Copy.fallback_donor
            label = raw[:36] + ("…" if len(raw) > 36 else "")
            prefix = "cpy_df" if scope_type == SCOPE_FOLDER else "cpy_dc"
            rows.append(
                [
                    InlineKeyboardButton(
                        text=label,
                        callback_data=f"{prefix}:{scope_id}:{int(did)}",
                        icon_custom_emoji_id=Icon.ok if active else Icon.cancel,
                    )
                ]
            )
    back_cb = (back_callback or "cpy_back_scopes").strip() or "cpy_back_scopes"
    rows.append(
        [
            InlineKeyboardButton(
                text=back_text or Copy.back_to_folders_short,
                callback_data=back_cb,
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _approve_chat_admin_rights() -> ChatAdministratorRights:
    """Мінімальні права адміна: Telegram покаже лише групи, де ви і бот — адміни."""
    from utils.client_functions import chat_admin_rights

    return chat_admin_rights(
        can_invite_users=True,
        can_send_welcome_messages=False,
        can_pin_messages=False,
    )


def get_copy_destination_group_reply_keyboard() -> ReplyKeyboardMarkup:
    rights = _approve_chat_admin_rights()
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text=Copy.pick_receiver_group,
                    icon_custom_emoji_id=Icon.folder,
                    request_chat=KeyboardButtonRequestChat(
                        request_id=COPY_DESTINATION_GROUP_REQUEST_ID,
                        chat_is_channel=False,
                        bot_is_member=True,
                        user_administrator_rights=rights,
                        bot_administrator_rights=rights,
                    ),
                ),
            ],
            [
                KeyboardButton(
                    text=Copy.chat_pick_back,
                    icon_custom_emoji_id=Icon.back,
                ),
                KeyboardButton(
                    text=Settings.to_main,
                    icon_custom_emoji_id=Icon.back,
                ),
            ],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


COPY_APPROVE_RIGHTS_HTML = (
    "📋 <b>Чат апруву — потрібні права</b>\n\n"
    "1. Створіть або оберіть <b>групу</b> (не канал).\n"
    "2. Додайте бота в групу як <b>адміністратора</b>.\n"
    "3. Увімкніть боту право <b>надсилати повідомлення</b>.\n"
    "4. Ви також маєте бути <b>адміном</b> цієї групи.\n\n"
    "Після цього натисніть «Оберіть чат апруву» — Telegram покаже лише підходящі групи.\n"
    "<i>Цей чат не додається як окремий канал для копіювання/постингу.</i>"
)


def get_copy_news_chat_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text=Copy.pick_news_chat,
                    icon_custom_emoji_id=Icon.news,
                    request_chat=KeyboardButtonRequestChat(
                        request_id=COPY_NEWS_CHAT_REQUEST_ID,
                        chat_is_channel=False,
                        bot_administrator_rights=None,
                        user_administrator_rights=None,
                    ),
                ),
            ],
            [
                KeyboardButton(
                    text=Settings.to_main,
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_news_api_geos_keyboard(
    scope_type: str,
    scope_id: int,
    selected_geos: list[str] | None = None,
    *,
    news_active: bool = False,
) -> InlineKeyboardMarkup:
    from utils.news_api import AVAILABLE_GEOS, get_geo_flag, get_geo_name

    selected = set(selected_geos or [])
    st = "f" if scope_type == "folder" else "c"
    sid = str(scope_id)
    rows: list[list[InlineKeyboardButton]] = []
    all_on = len(selected) == len(AVAILABLE_GEOS) and len(AVAILABLE_GEOS) > 0
    rows.append(
        [
            InlineKeyboardButton(
                text="🧹 Очистити всі" if all_on else "✅ Обрати всі регіони",
                callback_data=f"cpy_news_all_{st}_{sid}",
            )
        ]
    )
    geo_row: list[InlineKeyboardButton] = []
    for geo in AVAILABLE_GEOS:
        mark = "✅" if geo in selected else "☐"
        geo_row.append(
            InlineKeyboardButton(
                text=f"{mark} {get_geo_flag(geo)} {get_geo_name(geo)}",
                callback_data=f"cpy_news_geo_{st}_{sid}_{geo}",
            )
        )
        if len(geo_row) == 2:
            rows.append(geo_row)
            geo_row = []
    if geo_row:
        rows.append(geo_row)
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.news_set_chat,
                callback_data=f"cpy_news_chat_{st}_{sid}",
                icon_custom_emoji_id=Icon.chat,
            )
        ]
    )
    if news_active:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.news_disable,
                    callback_data=f"cpy_news_off_{st}_{sid}",
                    icon_custom_emoji_id=Icon.cancel,
                )
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.news_enable,
                    callback_data=f"cpy_news_on_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.news_save_geos,
                callback_data=f"cpy_news_save_{st}_{sid}",
                icon_custom_emoji_id=Icon.ok,
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data=f"cpy_news_back_{st}_{sid}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_copy_rss_chat_reply_keyboard() -> ReplyKeyboardMarkup:
    rights = _approve_chat_admin_rights()
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text=Copy.pick_rss_chat,
                    icon_custom_emoji_id=Icon.news,
                    request_chat=KeyboardButtonRequestChat(
                        request_id=COPY_RSS_CHAT_REQUEST_ID,
                        chat_is_channel=False,
                        bot_is_member=True,
                        user_administrator_rights=rights,
                        bot_administrator_rights=rights,
                    ),
                ),
            ],
            [
                KeyboardButton(
                    text=Copy.chat_pick_back,
                    icon_custom_emoji_id=Icon.back,
                ),
                KeyboardButton(
                    text=Settings.to_main,
                    icon_custom_emoji_id=Icon.back,
                ),
            ],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_copy_threads_chat_reply_keyboard() -> ReplyKeyboardMarkup:
    rights = _approve_chat_admin_rights()
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text=Copy.pick_threads_chat,
                    icon_custom_emoji_id=Icon.users,
                    request_chat=KeyboardButtonRequestChat(
                        request_id=COPY_THREADS_CHAT_REQUEST_ID,
                        chat_is_channel=False,
                        bot_is_member=True,
                        user_administrator_rights=rights,
                        bot_administrator_rights=rights,
                    ),
                ),
            ],
            [
                KeyboardButton(
                    text=Copy.chat_pick_back,
                    icon_custom_emoji_id=Icon.back,
                ),
                KeyboardButton(
                    text=Settings.to_main,
                    icon_custom_emoji_id=Icon.back,
                ),
            ],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_rss_sources_keyboard(
    scope_type: str,
    scope_id: int,
    selected_sources: list[str] | None = None,
    *,
    catalog: list[dict] | None = None,
    rss_active: bool = False,
    settings: dict | None = None,
) -> InlineKeyboardMarkup:
    del settings  # filters live on get_rss_filters_keyboard
    selected = set(selected_sources or [])
    st = "f" if scope_type == SCOPE_FOLDER else "c"
    sid = str(scope_id)
    rows: list[list[InlineKeyboardButton]] = []
    ua_row: list[InlineKeyboardButton] = []
    world_started = False
    for src in catalog or []:
        sid_src = str(src.get("id") or "")
        if not sid_src:
            continue
        if src.get("group") != "world" and not rows and not ua_row:
            rows.append(
                [
                    InlineKeyboardButton(
                        text="—— Україна ——",
                        callback_data=f"cpy_rss_noop_{st}_{sid}",
                    )
                ]
            )
        if src.get("group") == "world" and not world_started:
            if ua_row:
                rows.append(ua_row)
                ua_row = []
            rows.append(
                [
                    InlineKeyboardButton(
                        text="—— Світ ——",
                        callback_data=f"cpy_rss_noop_{st}_{sid}",
                    )
                ]
            )
            world_started = True
        name = (src.get("name") or sid_src)[:28]
        btn = InlineKeyboardButton(
            text=name,
            callback_data=f"cpy_rss_src_{st}_{sid}_{sid_src}",
            icon_custom_emoji_id=Icon.ok if sid_src in selected else Icon.cancel,
        )
        if world_started:
            rows.append([btn])
        else:
            ua_row.append(btn)
            if len(ua_row) == 2:
                rows.append(ua_row)
                ua_row = []
    if ua_row:
        rows.append(ua_row)

    rows.append(
        [
            InlineKeyboardButton(
                text="Усі UA",
                callback_data=f"cpy_rss_grp_ua_{st}_{sid}",
                icon_custom_emoji_id=Icon.ok,
            ),
            InlineKeyboardButton(
                text="Усі світ",
                callback_data=f"cpy_rss_grp_world_{st}_{sid}",
                icon_custom_emoji_id=Icon.news,
            ),
            InlineKeyboardButton(
                text="Очистити",
                callback_data=f"cpy_rss_grp_clear_{st}_{sid}",
                icon_custom_emoji_id=Icon.trash,
            ),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.rss_set_chat,
                callback_data=f"cpy_rss_chat_{st}_{sid}",
                icon_custom_emoji_id=Icon.chat,
            ),
            InlineKeyboardButton(
                text=Copy.filters,
                callback_data=f"cpy_rss_filt_{st}_{sid}",
                icon_custom_emoji_id=Icon.settings,
            ),
            InlineKeyboardButton(
                text=Copy.run_now,
                callback_data=f"cpy_rss_now_{st}_{sid}",
                icon_custom_emoji_id=Icon.bolt,
            ),
        ]
    )
    if rss_active:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.rss_disable,
                    callback_data=f"cpy_rss_off_{st}_{sid}",
                    icon_custom_emoji_id=Icon.cancel,
                )
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.rss_enable,
                    callback_data=f"cpy_rss_on_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data=f"cpy_rss_back_{st}_{sid}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_rss_filters_keyboard(
    scope_type: str,
    scope_id: int,
    *,
    settings: dict | None = None,
) -> InlineKeyboardMarkup:
    from database_functions.copy_mirror_feeds_db import RSS_DEFAULT_SETTINGS

    conf = {**RSS_DEFAULT_SETTINGS, **(settings or {})}
    st = "f" if scope_type == SCOPE_FOLDER else "c"
    sid = str(scope_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Світ→UA",
                    callback_data=f"cpy_rss_opt_ukraine_only_world_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok if conf.get("ukraine_only_world") else Icon.cancel,
                ),
                InlineKeyboardButton(
                    text="Анонси",
                    callback_data=f"cpy_rss_opt_include_partial_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok if conf.get("include_partial") else Icon.cancel,
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Лише з фото",
                    callback_data=f"cpy_rss_opt_require_image_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok if conf.get("require_image") else Icon.cancel,
                ),
                InlineKeyboardButton(
                    text=f"За раз: {conf.get('max_per_poll', 5)}",
                    callback_data=f"cpy_rss_opt_max_per_poll_{st}_{sid}",
                    icon_custom_emoji_id=Icon.settings,
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Старт: {conf.get('seed_on_enable', 3)}",
                    callback_data=f"cpy_rss_opt_seed_on_enable_{st}_{sid}",
                    icon_custom_emoji_id=Icon.settings,
                ),
                InlineKeyboardButton(
                    text=f"Мін.текст: {conf.get('min_body_chars', 0)}",
                    callback_data=f"cpy_rss_opt_min_body_chars_{st}_{sid}",
                    icon_custom_emoji_id=Icon.settings,
                ),
            ],
            [
                InlineKeyboardButton(
                    text=Btn.back,
                    callback_data=f"cpy_rss_{st}_{sid}",
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ]
    )


def get_threads_settings_keyboard(
    scope_type: str,
    scope_id: int,
    *,
    threads_active: bool = False,
    settings: dict | None = None,
) -> InlineKeyboardMarkup:
    del settings  # filters live on get_threads_filters_keyboard
    st = "f" if scope_type == SCOPE_FOLDER else "c"
    sid = str(scope_id)
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=Copy.threads_keywords,
                callback_data=f"cpy_thr_kw_{st}_{sid}",
                icon_custom_emoji_id=Icon.search,
            ),
            InlineKeyboardButton(
                text=Copy.threads_topics,
                callback_data=f"cpy_thr_tp_{st}_{sid}",
                icon_custom_emoji_id=Icon.pin,
            ),
        ],
        [
            InlineKeyboardButton(
                text=Copy.threads_profiles,
                callback_data=f"cpy_thr_pr_{st}_{sid}",
                icon_custom_emoji_id=Icon.user,
            ),
            InlineKeyboardButton(
                text=Copy.threads_stop_words,
                callback_data=f"cpy_thr_sw_{st}_{sid}",
                icon_custom_emoji_id=Icon.tag,
            ),
        ],
        [
            InlineKeyboardButton(
                text=Copy.threads_set_chat,
                callback_data=f"cpy_thr_chat_{st}_{sid}",
                icon_custom_emoji_id=Icon.chat,
            ),
            InlineKeyboardButton(
                text=Copy.filters,
                callback_data=f"cpy_thr_filt_{st}_{sid}",
                icon_custom_emoji_id=Icon.settings,
            ),
            InlineKeyboardButton(
                text=Copy.run_now,
                callback_data=f"cpy_thr_now_{st}_{sid}",
                icon_custom_emoji_id=Icon.bolt,
            ),
        ],
    ]
    if threads_active:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.threads_disable,
                    callback_data=f"cpy_thr_off_{st}_{sid}",
                    icon_custom_emoji_id=Icon.cancel,
                )
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.threads_enable,
                    callback_data=f"cpy_thr_on_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data=f"cpy_thr_back_{st}_{sid}",
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_threads_filters_keyboard(
    scope_type: str,
    scope_id: int,
    *,
    settings: dict | None = None,
) -> InlineKeyboardMarkup:
    from database_functions.copy_mirror_feeds_db import THREADS_DEFAULT_SETTINGS

    conf = {**THREADS_DEFAULT_SETTINGS, **(settings or {})}
    st = "f" if scope_type == SCOPE_FOLDER else "c"
    sid = str(scope_id)
    age = conf.get("max_age_hours", 48)
    age_label = "без ліміту" if not age else f"{age}г"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"Вік: {age_label}",
                    callback_data=f"cpy_thr_opt_max_age_hours_{st}_{sid}",
                    icon_custom_emoji_id=Icon.clock,
                ),
                InlineKeyboardButton(
                    text=f"Мін.симв: {conf.get('min_length', 40)}",
                    callback_data=f"cpy_thr_opt_min_length_{st}_{sid}",
                    icon_custom_emoji_id=Icon.settings,
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Мін.лайки: {conf.get('min_likes', 0)}",
                    callback_data=f"cpy_thr_opt_min_likes_{st}_{sid}",
                    icon_custom_emoji_id=Icon.star,
                ),
                InlineKeyboardButton(
                    text=f"За раз: {conf.get('max_per_poll', 5)}",
                    callback_data=f"cpy_thr_opt_max_per_poll_{st}_{sid}",
                    icon_custom_emoji_id=Icon.settings,
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Збір: {conf.get('collect_limit', 15)}",
                    callback_data=f"cpy_thr_opt_collect_limit_{st}_{sid}",
                    icon_custom_emoji_id=Icon.package,
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Без reply",
                    callback_data=f"cpy_thr_opt_skip_replies_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok if conf.get("skip_replies") else Icon.cancel,
                ),
                InlineKeyboardButton(
                    text="Медіа",
                    callback_data=f"cpy_thr_opt_require_media_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok if conf.get("require_media") else Icon.cancel,
                ),
            ],
            [
                InlineKeyboardButton(
                    text="Лише verified",
                    callback_data=f"cpy_thr_opt_verified_only_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok if conf.get("verified_only") else Icon.cancel,
                ),
                InlineKeyboardButton(
                    text="Завантажувати фото",
                    callback_data=f"cpy_thr_opt_download_media_{st}_{sid}",
                    icon_custom_emoji_id=Icon.ok if conf.get("download_media") else Icon.cancel,
                ),
            ],
            [
                InlineKeyboardButton(
                    text=Btn.back,
                    callback_data=f"cpy_thr_{st}_{sid}",
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ]
    )


def get_mirror_pending_ui_keyboard(
    pending_id: int,
    *,
    has_any_media: bool,
    has_photo_single: bool,
    photo_message_id: int | None,
    is_media_group: bool,
    bot_username: str | None = None,
    has_spoiler: bool = False,
    is_from_news_api: bool = False,
):
    """Підтвердження копії: дії як у старому боті, плюс додаткові інструменти SkyPost."""
    pk = int(pending_id)
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=Copy.publish_yes,
                callback_data=f"cpyma_{pk}",
                icon_custom_emoji_id=Icon.ok,
            ),
            InlineKeyboardButton(
                text=Copy.publish_no,
                callback_data=f"cpymr_{pk}",
                icon_custom_emoji_id=Icon.cancel,
            ),
        ],
    ]

    if has_any_media:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.publish_without_media,
                    callback_data=f"cpymz_{pk}",
                    icon_custom_emoji_id=Icon.doc,
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.spoiler_off if has_spoiler else Copy.spoiler_on,
                    callback_data=f"cpymspl_{pk}",
                    icon_custom_emoji_id=Icon.eye if has_spoiler else Icon.lock,
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.post_watermark,
                    callback_data=f"cpymwm_{pk}",
                    icon_custom_emoji_id=Icon.frame,
                )
            ]
        )

    if not is_media_group and has_photo_single and photo_message_id:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.change_image_ai,
                    callback_data=f"cpyair_{pk}_{int(photo_message_id)}",
                    icon_custom_emoji_id=Icon.spark,
                )
            ]
        )
    elif not is_media_group and not has_any_media:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.gen_media_ai,
                    callback_data=f"cpyaig_{pk}",
                    icon_custom_emoji_id=Icon.spark,
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.copy_to_channels,
                callback_data=f"cpxst_{pk}",
                icon_custom_emoji_id=Icon.channel,
            ),
            InlineKeyboardButton(
                text=Copy.schedule_publish,
                callback_data=f"cpymt_{pk}",
                icon_custom_emoji_id=Icon.calendar,
            ),
        ]
    )

    edit_ai: list[InlineKeyboardButton] = []
    uname = (bot_username or "").strip().lstrip("@")
    if uname:
        edit_ai.append(
            InlineKeyboardButton(
                text=Copy.edit_post_news if is_from_news_api else Copy.edit_post,
                url=f"https://t.me/{uname}?start=edit_post_{pk}",
                icon_custom_emoji_id=Icon.sign,
            )
        )
    edit_ai.append(
        InlineKeyboardButton(
            text=Copy.improve_ai,
            callback_data=f"cpyait_{pk}",
            icon_custom_emoji_id=Icon.robot,
        )
    )
    if edit_ai:
        rows.append(edit_ai)

    extra_media: list[InlineKeyboardButton] = []
    if has_any_media and not is_media_group and (has_photo_single or photo_message_id):
        extra_media.append(
            InlineKeyboardButton(
                text=Copy.replace_media,
                callback_data=f"cpymrep_{pk}",
                icon_custom_emoji_id=Icon.refresh,
            )
        )
    if extra_media:
        rows.append(extra_media)

    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.reply_post,
                callback_data=f"cpymreply_{pk}",
                icon_custom_emoji_id=Icon.chat,
            ),
            InlineKeyboardButton(
                text=Copy.add_url_buttons,
                callback_data=f"cpymurl_{pk}",
                icon_custom_emoji_id=Icon.link,
            ),
        ]
    )

    more_row: list[InlineKeyboardButton] = [
        InlineKeyboardButton(
            text=Copy.use_template,
            callback_data=f"cpymtpl_{pk}",
            icon_custom_emoji_id=Icon.frame,
        )
    ]
    if not is_media_group:
        more_row.append(
            InlineKeyboardButton(
                text=Copy.search_images,
                callback_data=f"cpymimg_{pk}",
                icon_custom_emoji_id=Icon.search,
            )
        )
    rows.append(more_row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_mirror_replace_media_keyboard(
    pending_id: int, *, photo_message_id: int | None = None
) -> InlineKeyboardMarkup:
    """Підменю «Замінити медіа»: AI або завантаження свого фото."""
    pk = int(pending_id)
    rows: list[list[InlineKeyboardButton]] = []
    if photo_message_id:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.gen_new_ai,
                    callback_data=f"cpyair_{pk}_{int(photo_message_id)}",
                icon_custom_emoji_id=Icon.spark,
            )
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.gen_new_ai,
                    callback_data=f"cpyaig_{pk}",
                icon_custom_emoji_id=Icon.spark,
            )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.send_own_photo,
                callback_data=f"cpymup_{pk}",
            icon_custom_emoji_id=Icon.photo,
        )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=Btn.back,
                callback_data=f"cpymrb_{pk}",
            icon_custom_emoji_id=Icon.back,
        )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def mirror_cross_main_keyboard(pending_id: int, folders: list) -> InlineKeyboardMarkup:
    pk = int(pending_id)
    keyboard = [
        [InlineKeyboardButton(text=Copy.select_all_channels, callback_data=f"cpxmall_{pk}", icon_custom_emoji_id=Icon.ok)]
    ]
    for i, row in enumerate(folders, 1):
        fid, folder_name = row[0], row[1] or f"{Copy.fallback_folder} {fid}"
        text = f"{i}) {folder_name}"
        if len(text) > 55:
            text = text[:52] + "..."
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=text,
                    callback_data=f"cpxfld_{pk}_{fid}",
                    icon_custom_emoji_id=Icon.folder,
                )
            ]
        )
    keyboard.append([InlineKeyboardButton(text=Btn.cancel, callback_data=f"cpxcan_{pk}", icon_custom_emoji_id=Icon.cancel)])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def mirror_cross_folder_keyboard(
    pending_id: int, folder_id: int, channels: list, selected_keys: set[str]
) -> InlineKeyboardMarkup:
    pk = int(pending_id)
    fid = int(folder_id)
    keyboard: list[list[InlineKeyboardButton]] = []
    for ch_id_i, ttl in channels:
        ch_id, title = str(ch_id_i), (ttl or str(ch_id_i))[:40]
        key = f"{fid}_{ch_id}"
        is_on = key in selected_keys
        btn_text = title
        if len(btn_text) > 55:
            btn_text = btn_text[:52] + "..."
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=btn_text,
                    callback_data=f"cpxtog_{pk}_{fid}_{ch_id}",
                    icon_custom_emoji_id=Icon.ok if is_on else Icon.cancel,
                )
            ]
        )
    keyboard.append(
        [
            InlineKeyboardButton(
                text=Copy.confirm_and_publish,
                callback_data=f"cpxtok_{pk}",
            icon_custom_emoji_id=Icon.ok,
        )
        ]
    )
    keyboard.append(
        [
            InlineKeyboardButton(
                text=Copy.schedule_on_date,
                callback_data=f"cpxtsc_{pk}",
            icon_custom_emoji_id=Icon.ok,
        )
        ]
    )
    keyboard.append(
        [
            InlineKeyboardButton(
                text=Copy.back_to_folders,
                callback_data=f"cpxtbk_{pk}",
            icon_custom_emoji_id=Icon.back,
        )
        ]
    )
    keyboard.append([InlineKeyboardButton(text=Btn.cancel, callback_data=f"cpxcan_{pk}", icon_custom_emoji_id=Icon.cancel)])
    return InlineKeyboardMarkup(inline_keyboard=keyboard)



def get_mirror_published_manage_keyboard(
    pending_id: int,
    destinations: list | None = None,
    failed_channel_ids: list | None = None,
) -> InlineKeyboardMarkup:
    """Меню керування щойно опублікованою копією (у чаті апруву)."""
    pk = int(pending_id)
    rows: list[list[InlineKeyboardButton]] = []
    if failed_channel_ids:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Copy.manage_retry_failed,
                    callback_data=f"cpyretry_{pk}",
                    icon_custom_emoji_id=Icon.ok,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.manage_republish,
                callback_data=f"cpyprep_{pk}",
                icon_custom_emoji_id=Icon.refresh,
            )
        ]
    )
    if destinations:
        rows.extend(
            [
                [
                    InlineKeyboardButton(
                        text=Copy.manage_delete_all,
                        callback_data=f"cpypdel_{pk}",
                        icon_custom_emoji_id=Icon.trash,
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=Copy.manage_edit_text,
                        callback_data=f"cpyptxt_{pk}",
                        icon_custom_emoji_id=Icon.sign,
                    )
                ],
                [
                    InlineKeyboardButton(
                        text=Copy.manage_edit_media,
                        callback_data=f"cpypmed_{pk}",
                        icon_custom_emoji_id=Icon.photo,
                    )
                ],
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Copy.manage_hide,
                callback_data=f"cpyphide_{pk}",
                icon_custom_emoji_id=Icon.cancel,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_mirror_published_republish_confirm_keyboard(pending_id: int) -> InlineKeyboardMarkup:
    pk = int(pending_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Copy.manage_republish,
                    callback_data=f"cpypreok_{pk}",
                    icon_custom_emoji_id=Icon.refresh,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Btn.back,
                    callback_data=f"cpypback_{pk}",
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ]
    )


def get_mirror_published_delete_confirm_keyboard(pending_id: int) -> InlineKeyboardMarkup:
    pk = int(pending_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Copy.manage_delete_all,
                    callback_data=f"cpypdok_{pk}",
                    icon_custom_emoji_id=Icon.trash,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Btn.back,
                    callback_data=f"cpypback_{pk}",
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ]
    )


def get_mirror_published_cancel_keyboard(pending_id: int) -> InlineKeyboardMarkup:
    pk = int(pending_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Btn.cancel,
                    callback_data=f"cpypcan_{pk}",
                    icon_custom_emoji_id=Icon.cancel,
                )
            ]
        ]
    )
