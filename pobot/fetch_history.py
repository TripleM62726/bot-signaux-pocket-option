"""Télécharge l'historique des bougies depuis Pocket Option vers des CSV pour le backtest.

Usage : python -m pobot.fetch_history --assets EURUSD_otc GBPUSD_otc --timeframe 60 --candles 20000
"""
from __future__ import annotations

import argparse
import asyncio
import os
from datetime import datetime, timezone

from .candles import save_csv
from .feed import PocketOptionFeed
from .live import DEFAULT_ASSETS


async def fetch(args) -> None:
    feed = PocketOptionFeed(demo=True)
    await feed.connect()
    os.makedirs(args.out, exist_ok=True)
    try:
        for asset in args.assets:
            got = {}
            end = datetime.now(timezone.utc)
            while len(got) < args.candles:
                batch = await feed.candles(asset, args.timeframe, count=args.batch, end_time=end)
                new = [c for c in batch if c.ts not in got]
                if not new:
                    break
                for c in new:
                    got[c.ts] = c
                end = datetime.fromtimestamp(min(c.ts for c in batch), tz=timezone.utc)
                print(f"\r{asset} : {len(got)} bougies", end="", flush=True)
                await asyncio.sleep(0.5)
            path = os.path.join(args.out, f"{asset}_{args.timeframe}s.csv")
            save_csv(path, sorted(got.values(), key=lambda c: c.ts))
            print(f"\n→ {path}")
    finally:
        await feed.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--assets", nargs="+", default=DEFAULT_ASSETS)
    ap.add_argument("--timeframe", type=int, default=60)
    ap.add_argument("--candles", type=int, default=20000)
    ap.add_argument("--batch", type=int, default=1000)
    ap.add_argument("--out", default="data")
    asyncio.run(fetch(ap.parse_args()))


if __name__ == "__main__":
    main()
