"""Watermark inline keyboards (markup only). Callbacks use pipe (wm|...) for negative ids."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from texts import Btn, Watermark
from utils.ui_emoji import Icon

WM_POSITIONS = [
    ("ВЛ", "top-left"),
    ("ВЦ", "top-center"),
    ("ВП", "top-right"),
    ("ЦЛ", "center-left"),
    ("Ц", "center"),
    ("ЦП", "center-right"),
    ("НЛ", "bottom-left"),
    ("НЦ", "bottom-center"),
    ("НП", "bottom-right"),
]


def _cid(channel_id) -> str:
    return str(channel_id)


def get_watermark_management_keyboard(
    channel_id,
    donor_id: str,
    folder_id: int,
    has_watermark: bool,
    back_callback: str | None = None,
    back_text: str | None = None,
) -> InlineKeyboardMarkup:
    cid, did, fid = _cid(channel_id), donor_id, folder_id
    rows: list[list[InlineKeyboardButton]] = []
    if has_watermark:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Watermark.settings,
                    callback_data=f"wm|e|{cid}|{did}|{fid}",
                    icon_custom_emoji_id=Icon.settings,
                ),
                InlineKeyboardButton(
                    text=Watermark.change_image,
                    callback_data=f"wm|img|{cid}|{did}|{fid}",
                    icon_custom_emoji_id=Icon.refresh,
                ),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    text=Watermark.delete,
                    callback_data=f"wm|d|{cid}|{did}|{fid}",
                    icon_custom_emoji_id=Icon.trash,
                )
            ]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text=Watermark.add,
                    callback_data=f"wm|a|{cid}|{did}|{fid}",
                    icon_custom_emoji_id=Icon.add,
                )
            ]
        )
    if back_callback:
        rows.append(
            [
                InlineKeyboardButton(
                    text=back_text or Watermark.to_channel,
                    callback_data=back_callback,
                    icon_custom_emoji_id=Icon.back,
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_watermark_upload_cancel_keyboard(
    channel_id, donor_id: str, folder_id: int
) -> InlineKeyboardMarkup:
    cid, did, fid = _cid(channel_id), donor_id, folder_id
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Btn.cancel,
                    icon_custom_emoji_id=Icon.cancel,
                    callback_data=f"wm|m|{cid}|{did}|{fid}",
                )
            ]
        ]
    )


def get_watermark_confirm_delete_keyboard(
    channel_id, donor_id: str, folder_id: int
) -> InlineKeyboardMarkup:
    cid, did, fid = _cid(channel_id), donor_id, folder_id
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=Watermark.yes_delete,
                    callback_data=f"wm|dc|{cid}|{did}|{fid}",
                    icon_custom_emoji_id=Icon.trash,
                ),
                InlineKeyboardButton(
                    text=Watermark.no,
                    callback_data=f"wm|m|{cid}|{did}|{fid}",
                    icon_custom_emoji_id=Icon.cancel,
                ),
            ]
        ]
    )


def get_watermark_settings_keyboard(
    channel_id,
    donor_id: str,
    folder_id: int,
    position: str = "bottom-right",
    size_percent: int = 50,
    opacity: int = 100,
    indent: int = 0,
) -> InlineKeyboardMarkup:
    cid, did, fid = _cid(channel_id), donor_id, folder_id
    pos_rows: list[list[InlineKeyboardButton]] = []
    buf: list[InlineKeyboardButton] = []
    for label, pos in WM_POSITIONS:
        buf.append(
            InlineKeyboardButton(
                text=label,
                callback_data=f"wm|p|{cid}|{did}|{fid}|{pos}",
                icon_custom_emoji_id=Icon.ok if pos == position else Icon.pin,
            )
        )
        if len(buf) == 3:
            pos_rows.append(buf)
            buf = []
    if buf:
        pos_rows.append(buf)

    size_row = [
        InlineKeyboardButton(
            text=f"{s}%",
            callback_data=f"wm|sz|{cid}|{did}|{fid}|{s}",
            icon_custom_emoji_id=Icon.ok if s == size_percent else Icon.doc,
        )
        for s in (25, 40, 50, 60, 75)
    ]
    op_row = [
        InlineKeyboardButton(
            text=f"{o}%",
            callback_data=f"wm|op|{cid}|{did}|{fid}|{o}",
            icon_custom_emoji_id=Icon.ok if o == opacity else Icon.doc,
        )
        for o in (30, 50, 70, 100)
    ]
    ind_row = [
        InlineKeyboardButton(
            text=f"{i}px",
            callback_data=f"wm|in|{cid}|{did}|{fid}|{i}",
            icon_custom_emoji_id=Icon.ok if i == indent else Icon.doc,
        )
        for i in (0, 10, 20, 30)
    ]

    return InlineKeyboardMarkup(
        inline_keyboard=[
            *pos_rows,
            size_row,
            op_row,
            ind_row,
            [
                InlineKeyboardButton(
                    text=Watermark.save,
                    callback_data=f"wm|sv|{cid}|{did}|{fid}",
                    icon_custom_emoji_id=Icon.ok,
                ),
                InlineKeyboardButton(
                    text=Btn.back,
                    callback_data=f"wm|m|{cid}|{did}|{fid}",
                    icon_custom_emoji_id=Icon.back,
                ),
            ],
        ]
    )


def get_post_watermark_settings_keyboard(
    post_id: int,
    position: str = "bottom-right",
    size_percent: int = 50,
    opacity: int = 100,
    indent: int = 0,
    disabled: bool = False,
    video_enabled: bool = True,
) -> InlineKeyboardMarkup:
    """Per-post watermark UI (create-post / content-plan), callbacks post_wm_*."""
    return _post_watermark_settings_keyboard(
        post_id=post_id,
        position=position,
        size_percent=size_percent,
        opacity=opacity,
        indent=indent,
        disabled=disabled,
        video_enabled=video_enabled,
        prefix="post_wm",
    )


def get_mirror_post_watermark_settings_keyboard(
    pk: int,
    position: str = "bottom-right",
    size_percent: int = 50,
    opacity: int = 100,
    indent: int = 0,
    disabled: bool = False,
    video_enabled: bool = True,
) -> InlineKeyboardMarkup:
    """Approve-chat per-copy watermark UI, callbacks cpymwm*."""
    return _post_watermark_settings_keyboard(
        post_id=pk,
        position=position,
        size_percent=size_percent,
        opacity=opacity,
        indent=indent,
        disabled=disabled,
        video_enabled=video_enabled,
        prefix="cpymwm",
    )


def _post_watermark_settings_keyboard(
    *,
    post_id: int,
    position: str,
    size_percent: int,
    opacity: int,
    indent: int,
    disabled: bool,
    video_enabled: bool,
    prefix: str,
) -> InlineKeyboardMarkup:
    # create/plan: post_wm_*; mirror approve: cpymwm*
    if prefix == "cpymwm":
        vid_cb = f"cpymwmvid_{post_id}"
        pos_cb = lambda pos: f"cpymwmpos_{pos}_{post_id}"
        size_cb = lambda size: f"cpymwmsize_{size}_{post_id}"
        op_cb = lambda op: f"cpymwmop_{op}_{post_id}"
        ind_cb = lambda ind: f"cpymwmind_{ind}_{post_id}"
        tog_cb = f"cpymwmtog_{post_id}"
        reset_cb = f"cpymwmreset_{post_id}"
        back_cb = f"cpymwmback_{post_id}"
    else:
        vid_cb = f"post_wm_vid_{post_id}"
        pos_cb = lambda pos: f"post_wm_pos_{pos}_{post_id}"
        size_cb = lambda size: f"post_wm_size_{size}_{post_id}"
        op_cb = lambda op: f"post_wm_opacity_{op}_{post_id}"
        ind_cb = lambda ind: f"post_wm_indent_{ind}_{post_id}"
        tog_cb = f"post_wm_toggle_{post_id}"
        reset_cb = f"post_wm_reset_{post_id}"
        back_cb = f"post_wm_back_{post_id}"

    keyboard: list = []
    video_label = (
        "Водянка на відео: увімкнено"
        if video_enabled
        else "Водянка на відео: вимкнено"
    )
    keyboard.append(
        [
            InlineKeyboardButton(
                text=video_label,
                callback_data=vid_cb,
                icon_custom_emoji_id=Icon.ok if video_enabled else Icon.cancel,
            )
        ]
    )
    keyboard.append(
        [InlineKeyboardButton(text="— Позиція (лише цей пост) —", callback_data="ignore")]
    )
    pos_labels = {pos: label for label, pos in WM_POSITIONS}
    for row in (
        ["top-left", "top-center", "top-right"],
        ["center-left", "center", "center-right"],
        ["bottom-left", "bottom-center", "bottom-right"],
    ):
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=pos_labels.get(pos, pos),
                    callback_data=pos_cb(pos),
                    icon_custom_emoji_id=Icon.ok if pos == position else Icon.pin,
                )
                for pos in row
            ]
        )
    keyboard.append(
        [InlineKeyboardButton(text=f"— Розмір: {size_percent}% —", callback_data="ignore")]
    )
    size_buttons = [
        InlineKeyboardButton(
            text=f"{size}%",
            callback_data=size_cb(size),
            icon_custom_emoji_id=Icon.ok if size == size_percent else Icon.doc,
        )
        for size in (10, 15, 25, 50, 75, 100)
    ]
    keyboard.append(size_buttons[:3])
    keyboard.append(size_buttons[3:])
    keyboard.append(
        [InlineKeyboardButton(text=f"— Прозорість: {opacity}% —", callback_data="ignore")]
    )
    opacity_buttons = [
        InlineKeyboardButton(
            text=f"{op}%",
            callback_data=op_cb(op),
            icon_custom_emoji_id=Icon.ok if op == opacity else Icon.doc,
        )
        for op in (25, 50, 75, 100)
    ]
    keyboard.append(opacity_buttons)
    keyboard.append(
        [InlineKeyboardButton(text=f"— Відступ: {indent}px —", callback_data="ignore")]
    )
    indent_buttons = [
        InlineKeyboardButton(
            text=f"{ind}px",
            callback_data=ind_cb(ind),
            icon_custom_emoji_id=Icon.ok if ind == indent else Icon.doc,
        )
        for ind in (0, 10, 20, 30)
    ]
    keyboard.append(indent_buttons)
    keyboard.append(
        [
            InlineKeyboardButton(
                text="Увімкнути для поста" if disabled else "Вимкнути для поста",
                callback_data=tog_cb,
                icon_custom_emoji_id=Icon.ok if disabled else Icon.cancel,
            )
        ]
    )
    keyboard.append(
        [
            InlineKeyboardButton(
                text="Стандарт каналу",
                callback_data=reset_cb,
                icon_custom_emoji_id=Icon.refresh,
            )
        ]
    )
    keyboard.append(
        [
            InlineKeyboardButton(
                text="Назад до поста",
                callback_data=back_cb,
                icon_custom_emoji_id=Icon.back,
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=keyboard)
