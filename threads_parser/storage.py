"""SQLite: дедуплікація, черга на обробку, журнал запитів для ліміту."""
import json
import sqlite3
import time
from pathlib import Path


class Storage:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS posts(
                id TEXT PRIMARY KEY, username TEXT, query TEXT, published_at TEXT,
                data TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new',
                created_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS ix_posts_status ON posts(status, created_at);
            CREATE TABLE IF NOT EXISTS requests(account TEXT, ts REAL);
        """)

    def exists(self, post_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone() is not None

    def add(self, post) -> bool:
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO posts(id,username,query,published_at,data,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (post.id, post.author.username, post.query,
                 post.published_at.isoformat() if post.published_at else None,
                 json.dumps(post.to_dict(), ensure_ascii=False), time.time()))
        return cur.rowcount == 1

    def pending(self, limit: int = 100) -> list[dict]:
        rows = self.db.execute(
            "SELECT data FROM posts WHERE status='new' ORDER BY created_at LIMIT ?", (limit,))
        return [json.loads(r["data"]) for r in rows]

    def mark(self, post_id: str, status: str) -> None:
        with self.db:
            self.db.execute("UPDATE posts SET status=? WHERE id=?", (status, post_id))

    def requests_last_day(self, account: str) -> int:
        since = time.time() - 86400
        with self.db:
            self.db.execute("DELETE FROM requests WHERE ts<?", (since,))
        return self.db.execute("SELECT COUNT(*) FROM requests WHERE account=?",
                               (account,)).fetchone()[0]

    def log_request(self, account: str) -> None:
        with self.db:
            self.db.execute("INSERT INTO requests VALUES(?,?)", (account, time.time()))

    def close(self) -> None:
        self.db.close()
