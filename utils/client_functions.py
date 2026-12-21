from utils.ui_emoji import E
from aiogram import Bot
from aiogram.types import Chat, ChatAdministratorRights
import asyncio
import re

# Людські назви прав — у повідомленнях ніколи не показуємо сирі can_* ключі.
_PERM_LABELS_UK = {
    "can_post_messages": "Публікувати повідомлення",
    "can_edit_messages": "Редагувати повідомлення",
    "can_delete_messages": "Видаляти повідомлення",
}


def chat_admin_rights(**overrides) -> ChatAdministratorRights:
    """Зібрати ChatAdministratorRights сумісно з різними версіями Bot API / aiogram.

    У aiogram 3.34+ обовʼязкове поле ``can_send_welcome_messages``; нові обовʼязкові
    прапорці теж заповнюємо False, щоб меню додавання каналу не падало.
    """
    data = {
        "is_anonymous": False,
        "can_manage_chat": False,
        "can_delete_messages": False,
        "can_manage_video_chats": False,
        "can_restrict_members": False,
        "can_promote_members": False,
        "can_change_info": False,
        "can_invite_users": False,
        "can_post_stories": False,
        "can_edit_stories": False,
        "can_delete_stories": False,
        "can_send_welcome_messages": False,
    }
    data.update(overrides)
    fields = getattr(ChatAdministratorRights, "model_fields", {}) or {}
    payload = {}
    for name, field in fields.items():
        if name in data:
            payload[name] = data[name]
        elif field.is_required():
            payload[name] = False
    return ChatAdministratorRights(**payload)


def channel_bot_admin_rights() -> ChatAdministratorRights:
    """Мінімум для каналу: лише «Керувати повідомленнями» (пост / ред. / вид.)."""
    return chat_admin_rights(
        can_manage_chat=True,
        can_delete_messages=True,
        can_post_messages=True,
        can_edit_messages=True,
        can_send_welcome_messages=False,
    )


def group_bot_admin_rights() -> ChatAdministratorRights:
    """Мінімум для групи: адмін + видалення (редагування/постинг своїх повідомлень)."""
    return chat_admin_rights(
        can_manage_chat=True,
        can_delete_messages=True,
        can_pin_messages=False,
        can_send_welcome_messages=False,
    )


def channel_user_admin_rights() -> ChatAdministratorRights:
    """Користувач має бути адміном каналу з правом призначати бота."""
    rights = channel_bot_admin_rights()
    return rights.model_copy(update={"can_promote_members": True, "can_invite_users": True})


def group_user_admin_rights() -> ChatAdministratorRights:
    rights = group_bot_admin_rights()
    return rights.model_copy(update={"can_promote_members": True, "can_invite_users": True})


def _enum_value(value) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value) or "")


def _member_status(member) -> str:
    return _enum_value(getattr(member, "status", ""))


def _chat_type_value(chat_or_type) -> str:
    raw = getattr(chat_or_type, "type", chat_or_type)
    return _enum_value(raw)


def _right_granted(member, name: str) -> bool:
    """Право зараховується лише коли Telegram явно повернув True."""
    return getattr(member, name, None) is True


def _missing_rights_for_chat(chat_type: str, member) -> list[str]:
    if _member_status(member) == "creator":
        return []
    missing: list[str] = []
    if _chat_type_value(chat_type) == "channel":
        needed = ("can_post_messages", "can_edit_messages", "can_delete_messages")
    else:
        # У групах can_post/can_edit не застосовуються — потрібне видалення повідомлень.
        needed = ("can_delete_messages",)
    for perm in needed:
        if not _right_granted(member, perm):
            missing.append(_PERM_LABELS_UK[perm])
    return missing


async def _bot_user_id(bot: Bot) -> int:
    if getattr(bot, "id", None):
        return int(bot.id)
    me = await bot.get_me()
    return int(me.id)


async def check_bot_permissions(bot: Bot, chat_id: int) -> dict:
    """
    Перевіряє права бота в каналі/групі
    Повертає словник з інформацією про права
    """
    from aiogram.exceptions import TelegramBadRequest

    last_error: dict | None = None
    bot_id = await _bot_user_id(bot)
    # Після вибору чату Telegram інколи ще не встигає видати адмінку / права.
    for attempt in range(4):
        try:
            chat = await bot.get_chat(chat_id)
            bot_member = await bot.get_chat_member(chat_id, bot_id)
            status = _member_status(bot_member)

            if status not in ("administrator", "creator"):
                last_error = {
                    "has_all_permissions": False,
                    "missing_permissions": ["Бот не є адміністратором"],
                    "is_admin": False,
                }
                if attempt < 3:
                    await asyncio.sleep(0.6)
                    continue
                return last_error

            missing_permissions = _missing_rights_for_chat(chat.type, bot_member)
            if missing_permissions and attempt < 3:
                await asyncio.sleep(0.6)
                continue

            return {
                "has_all_permissions": not missing_permissions,
                "missing_permissions": missing_permissions,
                "is_admin": True,
            }

        except TelegramBadRequest as e:
            error_message = str(e)
            print(f"❌ Помилка перевірки прав: {error_message}")
            low = error_message.lower()

            if "member list is inaccessible" in low or "chat_admin_required" in low:
                last_error = {
                    "has_all_permissions": False,
                    "missing_permissions": [
                        "Бот не є адміністратором або не має доступу до списку учасників"
                    ],
                    "is_admin": False,
                    "error_type": "member_list_inaccessible",
                }
            elif "chat not found" in low:
                last_error = {
                    "has_all_permissions": False,
                    "missing_permissions": ["Канал не знайдено"],
                    "is_admin": False,
                    "error_type": "chat_not_found",
                }
            else:
                last_error = {
                    "has_all_permissions": False,
                    "missing_permissions": [f"Помилка перевірки прав: {error_message}"],
                    "is_admin": False,
                    "error_type": "unknown",
                }
            if attempt < 3:
                await asyncio.sleep(0.6)
                continue
            return last_error

        except Exception as e:
            print(f"❌ Помилка перевірки прав бота: {e}")
            last_error = {
                "has_all_permissions": False,
                "missing_permissions": ["Помилка перевірки прав"],
                "is_admin": False,
                "error_type": "unknown",
            }
            if attempt < 3:
                await asyncio.sleep(0.6)
                continue
            return last_error

    return last_error or {
        "has_all_permissions": False,
        "missing_permissions": ["Помилка перевірки прав"],
        "is_admin": False,
        "error_type": "unknown",
    }


async def get_bot_username_for_tme(bot: Bot) -> str | None:
    """Username бота для посилань виду https://t.me/<username>/… (без @)."""
    me = await bot.get_me()
    u = getattr(me, "username", None)
    if not u:
        return None
    clean = str(u).strip().lstrip("@")
    return clean or None


def get_chat_link(chat: Chat) -> str:
    """Генерує посилання на канал/групу"""
    if chat.username:
        return f"https://t.me/{chat.username}"
    else:
        # Для приватних каналів/груп використовуємо правильний формат
        # Видаляємо префікс -100 якщо він є
        chat_id_str = str(chat.id)
        if chat_id_str.startswith('-100'):
            chat_id_for_link = chat_id_str[4:]  # Видаляємо -100
        else:
            chat_id_for_link = str(abs(chat.id))
        return f"https://t.me/c/{chat_id_for_link}/1"


def get_permission_check_message(chat_title: str, chat_link: str, 
                                 permission_result: dict) -> str:
    """Генерує повідомлення про результат перевірки прав"""
    if not permission_result['is_admin']:
        return (
            f"❌ <b>Бот не є адміністратором!</b>\n\n"
            f"📺 Канал: <a href=\"{chat_link}\">{chat_title}</a>\n\n"
            f"⚠️ Додайте бота як адміністратора і увімкніть лише:\n"
            f"• Керувати повідомленнями (публікація, редагування, видалення)"
        )
    else:
        missing = permission_result['missing_permissions']
        permissions_text = '\n'.join([f"• {perm}" for perm in missing])
        return (
            f"{E.warn} <b>Недостатньо прав!</b>\n\n"
            f"📺 Канал: <a href=\"{chat_link}\">{chat_title}</a>\n\n"
            f"❌ Відсутні права:\n{permissions_text}\n\n"
            f"Надайте боту всі необхідні права адміністратора."
        )


async def delete_discussion_message_with_delay(bot, discussion_group_id: int, delay_seconds: int):
    """Заглушка для контент-плану; повну логіку можна додати за потреби."""
    _ = (bot, discussion_group_id, delay_seconds)
    pass

