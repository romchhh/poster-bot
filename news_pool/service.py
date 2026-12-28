"""NewsPool — головний клас: моніторинг джерел, дедуплікація, видача підписникам."""
from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Awaitable, Callable, Iterable, Optional, Sequence

import httpx

from .builder import ArticleBuilder
from .dedup import (DuplicateJudge, Fingerprint, IndexedItem, RecentIndex, fingerprint)
from .feeds import discover_feed_urls, parse_feed
from .http import Fetcher
from .models import Article, FeedEntry, str_to_dt, utcnow
from .settings import PoolSettings
from .sources import FeedSpec, Source, default_sources
from .storage import Storage
from .urls import canonical_url

log = logging.getLogger("news_pool")

_FEED_ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"
OnNew = Callable[[list[Article]], Awaitable[None]]


@dataclass
class SourceHealth:
    ok: Optional[bool] = None
    last_ok: Optional[datetime] = None
    last_error: Optional[str] = None
    fails: int = 0
    next_try: float = 0.0            # monotonic
    feed_used: Optional[str] = None
    last_entries: int = 0
    last_new: int = 0


class NewsPool:
    def __init__(
        self, db_path: str = "news_pool.db", sources: Sequence[Source] | None = None,
        settings: PoolSettings | None = None, judge: DuplicateJudge | None = None,
        on_new: OnNew | None = None, transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.s = settings or PoolSettings()
        self.sources: dict[str, Source] = {x.id: x for x in (sources if sources is not None else default_sources())}
        self.judge = judge
        self.on_new = on_new
        self.storage = Storage(db_path)
        self.fetcher = Fetcher(self.s, transport=transport)
        self.builder = ArticleBuilder(self.fetcher, self.s)
        self.index = RecentIndex()
        self._health: dict[str, SourceHealth] = {sid: SourceHealth() for sid in self.sources}
        self._cycle_lock = asyncio.Lock()
        self._task: Optional[asyncio.Task[None]] = None
        self._stop = asyncio.Event()
        self._retries: dict[str, int] = {}
        self._last_purge = 0.0
        self._loaded = False

    # ════════════ життєвий цикл ════════════
    async def start(self) -> None:
        await self._load_index()
        if self._task and not self._task.done():
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="news_pool")
        log.info("NewsPool started: %d sources, interval=%ss", len(self.sources), self.s.poll_interval)

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        await self.fetcher.aclose()
        await asyncio.to_thread(self.storage.close)

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — цикл ніколи не має падати
                log.exception("poll cycle crashed")
            delay = self.s.poll_interval + random.uniform(-self.s.poll_jitter, self.s.poll_jitter)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=max(5.0, delay))
            except asyncio.TimeoutError:
                pass

    async def _load_index(self) -> None:
        if self._loaded:
            return
        rows = await asyncio.to_thread(self.storage.load_recent, self.s.dedup_window_hours)
        for r in rows:
            try:
                self.index.add(IndexedItem(
                    r["id"], r["story_id"], r["source_id"], Fingerprint.from_json(r["fp"]),
                    str_to_dt(r["published_at"]), str_to_dt(r["discovered_at"]) or utcnow(), r["title"] or ""))
            except Exception:  # noqa: BLE001
                continue
        self._loaded = True

    # ════════════ публічне API для бота ════════════
    def list_sources(self) -> list[dict[str, object]]:
        """Для кнопки «Підключити новинне API»: список доступних джерел."""
        return [{"id": s.id, "name": s.name, "group": s.group, "country": s.country,
                 "language": s.language, "paywalled": s.paywalled, "note": s.note}
                for s in self.sources.values()]

    def health(self) -> dict[str, dict[str, object]]:
        out = {}
        for sid, h in self._health.items():
            out[sid] = {"ok": h.ok, "last_ok": h.last_ok.isoformat() if h.last_ok else None,
                        "last_error": h.last_error, "fails": h.fails, "feed": h.feed_used,
                        "last_entries": h.last_entries, "last_new": h.last_new}
        return out

    async def register_subscriber(self, subscriber_id: str) -> datetime:
        """Викликати при підключенні папки: отримувати будемо лише новини ПІСЛЯ цього моменту."""
        return await asyncio.to_thread(self.storage.ensure_subscriber, subscriber_id)

    async def fetch_pending(
        self,
        subscriber_id: str,
        source_ids: Sequence[str] | None = None,
        limit: int = 50,
        *,
        include_partial: bool | None = None,
    ) -> list[Article]:
        """Нові події для папки з урахуванням обраних джерел.

        Для кожної події повертається одна стаття — найраніша серед обраних джерел папки,
        тож папка, підписана лише на Reuters, не втратить новину, яку «забрала» BBC.

        include_partial: None → PoolSettings.deliver_partial; False skips partials at SQL
        so per-scope «без анонсів» does not clog the delivery queue.
        """
        ids = list(source_ids) if source_ids else list(self.sources)
        want_partial = (
            self.s.deliver_partial if include_partial is None else bool(include_partial)
        )
        arts = await asyncio.to_thread(
            self.storage.pending_for, subscriber_id, ids, limit, want_partial
        )
        out: list[Article] = []
        for a in arts:
            if not a.hydrated and a.source_id in self.sources:
                await self.builder.hydrate(a, self.sources[a.source_id])
                await asyncio.to_thread(self.storage.save_article, a, self._fp(a).to_json())
            out.append(a)
        return out

    async def mark_delivered(self, subscriber_id: str, articles: Iterable[Article]) -> None:
        await asyncio.to_thread(
            self.storage.mark_delivered, subscriber_id, [(a.id, a.story_id or "") for a in articles])

    # ════════════ цикл опитування ════════════
    async def poll_once(self) -> list[Article]:
        await self._load_index()
        async with self._cycle_lock:
            t0 = time.monotonic()
            now = time.monotonic()
            due = [s for s in self.sources.values() if self._health[s.id].next_try <= now]
            batches = await asyncio.gather(*(self._poll_source(s) for s in due), return_exceptions=True)
            entries: list[tuple[Source, FeedEntry]] = []
            for s, b in zip(due, batches):
                if isinstance(b, BaseException):
                    log.error("source %s crashed: %r", s.id, b)
                    self._fail(s.id, f"crash: {b!r}")
                    continue
                entries += [(s, e) for e in b]
            emitted = await self._process(entries)
            self.index.prune(utcnow() - timedelta(hours=self.s.dedup_window_hours))
            await self._maybe_purge()
            log.info("cycle done in %.1fs: %d new entries → %d emitted", time.monotonic() - t0, len(entries), len(emitted))
            if emitted and self.on_new:
                try:
                    await self.on_new(emitted)
                except Exception:  # noqa: BLE001
                    log.exception("on_new callback failed")
            return emitted

    # ---------- один джерело ----------
    def _fail(self, sid: str, err: str) -> None:
        h = self._health[sid]
        h.ok, h.last_error, h.fails = False, err, h.fails + 1
        h.next_try = time.monotonic() + min(self.s.max_backoff, self.s.poll_interval * (2 ** min(h.fails, 6)))

    async def _poll_source(self, source: Source) -> list[FeedEntry]:
        h = self._health[source.id]
        primary = [f for f in source.feeds if not f.fallback]
        fallback = [f for f in source.feeds if f.fallback]
        entries: list[FeedEntry] = []
        ok_any = False
        errors: list[str] = []

        async def attempt(specs: Iterable[FeedSpec]) -> None:
            nonlocal ok_any
            for spec in specs:
                got, err = await self._fetch_feed(source, spec, spec.url)
                if err is None:
                    ok_any = True
                    h.feed_used = spec.url
                    entries.extend(got)
                else:
                    errors.append(f"{spec.url}: {err}")

        await attempt(primary)
        if not ok_any:
            await attempt(fallback)
        if not ok_any:
            for url in await self._discover(source):
                got, err = await self._fetch_feed(source, FeedSpec(url), url)
                if err is None:
                    ok_any = True
                    h.feed_used = url
                    entries.extend(got)
                    break
                errors.append(f"{url}: {err}")
        if not ok_any:
            self._fail(source.id, "; ".join(errors)[:400] or "no feeds")
            return []
        h.ok, h.last_ok, h.last_error, h.fails, h.next_try = True, utcnow(), None, 0, 0.0
        h.last_entries = len(entries)
        fresh = await self._filter_entries(source, entries)
        h.last_new = len(fresh)
        return fresh

    async def _fetch_feed(self, source: Source, spec: FeedSpec, url: str) -> tuple[list[FeedEntry], Optional[str]]:
        st = await asyncio.to_thread(self.storage.get_feed_state, url)
        res = await self.fetcher.get(
            url, headers=source.headers, accept=_FEED_ACCEPT,
            etag=st["etag"] if st else None, last_modified=st["last_modified"] if st else None)
        if res.not_modified:
            return [], None
        if not res.ok:
            await asyncio.to_thread(self.storage.save_feed_error, url, source.id, res.error or "error")
            return [], res.error or "error"
        try:
            got = parse_feed(res.content, source, spec, url, self.s.max_entries_per_feed)
        except Exception as e:  # noqa: BLE001
            await asyncio.to_thread(self.storage.save_feed_error, url, source.id, f"parse: {e}")
            return [], f"parse: {e}"
        await asyncio.to_thread(self.storage.save_feed_ok, url, source.id,
                                res.headers.get("etag"), res.headers.get("last-modified"))
        return got, None

    async def _discover(self, source: Source) -> list[str]:
        known, when = await asyncio.to_thread(self.storage.get_discovered, source.id)
        if when and (utcnow() - when).total_seconds() < self.s.autodiscovery_every:
            return known
        res = await self.fetcher.get(source.home, headers=source.headers, accept="text/html,*/*;q=0.5", retries=1)
        urls = discover_feed_urls(res.content, res.final_url) if res.ok else []
        configured = {f.url for f in source.feeds}
        urls = [u for u in urls if u not in configured]
        await asyncio.to_thread(self.storage.save_discovered, source.id, urls)
        if urls:
            log.info("autodiscovered feeds for %s: %s", source.id, urls)
        return urls

    async def _filter_entries(self, source: Source, entries: list[FeedEntry]) -> list[FeedEntry]:
        uniq: dict[str, FeedEntry] = {}
        for e in entries:
            uniq.setdefault(e.canonical_url, e)
        entries = list(uniq.values())
        if not entries:
            return []
        seen = await asyncio.to_thread(self.storage.seen_among, [e.canonical_url for e in entries])
        entries = [e for e in entries if e.canonical_url not in seen]
        to_mark: list[tuple[str, str, str]] = []
        fresh: list[FeedEntry] = []
        cutoff = utcnow() - timedelta(hours=self.s.max_age_hours)
        primed = await asyncio.to_thread(self.storage.is_primed, source.id)
        for e in entries:
            low = e.url.lower()
            if source.skip_url_patterns and any(p in low for p in source.skip_url_patterns):
                to_mark.append((e.canonical_url, source.id, "skipped_pattern"))
            elif source.only_url_patterns and not any(p in low for p in source.only_url_patterns):
                to_mark.append((e.canonical_url, source.id, "skipped_pattern"))
            elif not primed and not self.s.emit_on_first_run:
                to_mark.append((e.canonical_url, source.id, "primed"))
            elif e.published_at and e.published_at < cutoff:
                to_mark.append((e.canonical_url, source.id, "old"))
            else:
                fresh.append(e)
        if not primed:
            await asyncio.to_thread(self.storage.set_primed, source.id)
            if not self.s.emit_on_first_run:
                log.info("source %s primed: %d current items remembered, nothing emitted", source.id, len(entries))
        fresh.sort(key=lambda e: e.published_at or utcnow(), reverse=True)
        fresh = fresh[: self.s.max_new_per_source_per_cycle]
        if to_mark:
            await asyncio.to_thread(self.storage.mark_seen, to_mark)
        return fresh

    # ---------- дедуплікація та збірка ----------
    def _fp(self, a: Article) -> Fingerprint:
        return fingerprint(a.title, a.text, a.summary, a.language)

    async def _process(self, entries: list[tuple[Source, FeedEntry]]) -> list[Article]:
        if not entries:
            return []
        now = utcnow()
        entries.sort(key=lambda se: se[1].published_at or now)        # найраніше опубліковані — першими
        marks: list[tuple[str, str, str]] = []
        survivors: list[tuple[Source, FeedEntry]] = []

        # Етап A: дешева перевірка за заголовком/анонсом ДО завантаження сторінок
        for source, e in entries:
            lang = source.language
            fp = fingerprint(e.title, e.text, e.summary, lang)
            cands = self.index.candidates(fp, top=1)
            if cands and cands[0][1].verdict == "dup":
                it, cmp = cands[0]
                art = self.builder.from_feed(e, source)
                art.status, art.story_id = "duplicate", it.story_id
                await asyncio.to_thread(self.storage.save_article, art, fp.to_json())
                self.index.add(IndexedItem(art.id, it.story_id, source.id, fp, art.published_at, art.discovered_at, art.title))
                marks.append((e.canonical_url, source.id, "duplicate_a"))
                log.info("dup(A) %s ← %s (%.2f)", e.title[:60], it.title[:60], cmp.score)
            else:
                survivors.append((source, e))
        if marks:
            await asyncio.to_thread(self.storage.mark_seen, marks)
            marks = []

        # Етап B: завантажуємо сторінки паралельно, рішення приймаємо послідовно
        built = await asyncio.gather(*(self.builder.build(e, s) for s, e in survivors), return_exceptions=True)
        emitted: list[Article] = []
        for (source, e), br in zip(survivors, built):
            if isinstance(br, BaseException):
                name = type(br).__name__
                permanent = name in {"InvalidURL", "UnsupportedProtocol", "ValueError"}
                log.warning("build failed %s: %r", e.url, br)
                retries = self._retries.get(e.canonical_url, 0) + 1
                self._retries[e.canonical_url] = retries
                if permanent or retries >= 2:
                    marks.append((e.canonical_url, source.id, "build_failed"))
                    self._retries.pop(e.canonical_url, None)
                continue
            a = br.article
            if br.transient_failure and self._retries.get(e.canonical_url, 0) < 2:
                self._retries[e.canonical_url] = self._retries.get(e.canonical_url, 0) + 1
                log.info("transient failure, will retry: %s", e.url)
                continue
            self._retries.pop(e.canonical_url, None)

            best = max(len(a.text), len(a.summary))
            if best < self.s.min_partial_chars:
                marks.append((e.canonical_url, source.id, "too_short"))
                continue
            if a.is_partial and not self.s.deliver_partial:
                marks.append((e.canonical_url, source.id, "partial"))
                continue

            fp = self._fp(a)
            decision, story_id, parent = await self._decide(a, fp)
            a.discovered_at = a.discovered_at or utcnow()
            if decision == "duplicate":
                a.status, a.story_id = "duplicate", story_id
                marks.append((e.canonical_url, source.id, "duplicate"))
            else:
                a.status = "emitted"
                a.story_id = uuid.uuid4().hex[:16]
                a.parent_story_id = parent
                a.is_update = decision == "update"
                await asyncio.to_thread(self.storage.create_story, a.story_id, a.title, parent)
                marks.append((e.canonical_url, source.id, "emitted"))
                emitted.append(a)
            await asyncio.to_thread(self.storage.save_article, a, fp.to_json())
            self.index.add(IndexedItem(a.id, a.story_id or "", source.id, fp, a.published_at, a.discovered_at, a.title))
        if marks:
            await asyncio.to_thread(self.storage.mark_seen, marks)
        return emitted

    async def _decide(self, a: Article, fp: Fingerprint) -> tuple[str, Optional[str], Optional[str]]:
        """→ (decision, story_id для duplicate, parent_story_id для update)."""
        cands = self.index.candidates(fp, exclude_id=a.id, top=self.s.dup_candidates_for_judge)
        if not cands:
            return "new", None, None
        for it, cmp in cands:
            if cmp.verdict == "dup":
                log.info("dup(B) %s ← %s (%.2f)", a.title[:60], it.title[:60], cmp.score)
                return "duplicate", it.story_id, None
        maybes = [(it, c) for it, c in cands if c.verdict == "maybe"]
        if not maybes:
            return "new", None, None
        if self.judge is None:
            if self.s.uncertain_policy == "drop":
                return "duplicate", maybes[0][0].story_id, None
            return "new", None, None
        update_parent: Optional[str] = None
        for it, cmp in maybes:
            existing = await asyncio.to_thread(self.storage.get_article, it.article_id)
            if not existing:
                continue
            try:
                verdict = await self.judge(a, existing)
            except Exception:  # noqa: BLE001 — AI недоступний: діємо за політикою
                log.exception("judge failed")
                return ("duplicate", it.story_id, None) if self.s.uncertain_policy == "drop" else ("new", None, None)
            log.info("judge[%s] %s ~ %s → %s", "x-lang" if cmp.cross_lang else "same", a.title[:50], existing.title[:50], verdict)
            if verdict == "duplicate":
                return "duplicate", it.story_id, None
            if verdict == "update" and update_parent is None:
                update_parent = it.story_id
        if update_parent:
            return "update", None, update_parent
        return "new", None, None

    async def _maybe_purge(self) -> None:
        if time.monotonic() - self._last_purge > 86400:
            self._last_purge = time.monotonic()
            res = await asyncio.to_thread(self.storage.purge, self.s.retention_days)
            log.info("purge: %s", res)
