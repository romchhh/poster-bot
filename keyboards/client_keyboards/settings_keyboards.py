from utils.ui_emoji import Icon
from texts import Btn, ContentPlan, Folder, Settings
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, SwitchInlineQueryChosenChat

from database_functions.client_db import (
    TIMEZONE_META_UK,
    get_timezone_info,
    get_user_confirm_publish_status,
    get_user_notifications_status,
    get_user_timezone,
)


def channel_hub_callback_data(channel_id: int, *, from_copy_branch: bool) -> str:
    """Hub після налаштувань: звичні «Налаштування» або гілка «Копіювання»."""
    if from_copy_branch:
        return f"cpy_stg:c:{channel_id}:cpy"
    return f"channel_settings_{channel_id}"


def get_settings_main_keyboard(user_id: int | None = None) -> InlineKeyboardMarkup:
    notifications_enabled = True
    confirm_publish_enabled = True
    if user_id:
        notifications_enabled = get_user_notifications_status(user_id)
        confirm_publish_enabled = get_user_confirm_publish_status(user_id)

    tz_info = get_timezone_info()
    user_tz = get_user_timezone(user_id) if user_id else "Europe/Kyiv"
    tz_meta = tz_info.get(user_tz, {})
    tz_title = tz_meta.get("name_uk", user_tz)
    tz_time = tz_meta.get("current_time", "")
    timezone_line = f"{tz_title} · {tz_time}" if tz_time else tz_title

    rows = [
        [
            InlineKeyboardButton(
                text=Settings.channels_groups,
                icon_custom_emoji_id=Icon.channel,
                callback_data="settings_channels",
            ),
            InlineKeyboardButton(
                text=Settings.my_folders,
                icon_custom_emoji_id=Icon.folder,
                callback_data="settings_folders_manage",
            ),
        ],
        [
            InlineKeyboardButton(
                text=Settings.add_channel_or_group,
                icon_custom_emoji_id=Icon.channel,
                callback_data="addsettings_channel",
            ),
            InlineKeyboardButton(
                text=Settings.autolinks,
                icon_custom_emoji_id=Icon.link,
                callback_data="settings_autolinks",
            ),
        ],
        [
            InlineKeyboardButton(
                text=Settings.profile,
                icon_custom_emoji_id=Icon.user,
                callback_data="settings_profile",
            ),
            InlineKeyboardButton(
                text=Settings.subscription,
                icon_custom_emoji_id=Icon.gem,
                callback_data="settings_subscription",
            ),
        ],
        [
            InlineKeyboardButton(
                text=Settings.confirm_publish,
                icon_custom_emoji_id=Icon.ok if confirm_publish_enabled else Icon.cancel,
                callback_data="settings_confirm_publish",
            ),
            InlineKeyboardButton(
                text=Settings.notifications,
                icon_custom_emoji_id=Icon.bell if notifications_enabled else Icon.bell_off,
                callback_data="settings_notifications",
            ),
        ],
        [
            InlineKeyboardButton(
                text=timezone_line,
                icon_custom_emoji_id=Icon.clock,
                callback_data="settings_timezone",
            )
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_back_to_settings_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Settings.to_settings,
                    icon_custom_emoji_id=Icon.settings,
                    callback_data="back_to_settings",
                )
            ]
        ]
    )


def get_profile_keyboard(
    referral_link: str,
    *,
    active: bool = False,
    low_tokens: bool = False,
) -> InlineKeyboardMarkup:
    """Поділитися = Mini App shareMessage (як ElfDuck); покупки — Telegram Stars."""
    from aiogram.types import WebAppInfo

    from utils.referral_share import REFERRAL_SHARE_QUERY

    share_btn: InlineKeyboardButton
    try:
        from utils.referral_share_web import referral_share_web_url

        share_btn = InlineKeyboardButton(
            text=Settings.share,
            web_app=WebAppInfo(url=referral_share_web_url()),
            icon_custom_emoji_id=Icon.send,
        )
    except Exception:
        share_btn = InlineKeyboardButton(
            text=Settings.share,
            switch_inline_query_chosen_chat=SwitchInlineQueryChosenChat(
                query=REFERRAL_SHARE_QUERY,
                allow_user_chats=True,
                allow_bot_chats=True,
                allow_group_chats=True,
                allow_channel_chats=True,
            ),
            icon_custom_emoji_id=Icon.send,
        )

    if not active:
        buy_text = "⭐ Купити тариф через Stars"
    elif low_tokens:
        buy_text = "⭐ Купити токени / продовжити"
    else:
        buy_text = "⭐ Тарифи та токени (Stars)"

    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=buy_text,
                callback_data="buy_menu",
                icon_custom_emoji_id=Icon.spark,
            )
        ],
        [share_btn],
    ]
    # Запасний шер посиланням (як ElfDuck fallback t.me/share/url)
    if referral_link:
        from utils.referral_share_web import build_share_url_fallback

        rows.append(
            [
                InlineKeyboardButton(
                    text="Посиланням",
                    url=build_share_url_fallback(referral_link),
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.to_settings,
                icon_custom_emoji_id=Icon.settings,
                callback_data="back_to_settings",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_settings_channels_intro_keyboard(
    folders, channels_without_folder
) -> InlineKeyboardMarkup:
    keyboard = []
    for folder in folders:
        folder_id = folder[0]
        folder_name = folder[1]
        channels_count = folder[5] if len(folder) > 5 else 0
        display_name = folder_name[:40] + "…" if len(folder_name) > 40 else folder_name
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=f"{display_name} ({channels_count})",
                    callback_data=f"settings_folder_channels:{folder_id}",
                icon_custom_emoji_id=Icon.folder,
            )
            ]
        )
    for channel in channels_without_folder:
        cid = channel[1]
        title = channel[2]
        display_title = title[:35] + "…" if len(title) > 35 else title
        is_channel = len(channel) > 5 and (channel[5] or "channel") == "channel"
        is_owner = len(channel) > 11 and channel[11] == "owner"
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=display_title,
                    callback_data=f"channel_settings_{cid}",
                    icon_custom_emoji_id=(
                        Icon.star if is_owner else (Icon.channel if is_channel else Icon.users)
                    ),
                )
            ]
        )
    keyboard.append(
        [
            InlineKeyboardButton(
                text=Settings.all_channels_list,
                callback_data="settings_channels_flat",
            icon_custom_emoji_id=Icon.channel,
        )
        ]
    )
    keyboard.append(
        [
            InlineKeyboardButton(
                text=Settings.to_settings,
                icon_custom_emoji_id=Icon.settings,
                callback_data="back_to_settings",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_settings_channels_grid_keyboard(
    channels, back_callback_data: str
) -> InlineKeyboardMarkup:
    channels_list = []
    groups_list = []
    for channel_info in channels:
        chat_type = (
            channel_info[5] if len(channel_info) > 5 and channel_info[5] else "channel"
        )
        if chat_type == "channel":
            channels_list.append(channel_info)
        else:
            groups_list.append(channel_info)

    keyboard = []
    if channels_list and groups_list:
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=ContentPlan.channels, callback_data="header_channels",
                icon_custom_emoji_id=Icon.channel,
            ),
                InlineKeyboardButton(text=ContentPlan.groups, callback_data="header_groups", icon_custom_emoji_id=Icon.users),
            ]
        )
    elif channels_list:
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=ContentPlan.channels, callback_data="header_channels",
                icon_custom_emoji_id=Icon.channel,
            ),
                InlineKeyboardButton(text=" ", callback_data="empty_header"),
            ]
        )
    elif groups_list:
        keyboard.append(
            [
                InlineKeyboardButton(text=" ", callback_data="empty_header"),
                InlineKeyboardButton(
                    text=ContentPlan.groups, callback_data="header_groups",
                icon_custom_emoji_id=Icon.users,
            ),
            ]
        )

    max_rows = max(len(channels_list), len(groups_list))
    for i in range(max_rows):
        row = []
        if i < len(channels_list):
            ch = channels_list[i]
            cid = ch[1]
            title = ch[2]
            display_title = title[:15] + "…" if len(title) > 15 else title
            is_owner = len(ch) > 11 and ch[11] == "owner"
            row.append(
                InlineKeyboardButton(
                    text=display_title,
                    callback_data=f"channel_settings_{cid}",
                    icon_custom_emoji_id=Icon.star if is_owner else Icon.channel,
                )
            )
        else:
            row.append(InlineKeyboardButton(text=" ", callback_data="empty_button"))

        if i < len(groups_list):
            g = groups_list[i]
            gid = g[1]
            title = g[2]
            display_title = title[:15] + "…" if len(title) > 15 else title
            is_owner = len(g) > 11 and g[11] == "owner"
            row.append(
                InlineKeyboardButton(
                    text=display_title,
                    callback_data=f"channel_settings_{gid}",
                    icon_custom_emoji_id=Icon.star if is_owner else Icon.users,
                )
            )
        else:
            row.append(InlineKeyboardButton(text=" ", callback_data="empty_button"))

        keyboard.append(row)

    keyboard.append(
        [
            InlineKeyboardButton(
                text=ContentPlan.to_channel_menu,
                callback_data=back_callback_data,
            icon_custom_emoji_id=Icon.back,
        )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_timezone_selection_keyboard(current_timezone: str) -> InlineKeyboardMarkup:
    rows = []
    info = get_timezone_info()
    for tz_id in TIMEZONE_META_UK.keys():
        meta = info.get(tz_id, {})
        name = meta.get("name_uk", tz_id)
        tim = meta.get("current_time", "")
        label = f"{name} ({tim})" if tim else name
        if len(label) > 64:
            label = label[:61] + "…"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label,
                    callback_data=f"set_timezone_{tz_id}",
                    icon_custom_emoji_id=Icon.ok if tz_id == current_timezone else Icon.clock,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.to_settings,
                icon_custom_emoji_id=Icon.settings,
                callback_data="back_to_settings",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_channel_settings_keyboard(
    channel_id: int,
    is_channel: bool,
    *,
    channel_in_folder: bool = False,
    emoji_configured: bool = False,
) -> InlineKeyboardMarkup:
    del_text = Settings.delete_channel if is_channel else Settings.delete_group
    if is_channel:
        folder_btn_text = (
            Settings.change_folder_channel
            if channel_in_folder
            else Settings.add_folder_channel
        )
    else:
        folder_btn_text = (
            Settings.change_folder_group
            if channel_in_folder
            else Settings.add_folder_group
        )
    keyboard = [
        [
            InlineKeyboardButton(
                text=Settings.editors,
                icon_custom_emoji_id=Icon.users,
                callback_data=f"channel_admins_list_{channel_id}",
            )
        ],
        [
            InlineKeyboardButton(
                text=Settings.templates,
                icon_custom_emoji_id=Icon.art,
                callback_data=f"tpl_ch_{channel_id}",
            )
        ],
        [
            InlineKeyboardButton(
                text=Settings.channel_settings,
                icon_custom_emoji_id=Icon.settings,
                callback_data=f"cpy_stg:c:{channel_id}:chs",
            )
        ],
        [
            InlineKeyboardButton(
                text=Settings.start_emoji,
                icon_custom_emoji_id=Icon.ok if emoji_configured else Icon.art,
                callback_data=f"cse|m|{channel_id}",
            )
        ],
        [
            InlineKeyboardButton(
                text="Автопідпис",
                icon_custom_emoji_id=Icon.sign,
                callback_data=f"auto_signature_settings_{channel_id}",
            )
        ],
    ]
    # Тривоги — лише для каналів (не для груп апруву / звичайних груп)
    if is_channel:
        keyboard.insert(
            2,
            [
                InlineKeyboardButton(
                    text=Settings.air_raid_alerts,
                    icon_custom_emoji_id=Icon.support,
                    callback_data=f"alerts_manage_{channel_id}",
                )
            ],
        )
    keyboard.extend(
        [
            [
                InlineKeyboardButton(
                    text=folder_btn_text,
                    icon_custom_emoji_id=Icon.folder,
                    callback_data=f"channel_folder_flow:{channel_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.delete_last_post,
                    callback_data=f"del_last_post:{channel_id}",
                    icon_custom_emoji_id=Icon.trash,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.deletion_log,
                    callback_data=f"del_log:{channel_id}",
                    icon_custom_emoji_id=Icon.list,
                )
            ],
            [
                InlineKeyboardButton(
                    text=del_text,
                    callback_data=f"delete_channel_{channel_id}",
                    icon_custom_emoji_id=Icon.trash,
                )
            ],
            [
                InlineKeyboardButton(
                    text=ContentPlan.to_channels_list,
                    icon_custom_emoji_id=Icon.channel,
                    callback_data="settings_channels",
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_channel_admins_list_keyboard(
    channel_id: int,
    channel_members,
    can_manage_admins: bool,
    is_superadmin: bool = False,
) -> InlineKeyboardMarkup:
    rows = []
    if is_superadmin:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Settings.add_editor,
                    callback_data=f"channel_add_editor_{channel_id}",
                icon_custom_emoji_id=Icon.add,
            )
            ]
        )
    for member in channel_members or []:
        user_id = member[0]
        role = member[1]
        username = member[2]
        first_name = member[3] or ""
        last_name = member[4] or ""
        full_name = f"{first_name} {last_name}".strip()
        display = (username or full_name or f"ID: {user_id}")[:40]
        prefix = "👑" if role == "owner" else "👤"
        if role == "admin" and can_manage_admins:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{prefix} {display}",
                        callback_data=f"channel_admin_info_{channel_id}_{user_id}",
                    icon_custom_emoji_id=Icon.doc,
                ),
                    InlineKeyboardButton(
                        text=Btn.delete, icon_custom_emoji_id=Icon.cancel,
                        callback_data=f"channel_admin_remove_{channel_id}_{user_id}",
                    ),
                ]
            )
        else:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"{prefix} {display}",
                        callback_data=f"channel_admin_info_{channel_id}_{user_id}",
                    icon_custom_emoji_id=Icon.doc,
                )
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(
                text=Folder.to_channel_settings,
                icon_custom_emoji_id=Icon.channel,
                callback_data=f"channel_settings_{channel_id}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_channel_start_emoji_keyboard(
    channel_id: int,
    has_emoji: bool,
    *,
    from_copy_manage: bool = False,
    pool_rows: list[tuple[int, str, str]] | None = None,
    mode: str = "random",
) -> InlineKeyboardMarkup:
    from database_functions.channel_start_emoji_db import (
        START_EMOJI_MODE_LABELS,
        START_EMOJI_MODES,
    )

    hub_cd = channel_hub_callback_data(channel_id, from_copy_branch=from_copy_manage)
    suf = "|cpy" if from_copy_manage else ""
    rows: list[list[InlineKeyboardButton]] = []
    entries = pool_rows or []
    if entries:
        for entry_id, _emoji_id, emoji_text in entries:
            label = (emoji_text or "емодзі").strip() or "емодзі"
            if len(label) > 12:
                label = label[:12] + "…"
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"Прибрати {label}",
                        callback_data=f"cse|d|{channel_id}|{entry_id}{suf}",
                        icon_custom_emoji_id=Icon.trash,
                    )
                ]
            )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.add_premium_emoji,
                callback_data=f"cse|a|{channel_id}{suf}",
                icon_custom_emoji_id=Icon.add,
            )
        ]
    )
    if has_emoji or entries:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Btn.clear,
                    callback_data=f"cse|x|{channel_id}{suf}",
                    icon_custom_emoji_id=Icon.trash,
                ),
            ]
        )
        mode_buttons = []
        for item in START_EMOJI_MODES:
            mode_buttons.append(
                InlineKeyboardButton(
                    text=START_EMOJI_MODE_LABELS.get(item, item),
                    callback_data=f"cse|o|{channel_id}|{item}{suf}",
                    icon_custom_emoji_id=Icon.ok if item == mode else Icon.spark,
                )
            )
        rows.append(mode_buttons[:2])
        rows.append(mode_buttons[2:])
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.to_channel,
                icon_custom_emoji_id=Icon.channel,
                callback_data=hub_cd,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_auto_signature_create_keyboard(
    channel_id: int,
    *,
    from_copy_manage: bool = False,
    manual_posting: bool = False,
    show_manual: bool = False,
) -> InlineKeyboardMarkup:
    hub_cd = channel_hub_callback_data(channel_id, from_copy_branch=from_copy_manage)
    sfx = "|cpy" if from_copy_manage else ""
    rows = [
        [
            InlineKeyboardButton(
                text=Settings.add_autosign,
                callback_data=f"auto_signature_create_{channel_id}{sfx}",
                icon_custom_emoji_id=Icon.add,
            )
        ]
    ]
    if show_manual:
        rows.append(
            [
                InlineKeyboardButton(
                    text=(
                        Settings.autosign_manual_on
                        if manual_posting
                        else Settings.autosign_manual_off
                    ),
                    callback_data=f"auto_signature_manual_{channel_id}{sfx}",
                    icon_custom_emoji_id=Icon.ok if manual_posting else Icon.cancel,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.to_channel,
                callback_data=hub_cd,
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_auto_signatures_list_keyboard(
    channel_id: int,
    signatures: list,
    *,
    from_copy_manage: bool = False,
    manual_posting: bool = False,
) -> InlineKeyboardMarkup:
    hub_cd = channel_hub_callback_data(channel_id, from_copy_branch=from_copy_manage)
    sfx = "|cpy" if from_copy_manage else ""
    rows = []
    for i, row in enumerate(signatures, start=1):
        sid = row[0]
        is_default = bool(row[6]) if len(row) > 6 else False
        # У кнопках немає HTML/premium emoji — короткі мітки; повний текст у повідомленні
        label = f"⭐ Підпис {i}" if is_default else f"Підпис {i}"
        rows.append(
            [
                InlineKeyboardButton(
                    text=label[:64],
                    callback_data=f"auto_signature_manage_{sid}{sfx}",
                    icon_custom_emoji_id=Icon.ok if is_default else Icon.sign,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.add_autosign,
                callback_data=f"auto_signature_create_{channel_id}{sfx}",
                icon_custom_emoji_id=Icon.add,
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=(
                    Settings.autosign_manual_on
                    if manual_posting
                    else Settings.autosign_manual_off
                ),
                callback_data=f"auto_signature_manual_{channel_id}{sfx}",
                icon_custom_emoji_id=Icon.ok if manual_posting else Icon.cancel,
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.to_channel,
                callback_data=hub_cd,
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_back_to_auto_signature_keyboard(
    channel_id: int, *, from_copy_manage: bool = False
) -> InlineKeyboardMarkup:
    sfx = "|cpy" if from_copy_manage else ""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Btn.back,
                    callback_data=f"auto_signature_settings_{channel_id}{sfx}",
                    icon_custom_emoji_id=Icon.back,
                )
            ]
        ]
    )


def get_auto_signature_manage_keyboard(
    signature_id: int,
    channel_id: int,
    *,
    from_copy_manage: bool = False,
    manual_posting: bool = False,
    is_default: bool = False,
) -> InlineKeyboardMarkup:
    sfx = "|cpy" if from_copy_manage else ""
    rows = [
        [
            InlineKeyboardButton(
                text=Settings.edit_text,
                callback_data=f"auto_signature_edit_{signature_id}_{channel_id}{sfx}",
                icon_custom_emoji_id=Icon.sign,
            )
        ]
    ]
    if not is_default:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Settings.autosign_make_default,
                    callback_data=f"auto_signature_default_{signature_id}_{channel_id}{sfx}",
                    icon_custom_emoji_id=Icon.ok,
                )
            ]
        )
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    text=Btn.delete,
                    callback_data=f"auto_signature_delete_{signature_id}{sfx}",
                    icon_custom_emoji_id=Icon.trash,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Btn.back,
                    callback_data=f"auto_signature_settings_{channel_id}{sfx}",
                    icon_custom_emoji_id=Icon.back,
                )
            ],
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_auto_signature_save_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=Btn.save, callback_data="auto_signature_save", icon_custom_emoji_id=Icon.ok),
                InlineKeyboardButton(text=Btn.cancel, callback_data="auto_signature_cancel", icon_custom_emoji_id=Icon.cancel),
            ]
        ]
    )


def get_settings_folders_manage_keyboard(folders) -> InlineKeyboardMarkup:
    rows = []
    for folder in folders:
        fid = folder[0]
        name = folder[1]
        cnt = folder[5] if len(folder) > 5 else 0
        display = name[:28] + "…" if len(name) > 28 else name
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{display} ({cnt})",
                    callback_data=f"settings_folder_panel:{fid}",
                icon_custom_emoji_id=Icon.doc,
            )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.create_folder,
                icon_custom_emoji_id=Icon.folder,
                callback_data="settings_folder_create",
            )
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.to_settings_short,
                icon_custom_emoji_id=Icon.settings,
                callback_data="back_to_settings",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_settings_folder_panel_keyboard(folder_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Settings.folder_channels,
                    callback_data=f"settings_folder_channels:{folder_id}",
                    icon_custom_emoji_id=Icon.channel,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.folder_copy,
                    callback_data=f"cpy_open_sf_{folder_id}",
                    icon_custom_emoji_id=Icon.copy,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.folder_copy_settings,
                    callback_data=f"cpy_stg:f:{folder_id}:sfp",
                    icon_custom_emoji_id=Icon.settings,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.folder_alerts,
                    callback_data=f"settings_folder_alerts:{folder_id}",
                    icon_custom_emoji_id=Icon.support,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.rename,
                    callback_data=f"settings_folder_rename:{folder_id}",
                    icon_custom_emoji_id=Icon.settings,
                ),
                InlineKeyboardButton(
                    text=Btn.delete,
                    callback_data=f"settings_folder_delete:{folder_id}",
                    icon_custom_emoji_id=Icon.cancel,
                ),
            ],
            [
                InlineKeyboardButton(
                    text=Settings.clone_folder,
                    callback_data=f"settings_folder_clone:{folder_id}",
                    icon_custom_emoji_id=Icon.copy,
                ),
                InlineKeyboardButton(
                    text=Settings.merge_folder,
                    callback_data=f"settings_folder_merge:{folder_id}",
                    icon_custom_emoji_id=Icon.folder,
                ),
            ],
            [
                InlineKeyboardButton(
                    text=Settings.folder_editors,
                    callback_data=f"settings_folder_editors:{folder_id}",
                    icon_custom_emoji_id=Icon.users,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.delete_last_folder,
                    callback_data=f"del_last_folder:{folder_id}",
                    icon_custom_emoji_id=Icon.trash,
                )
            ],
            [
                InlineKeyboardButton(
                    text=Settings.to_folders,
                    callback_data="settings_folders_manage",
                    icon_custom_emoji_id=Icon.folder,
                )
            ],
        ]
    )


def get_folder_alerts_pick_keyboard(
    folder_id: int, channel_rows: list
) -> InlineKeyboardMarkup:
    """Список каналів папки → alerts_manage_{cid}."""
    rows: list[list[InlineKeyboardButton]] = []
    for ch in channel_rows:
        cid = ch[1]
        title = (ch[2] or str(cid))[:40]
        ctype = ch[5] if len(ch) > 5 and ch[5] else "channel"
        if ctype != "channel":
            continue
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"🚨 {title}",
                    callback_data=f"alerts_manage_{cid}",
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text=Settings.to_folders,
                icon_custom_emoji_id=Icon.back,
                callback_data=f"settings_folder_panel:{folder_id}",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
