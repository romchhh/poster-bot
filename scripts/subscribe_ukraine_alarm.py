#!/usr/bin/env python3
"""
На сервері: підписати webhook Ukraine Alarm + синкнути повний знімок регіонів.

Один API-ключ = один webhook URL = події по ВСІХ регіонах України
(окремої підписки «на регіон» в API немає).

Usage (з кореня проєкту на сервері):
  python scripts/subscribe_ukraine_alarm.py
  python scripts/subscribe_ukraine_alarm.py --skip-sync
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

load_dotenv(ROOT / ".env")


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-sync",
        action="store_true",
        help="Лише зареєструвати webhook, без GET /alerts → локальний apply",
    )
    args = parser.parse_args()

    from utils.alerts_webhook import (
        alerts_webhook_url,
        last_webhook_register_info,
        register_ukraine_alarm_webhook,
    )

    target = alerts_webhook_url()
    print(f"webhook URL: {target}")
    ok = await register_ukraine_alarm_webhook(target)
    info = last_webhook_register_info()
    print(f"register: {'OK' if ok else 'FAIL'} {info}")
    if not ok:
        return 1

    if args.skip_sync:
        return 0

    # Пауза: той самий ключ ділить ліміт ~1 req/хв із PATCH/POST webhook.
    print("wait 65s for API rate limit…")
    await asyncio.sleep(65)

    from utils.alerts_service import (
        bootstrap_ukraine_alarm_snapshot,
        peek_cached_ukraine_alerts,
        process_alert_changes,
    )

    n = await bootstrap_ukraine_alarm_snapshot()
    cached = peek_cached_ukraine_alerts() or []
    print(f"snapshot: {n} region(s) from API/cache (mem={len(cached)})")
    await process_alert_changes(use_network=False, seed_only=True)
    print("channel active_alerts synced (seed_only, no posts)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
