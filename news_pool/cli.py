"""CLI:  python -m news_pool check | run | list"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import timedelta

from .builder import ArticleBuilder
from .feeds import discover_feed_urls, parse_feed
from .http import Fetcher
from .models import utcnow
from .service import NewsPool
from .settings import PoolSettings
from .sources import SOURCES, SOURCES_BY_ID, Source

_FEED_ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"


def _pick(ids: str | None) -> list[Source]:
    if not ids:
        return [s for s in SOURCES if s.enabled]
    out = []
    for i in ids.split(","):
        if i.strip() not in SOURCES_BY_ID:
            sys.exit(f"Невідоме джерело: {i}. Доступні: {', '.join(SOURCES_BY_ID)}")
        out.append(SOURCES_BY_ID[i.strip()])
    return out


async def _check_source(source: Source, fetcher: Fetcher, builder: ArticleBuilder, n_articles: int) -> dict:
    rep: dict = {"id": source.id, "name": source.name, "feeds": [], "articles": [], "verdict": "FAIL", "note": source.note}
    entries = []
    specs = list(source.feeds)
    for spec in specs:
        r = await fetcher.get(spec.url, headers=source.headers, accept=_FEED_ACCEPT, retries=1)
        item = {"url": spec.url, "fallback": spec.fallback, "http": r.status, "error": r.error, "entries": 0}
        if r.ok:
            try:
                got = parse_feed(r.content, source, spec, spec.url, 60)
                item["entries"] = len(got)
                newest = max((e.published_at for e in got if e.published_at), default=None)
                item["newest_age_min"] = round((utcnow() - newest).total_seconds() / 60) if newest else None
                item["with_image_pct"] = round(100 * sum(1 for e in got if any(m.kind == "image" for m in e.media)) / max(1, len(got)))
                item["with_fulltext_pct"] = round(100 * sum(1 for e in got if len(e.text) > 400) / max(1, len(got)))
                if not spec.fallback or not entries:
                    entries += got
            except Exception as e:  # noqa: BLE001
                item["error"] = f"parse: {e}"
        rep["feeds"].append(item)
        if entries and not spec.fallback:
            continue
    if not entries:
        h = await fetcher.get(source.home, headers=source.headers, accept="text/html,*/*;q=0.5", retries=1)
        disc = discover_feed_urls(h.content, h.final_url) if h.ok else []
        rep["autodiscovered"] = disc
        rep["home_http"] = h.status
        return rep
    uniq = {e.canonical_url: e for e in entries}
    sample = [e for e in sorted(uniq.values(), key=lambda e: e.published_at or utcnow(), reverse=True)
              if not any(p in e.url.lower() for p in source.skip_url_patterns)][:n_articles]
    full = 0
    for e in sample:
        br = await builder.build(e, source)
        a = br.article
        rep["articles"].append({
            "url": a.url, "title": a.title[:90], "text_chars": len(a.text), "summary_chars": len(a.summary),
            "images": len(a.images), "videos": len(a.videos), "partial": a.is_partial, "paywalled": a.paywalled,
            "page_fetched": br.page_fetched, "lang": a.language,
            "published": a.published_at.isoformat() if a.published_at else None,
            "preview": (a.body[:160].replace("\n", " ")),
        })
        full += 0 if a.is_partial else 1
    if not sample:
        rep["verdict"] = "FEED_ONLY"
    elif full == len(sample):
        rep["verdict"] = "OK"
    elif full > 0:
        rep["verdict"] = "MIXED"
    else:
        rep["verdict"] = "HEADLINE_ONLY"
    return rep


async def cmd_check(args: argparse.Namespace) -> int:
    settings = PoolSettings()
    fetcher = Fetcher(settings)
    builder = ArticleBuilder(fetcher, settings)
    try:
        reports = []
        for s in _pick(args.source):
            print(f"… {s.name}", flush=True)
            reports.append(await _check_source(s, fetcher, builder, args.articles))
    finally:
        await fetcher.aclose()
    print("\n" + "=" * 100)
    print(f"{'Джерело':<22}{'Вердикт':<15}{'Стрічка':<10}{'Записів':<9}{'Свіжість':<10}{'Текст':<8}{'Фото':<6}{'Відео':<6}")
    print("-" * 100)
    for r in reports:
        f = next((x for x in r["feeds"] if x["entries"]), None)
        arts = r["articles"]
        txt = max((a["text_chars"] for a in arts), default=0)
        img = sum(1 for a in arts if a["images"])
        vid = sum(1 for a in arts if a["videos"])
        age = f"{f['newest_age_min']}хв" if f and f.get("newest_age_min") is not None else "-"
        print(f"{r['name']:<22}{r['verdict']:<15}{('HTTP ' + str(f['http'])) if f else 'немає':<10}"
              f"{(f['entries'] if f else 0):<9}{age:<10}{txt:<8}{img}/{len(arts):<4}{vid}/{len(arts):<4}")
    print("=" * 100)
    for r in reports:
        if r["verdict"] in ("FAIL", "HEADLINE_ONLY", "FEED_ONLY", "MIXED"):
            print(f"\n⚠ {r['name']} → {r['verdict']}")
            for fd in r["feeds"]:
                print(f"   feed {fd['url']}  http={fd['http']} err={fd['error']} entries={fd['entries']}")
            if r.get("autodiscovered"):
                print(f"   знайдені на сайті RSS: {r['autodiscovered']}")
            if r["note"]:
                print(f"   примітка: {r['note']}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(reports, fh, ensure_ascii=False, indent=2)
        print(f"\nЗвіт: {args.json}")
    return 0


async def cmd_run(args: argparse.Namespace) -> int:
    settings = PoolSettings(poll_interval=args.interval, emit_on_first_run=args.emit_first_run)

    async def on_new(arts):
        for a in arts:
            print(f"\n[{a.source_name}] {a.title}\n  {a.url}\n  текст={len(a.text)} фото={len(a.images)} відео={len(a.videos)}"
                  f"{' ЧАСТКОВО' if a.is_partial else ''}{' ОНОВЛЕННЯ' if a.is_update else ''}", flush=True)

    pool = NewsPool(args.db, sources=_pick(args.source), settings=settings, on_new=on_new)
    await pool.start()
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await pool.stop()
    return 0


def cmd_list(_: argparse.Namespace) -> int:
    for s in SOURCES:
        print(f"{s.id:<14}{s.name:<24}{s.group:<7}{s.language:<4}{'paywall' if s.paywalled else ''}")
        for f in s.feeds:
            print(f"    {'(fallback) ' if f.fallback else ''}{f.url}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="news_pool")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="live-перевірка стрічок і витягування статей")
    c.add_argument("--source", help="id через кому (за замовчуванням усі)")
    c.add_argument("--articles", type=int, default=2, help="скільки статей тестувати на джерело")
    c.add_argument("--json", help="зберегти повний звіт у файл")
    r = sub.add_parser("run", help="запустити моніторинг і друкувати нові новини")
    r.add_argument("--db", default="news_pool.db")
    r.add_argument("--source")
    r.add_argument("--interval", type=float, default=180)
    r.add_argument("--emit-first-run", action="store_true", help="віддати свіжі новини вже у першому циклі")
    sub.add_parser("list", help="показати джерела")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.cmd == "list":
        return cmd_list(args)
    coro = cmd_check(args) if args.cmd == "check" else cmd_run(args)
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
