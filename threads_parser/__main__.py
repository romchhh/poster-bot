import argparse
import asyncio
import json
import logging
import os
import sys

from . import (NewsFilter, SessionManager, Settings, ThreadsError, ThreadsParser)


def main() -> int:
    ap = argparse.ArgumentParser(prog="threads_parser")
    ap.add_argument("--account", default="default")
    ap.add_argument("--data-dir", default="data")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="залогінитись у вікні браузера")
    imp = sub.add_parser("import-cookies", help="імпортувати cookies з JSON")
    imp.add_argument("file")
    s = sub.add_parser("search", help="пошук новин")
    s.add_argument("-k", "--keyword", action="append", default=[])
    s.add_argument("-t", "--topic", action="append", default=[])
    s.add_argument("-p", "--profile", action="append", default=[])
    s.add_argument("-n", "--limit", type=int, default=30)
    s.add_argument("--max-age", type=float, default=48, help="години; 0 = без обмеження")
    s.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    settings = Settings(data_dir=args.data_dir, account=args.account,
                        proxy=os.getenv("THREADS_PROXY"))

    async def run():
        manager = SessionManager(settings)
        if args.cmd == "login":
            print("Сесію збережено:", await manager.login_interactive())
        elif args.cmd == "import-cookies":
            print("Сесію збережено:", manager.import_cookies(args.file))
        else:
            settings.headless = not args.headed
            filters = [NewsFilter(max_age_hours=args.max_age or None)]
            async with ThreadsParser(settings, filters) as parser:
                posts = await parser.collect(args.keyword, args.topic, args.profile, args.limit)
            print(json.dumps([p.to_dict() for p in posts], ensure_ascii=False, indent=2))

    try:
        asyncio.run(run())
    except ThreadsError as e:
        print(f"Помилка: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
