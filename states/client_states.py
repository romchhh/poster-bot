from aiogram.fsm.state import State, StatesGroup


class AddChannelStates(StatesGroup):
    waiting_for_folder_choice = State()
    waiting_for_new_folder_name = State()
    channel_data_stored = State()


class PostSearch(StatesGroup):
    waiting_query = State()


class PostCreation(StatesGroup):
    waiting_for_content = State()  # Очікування контенту (текст/медіа)
    editing_post = State()  # Редагування поста
    waiting_for_text = State()  # Очікування тексту
    waiting_for_media = State()  # Очікування медіа
    waiting_for_url_buttons = State()  # Очікування URL кнопок
    waiting_for_schedule_time = State()  # Очікування часу планування
    waiting_for_link_replace = State()  # Заміна посилання в пості
    waiting_for_reply = State()  # Пост, на який відповісти
    waiting_for_image_prompt = State()  # Опис для генерації зображення
    waiting_for_ai_source = State()  # Текст або тема для AI-сценарію
    selecting_channels = State()  # Вибір каналів для публікації


class ContentPlan(StatesGroup):
    selecting_channel = State()
    viewing_calendar = State()
    viewing_date = State()
    viewing_post = State()
    editing_post_time_date = State()
    editing_post_time_hour = State()


class AutoSignatureSettings(StatesGroup):
    waiting_for_text = State()
    confirming_save = State()


class ChannelStartEmojiSettings(StatesGroup):
    waiting_for_emoji = State()


class WatermarkStates(StatesGroup):
    waiting_for_watermark_image = State()


class SettingsFolders(StatesGroup):
    waiting_new_folder_name = State()
    waiting_rename_folder = State()
    waiting_merge_sources = State()
    waiting_folder_editor_id = State()
    waiting_token_transfer = State()


class ChannelEditorsSettings(StatesGroup):
    waiting_for_editor_identifier = State()
    waiting_for_editor_add_confirm = State()


class TemplateMediaStates(StatesGroup):
    waiting_key = State()
    waiting_media = State()


class MirrorApproveExtras(StatesGroup):
    waiting_reply_link = State()
    waiting_url_buttons = State()
    waiting_image_query = State()


class PostEditing(StatesGroup):
    waiting_for_forwarded_post = State()  # Очікує переслане повідомлення
    editing_post = State()               # Редактор контенту
    waiting_for_text = State()           # Очікує новий текст
    waiting_for_media = State()          # Очікує нове медіа
    waiting_for_url_buttons = State()    # Очікує URL-кнопки
    confirming_edit = State()            # Підтвердження відправки змін


class CopySetup(StatesGroup):
    """Копіювання: вибір scope, група-отримувач (також реєструється в SkyPost для постингу)."""
    selecting_scope = State()
    waiting_for_destination_group = State()
    waiting_for_news_chat = State()
    waiting_for_rss_chat = State()
    waiting_for_threads_chat = State()
    waiting_for_threads_keywords = State()
    waiting_for_threads_topics = State()
    waiting_for_threads_profiles = State()
    waiting_for_threads_stopwords = State()
    waiting_for_donor_link = State()
    managing = State()
    news_geos = State()
    rss_sources = State()
    threads_config = State()


class CopyMirrorCrosspost(StatesGroup):
    picking_channels = State()


class CopyMirrorReplaceMedia(StatesGroup):
    waiting_for_photo = State()


class CopyMirrorPublishedManage(StatesGroup):
    waiting_for_text = State()
    waiting_for_media = State()


class CopyChannelSettings(StatesGroup):
    waiting_for_blacklist_word = State()
    waiting_for_donor_blacklist_word = State()


class AutolinkSetup(StatesGroup):
    waiting_name = State()
    waiting_url = State()
    waiting_phrases = State()
    waiting_extra_phrase = State()
    waiting_preview = State()


class ChatGPTStates(StatesGroup):
    hub = State()
    chatting = State()
    waiting_prompt_title = State()
    waiting_prompt_body = State()
    waiting_save_from_reply = State()


class AlertsStates(StatesGroup):
    waiting_start_text = State()
    waiting_end_text = State()
    waiting_direction_text = State()
    waiting_collection_text = State()
    waiting_yellow_text = State()
    waiting_red_text = State()
