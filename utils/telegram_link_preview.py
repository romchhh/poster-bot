"""Вимкнене превʼю посилань для Bot API.

`disable_web_page_preview` прибрано з актуальних методів sendMessage /
editMessageText. Робочий параметр — `link_preview_options.is_disabled`.
"""

from aiogram.types import LinkPreviewOptions

LINK_PREVIEW_DISABLED = LinkPreviewOptions(is_disabled=True)
