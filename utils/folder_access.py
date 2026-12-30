"""Доступ до папки: власник або редактор. Дані копії завжди під власником."""

from __future__ import annotations

from database_functions.channels_db import get_channel_by_id, get_user_channel_role
from database_functions.folder_editors_db import is_folder_editor, list_folders_for_editor
from database_functions.folders_db import get_folder_by_id, get_user_folders


def folder_owner_id(folder_id: int) -> int | None:
    row = get_folder_by_id(int(folder_id))
    if not row:
        return None
    active = int(row[4]) if len(row) > 4 and row[4] is not None else 1
    if not active:
        return None
    return int(row[2])


def user_owns_folder(user_id: int, folder_id: int) -> bool:
    owner = folder_owner_id(folder_id)
    return bool(owner and int(user_id) == int(owner))


def user_can_operate_folder(user_id: int, folder_id: int) -> bool:
    if not user_id or not folder_id:
        return False
    if user_owns_folder(user_id, folder_id):
        return True
    return is_folder_editor(int(folder_id), int(user_id))


def accessible_folders(user_id: int, only_active: bool = True) -> list:
    own = list(get_user_folders(int(user_id), only_active=only_active) or [])
    seen = {int(f[0]) for f in own}
    for folder_id in list_folders_for_editor(int(user_id)):
        if int(folder_id) in seen:
            continue
        row = get_folder_by_id(int(folder_id))
        if not row:
            continue
        active = int(row[4]) if len(row) > 4 and row[4] is not None else 1
        if only_active and not active:
            continue
        own.append(row)
        seen.add(int(folder_id))
    return own


def channel_folder_id(channel_id: int) -> int | None:
    row = get_channel_by_id(int(channel_id))
    if not row:
        return None
    if len(row) > 11 and row[11] is not None:
        return int(row[11])
    return None


def user_can_operate_channel(user_id: int, channel_id: int) -> bool:
    if get_user_channel_role(int(user_id), int(channel_id)):
        return True
    folder_id = channel_folder_id(channel_id)
    return bool(folder_id and user_can_operate_folder(int(user_id), folder_id))


def channel_data_user_id(actor_id: int, channel_id: int) -> int | None:
    return scope_data_user_id(int(actor_id), "channel", int(channel_id))


def scope_data_user_id(actor_id: int, scope_type: str, scope_id: int) -> int | None:
    """user_id власника даних копії, якщо актор може керувати областю."""
    actor = int(actor_id)
    sid = int(scope_id)
    st = str(scope_type or "")
    if st in ("folder", "f"):
        if not user_can_operate_folder(actor, sid):
            return None
        return folder_owner_id(sid)
    if st in ("channel", "c"):
        if not user_can_operate_channel(actor, sid):
            return None
        folder_id = channel_folder_id(sid)
        if folder_id:
            owner = folder_owner_id(folder_id)
            if owner:
                return owner
        row = get_channel_by_id(sid)
        if row and len(row) > 6 and row[6] is not None:
            return int(row[6])
        return actor
    return None


def actor_has_editor_workspace(user_id: int) -> bool:
    return bool(list_folders_for_editor(int(user_id)))
