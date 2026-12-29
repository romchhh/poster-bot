from datetime import datetime
from database_functions.connection import conn, cursor


def create_folders_table():
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS folders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            folder_name TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            created_date TEXT NOT NULL,
            is_active INTEGER DEFAULT 1,
            channels_count INTEGER DEFAULT 0
        )
    ''')
    conn.commit()


def add_folder(folder_name: str, user_id: int):
    cursor.execute(
        "SELECT id FROM folders WHERE folder_name = ? AND user_id = ? AND is_active = 1",
        (folder_name, user_id)
    )
    existing = cursor.fetchone()
    
    if existing:
        return None
    
    current_date = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    cursor.execute('''
        INSERT INTO folders (folder_name, user_id, created_date, is_active, channels_count)
        VALUES (?, ?, ?, 1, 0)
    ''', (folder_name, user_id, current_date))
    conn.commit()
    return cursor.lastrowid


def get_folder_by_id(folder_id: int):
    cursor.execute("SELECT * FROM folders WHERE id = ?", (folder_id,))
    return cursor.fetchone()


def get_user_folders(user_id: int, only_active: bool = True):
    if only_active:
        cursor.execute(
            "SELECT * FROM folders WHERE user_id = ? AND is_active = 1 ORDER BY created_date DESC",
            (user_id,)
        )
    else:
        cursor.execute(
            "SELECT * FROM folders WHERE user_id = ? ORDER BY created_date DESC",
            (user_id,)
        )
    return cursor.fetchall()


def update_folder_name(folder_id: int, new_name: str):
    cursor.execute(
        "UPDATE folders SET folder_name = ? WHERE id = ?",
        (new_name, folder_id)
    )
    conn.commit()
    return cursor.rowcount > 0


def delete_folder(folder_id: int):
    cursor.execute("UPDATE folders SET is_active = 0 WHERE id = ?", (folder_id,))
    conn.commit()
    return cursor.rowcount > 0


def update_channels_count(folder_id: int):
    from database_functions.channels_db import ensure_folder_channels_table

    ensure_folder_channels_table()
    cursor.execute('''
        UPDATE folders 
        SET channels_count = (
            SELECT COUNT(*)
            FROM channels
            WHERE is_active = 1
              AND (
                folder_id = ?
                OR channel_id IN (SELECT channel_id FROM folder_channels WHERE folder_id = ?)
              )
        )
        WHERE id = ?
    ''', (folder_id, folder_id, folder_id))
    conn.commit()


def check_folder_exists(folder_name: str, user_id: int):
    cursor.execute(
        "SELECT id FROM folders WHERE folder_name = ? AND user_id = ? AND is_active = 1",
        (folder_name, user_id)
    )
    return cursor.fetchone() is not None


def clone_folder(
    source_folder_id: int,
    user_id: int,
    new_name: str | None = None,
    *,
    move_channels: bool = False,
) -> tuple[int | None, str | None]:
    """Clone folder name/structure. Optionally move channels into the clone (single folder_id)."""
    src = get_folder_by_id(int(source_folder_id))
    if not src or int(src[2]) != int(user_id) or not int(src[4] if len(src) > 4 else 1):
        return None, "Папку не знайдено."
    base = (new_name or f"{src[1]} (копія)").strip()[:80]
    name = base
    n = 2
    while check_folder_exists(name, user_id):
        name = f"{base} {n}"[:80]
        n += 1
    new_id = add_folder(name, user_id)
    if not new_id:
        return None, "Не вдалося створити папку."
    if move_channels:
        from database_functions.channels_db import get_channels_by_folder, set_channel_folder

        for row in get_channels_by_folder(int(source_folder_id), only_active=True):
            set_channel_folder(int(row[1]), int(new_id))
        update_channels_count(int(source_folder_id))
        update_channels_count(int(new_id))
    return int(new_id), None


def merge_folders_into(
    user_id: int,
    source_folder_ids: list[int],
    *,
    target_folder_id: int | None = None,
    new_name: str | None = None,
) -> tuple[int | None, str | None]:
    """Merge channels from source folders into target (or a new folder). Soft-deletes empty sources."""
    from database_functions.channels_db import get_channels_by_folder, set_channel_folder

    sources = []
    for fid in source_folder_ids:
        f = get_folder_by_id(int(fid))
        if not f or int(f[2]) != int(user_id):
            return None, f"Немає доступу до папки {fid}."
        sources.append(int(fid))
    if not sources:
        return None, "Немає джерел."

    if target_folder_id is not None:
        tgt = get_folder_by_id(int(target_folder_id))
        if not tgt or int(tgt[2]) != int(user_id):
            return None, "Цільову папку не знайдено."
        dest = int(target_folder_id)
    else:
        name = (new_name or "Злита папка").strip()[:80]
        if check_folder_exists(name, user_id):
            name = f"{name} {datetime.now().strftime('%H%M%S')}"
        dest = add_folder(name, user_id)
        if not dest:
            return None, "Не вдалося створити цільову папку."
        dest = int(dest)

    for fid in sources:
        if fid == dest:
            continue
        for row in get_channels_by_folder(fid, only_active=True):
            set_channel_folder(int(row[1]), dest)
        update_channels_count(fid)
        left = get_channels_by_folder(fid, only_active=True)
        if not left:
            delete_folder(fid)
    update_channels_count(dest)
    return dest, None
