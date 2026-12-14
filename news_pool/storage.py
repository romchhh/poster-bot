"""SQLite-сховище: стан стрічок, «бачені» URL, статті, події (stories), доставки."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional, Sequence

from .models import Article, dt_to_str, str_to_dt, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS feed_state(
    feed_url TEXT PRIMARY KEY, source_id TEXT, etag TEXT, last_modified TEXT,
    last_ok_at TEXT, last_error TEXT, fails INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS source_state(
    source_id TEXT PRIMARY KEY, primed INTEGER DEFAULT 0,
    discovered_feeds TEXT DEFAULT '[]', discovered_at TEXT
);
CREATE TABLE IF NOT EXISTS seen(
    canonical_url TEXT PRIMARY KEY, source_id TEXT, status TEXT, seen_at TEXT
);
CREATE TABLE IF NOT EXISTS stories(
    id TEXT PRIMARY KEY, title TEXT, created_at TEXT, parent_story_id TEXT
);
CREATE TABLE IF NOT EXISTS articles(
    id TEXT PRIMARY KEY, canonical_url TEXT UNIQUE, source_id TEXT, story_id TEXT,
    status TEXT, is_partial INTEGER, published_at TEXT, discovered_at TEXT,
    fp TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS ix_articles_story ON articles(story_id);
CREATE INDEX IF NOT EXISTS ix_articles_disc ON articles(discovered_at);
CREATE TABLE IF NOT EXISTS subscribers(
    id TEXT PRIMARY KEY, since TEXT
);
CREATE TABLE IF NOT EXISTS deliveries(
    subscriber_id TEXT, article_id TEXT, story_id TEXT, delivered_at TEXT,
    PRIMARY KEY(subscriber_id, article_id)
);
CREATE INDEX IF NOT EXISTS ix_deliv_story ON deliveries(subscriber_id, story_id);
"""


class Storage:
    """Синхронне ядро; сервіс викликає його через asyncio.to_thread."""

    def __init__(self, path: str = "news_pool.db"):
        self.path = path
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.execute("PRAGMA busy_timeout=5000")
            self._db.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---------- стан стрічок ----------
    def get_feed_state(self, feed_url: str) -> Optional[sqlite3.Row]:
        with self._lock:
            return self._db.execute("SELECT * FROM feed_state WHERE feed_url=?", (feed_url,)).fetchone()

    def save_feed_ok(self, feed_url: str, source_id: str, etag: str | None, last_modified: str | None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO feed_state(feed_url,source_id,etag,last_modified,last_ok_at,last_error,fails) "
                "VALUES(?,?,?,?,?,NULL,0) ON CONFLICT(feed_url) DO UPDATE SET etag=excluded.etag, "
                "last_modified=excluded.last_modified, last_ok_at=excluded.last_ok_at, last_error=NULL, fails=0",
                (feed_url, source_id, etag, last_modified, dt_to_str(utcnow())))

    def save_feed_error(self, feed_url: str, source_id: str, error: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO feed_state(feed_url,source_id,last_error,fails) VALUES(?,?,?,1) "
                "ON CONFLICT(feed_url) DO UPDATE SET last_error=excluded.last_error, fails=fails+1",
                (feed_url, source_id, error[:300]))

    def is_primed(self, source_id: str) -> bool:
        with self._lock:
            r = self._db.execute("SELECT primed FROM source_state WHERE source_id=?", (source_id,)).fetchone()
            return bool(r and r["primed"])

    def set_primed(self, source_id: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO source_state(source_id,primed) VALUES(?,1) "
                "ON CONFLICT(source_id) DO UPDATE SET primed=1", (source_id,))

    def get_discovered(self, source_id: str) -> tuple[list[str], Optional[datetime]]:
        with self._lock:
            r = self._db.execute("SELECT discovered_feeds, discovered_at FROM source_state WHERE source_id=?",
                                 (source_id,)).fetchone()
        if not r:
            return [], None
        return json.loads(r["discovered_feeds"] or "[]"), str_to_dt(r["discovered_at"])

    def save_discovered(self, source_id: str, urls: list[str]) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO source_state(source_id,discovered_feeds,discovered_at) VALUES(?,?,?) "
                "ON CONFLICT(source_id) DO UPDATE SET discovered_feeds=excluded.discovered_feeds, "
                "discovered_at=excluded.discovered_at", (source_id, json.dumps(urls), dt_to_str(utcnow())))

    # ---------- «бачені» URL ----------
    def seen_among(self, urls: Sequence[str]) -> set[str]:
        out: set[str] = set()
        with self._lock:
            for i in range(0, len(urls), 400):
                chunk = list(urls[i:i + 400])
                q = ",".join("?" * len(chunk))
                out |= {r[0] for r in self._db.execute(
                    f"SELECT canonical_url FROM seen WHERE canonical_url IN ({q})", chunk)}
        return out

    def mark_seen(self, items: Iterable[tuple[str, str, str]]) -> None:
        """items: (canonical_url, source_id, status)"""
        now = dt_to_str(utcnow())
        with self._lock:
            self._db.execute("BEGIN")
            try:
                self._db.executemany(
                    "INSERT INTO seen(canonical_url,source_id,status,seen_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(canonical_url) DO UPDATE SET status=excluded.status",
                    [(u, s, st, now) for u, s, st in items])
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    # ---------- статті та події ----------
    def create_story(self, story_id: str, title: str, parent_story_id: str | None = None) -> None:
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO stories(id,title,created_at,parent_story_id) VALUES(?,?,?,?)",
                             (story_id, title, dt_to_str(utcnow()), parent_story_id))

    def save_article(self, a: Article, fp_json: str) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO articles(id,canonical_url,source_id,story_id,status,is_partial,published_at,"
                "discovered_at,fp,data) VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET story_id=excluded.story_id, status=excluded.status, "
                "is_partial=excluded.is_partial, fp=excluded.fp, data=excluded.data",
                (a.id, a.canonical_url, a.source_id, a.story_id, a.status, int(a.is_partial),
                 dt_to_str(a.published_at), dt_to_str(a.discovered_at), fp_json,
                 json.dumps(a.to_dict(), ensure_ascii=False)))

    def get_article(self, article_id: str) -> Optional[Article]:
        with self._lock:
            r = self._db.execute("SELECT data FROM articles WHERE id=?", (article_id,)).fetchone()
        return Article.from_dict(json.loads(r["data"])) if r else None

    def load_recent(self, window_hours: float) -> list[sqlite3.Row]:
        cutoff = dt_to_str(utcnow() - timedelta(hours=window_hours))
        with self._lock:
            return list(self._db.execute(
                "SELECT id, story_id, source_id, published_at, discovered_at, fp, "
                "json_extract(data,'$.title') AS title FROM articles WHERE discovered_at>=?", (cutoff,)))

    # ---------- підписники (папки Approve) ----------
    def ensure_subscriber(self, sub_id: str) -> datetime:
        with self._lock:
            r = self._db.execute("SELECT since FROM subscribers WHERE id=?", (sub_id,)).fetchone()
            if r:
                return str_to_dt(r["since"])  # type: ignore[return-value]
            now = utcnow()
            self._db.execute("INSERT INTO subscribers(id,since) VALUES(?,?)", (sub_id, dt_to_str(now)))
            return now

    def pending_for(self, sub_id: str, source_ids: Sequence[str], limit: int = 50,
                    include_partial: bool = True) -> list[Article]:
        """Для кожної події — одна стаття: найраніша опублікована серед джерел підписника."""
        since = dt_to_str(self.ensure_subscriber(sub_id))
        if not source_ids:
            return []
        q = ",".join("?" * len(source_ids))
        partial_sql = "" if include_partial else " AND a.is_partial=0"
        sql = f"""
            SELECT a.data, a.story_id, s.created_at AS story_created
            FROM articles a JOIN stories s ON s.id=a.story_id
            WHERE a.source_id IN ({q}) AND a.status IN ('emitted','duplicate')
              AND s.created_at > ?{partial_sql}
              AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.subscriber_id=? AND d.story_id=a.story_id)
            ORDER BY s.created_at ASC, COALESCE(a.published_at, a.discovered_at) ASC
        """
        with self._lock:
            rows = list(self._db.execute(sql, [*source_ids, since, sub_id]))
        picked: dict[str, Article] = {}
        for r in rows:
            if r["story_id"] not in picked:
                picked[r["story_id"]] = Article.from_dict(json.loads(r["data"]))
            if len(picked) >= limit:
                break
        return list(picked.values())

    def mark_delivered(self, sub_id: str, articles: Iterable[tuple[str, str]]) -> None:
        now = dt_to_str(utcnow())
        with self._lock:
            self._db.executemany(
                "INSERT OR IGNORE INTO deliveries(subscriber_id,article_id,story_id,delivered_at) VALUES(?,?,?,?)",
                [(sub_id, aid, sid, now) for aid, sid in articles])

    # ---------- обслуговування ----------
    def purge(self, days: int) -> dict[str, int]:
        cutoff = dt_to_str(utcnow() - timedelta(days=days))
        with self._lock:
            n1 = self._db.execute("DELETE FROM articles WHERE discovered_at<?", (cutoff,)).rowcount
            n2 = self._db.execute("DELETE FROM seen WHERE seen_at<?",
                                  (dt_to_str(utcnow() - timedelta(days=days * 3)),)).rowcount
            n3 = self._db.execute("DELETE FROM stories WHERE created_at<?", (cutoff,)).rowcount
            n4 = self._db.execute("DELETE FROM deliveries WHERE delivered_at<?", (cutoff,)).rowcount
        return {"articles": n1, "seen": n2, "stories": n3, "deliveries": n4}

    def stats(self) -> dict[str, int]:
        with self._lock:
            g = lambda t: self._db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: E731
            return {"articles": g("articles"), "stories": g("stories"), "seen": g("seen")}
