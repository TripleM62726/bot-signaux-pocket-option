"""Lecture ponctuelle des bougies de l'US100 (lecture seule), pour une analyse à la demande."""
import asyncio
import time

from .feed import PocketOptionFeed


async def main() -> None:
    feed = PocketOptionFeed()
    await feed.connect()
    for asset in ("NASUSD", "NASUSD_otc"):
        for tf in (300, 60, 900, 3600):
            try:
                cs = await feed.candles(asset, tf, count=300)
                print(f"SERIE {asset} {tf} {len(cs)} lu={int(time.time())} payout={feed.payout(asset)}")
                for c in cs:
                    print(f"B {c.ts} {c.open} {c.high} {c.low} {c.close}")
            except Exception as e:
                print(f"SERIE {asset} {tf} erreur {type(e).__name__}")
    print("FIN")
    await feed.close()


asyncio.run(main())
