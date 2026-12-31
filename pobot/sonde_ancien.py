"""Jusqu'où Pocket Option rend-il l'historique 1 min ? Lecture seule, une demande à la fois."""
import asyncio
import time

from .feed import PocketOptionFeed
from .historique import page, utc


async def main() -> None:
    feed = PocketOptionFeed(demo=True)
    await feed.connect()
    try:
        await feed.candles("EURUSD_otc", 60, count=50)
        now = int(time.time() // 60 * 60)
        for asset in ("EURUSD_otc", "USDCNH_otc", "NZDJPY_otc"):
            for days in (184, 200, 215, 230, 245, 275, 305, 335, 365, 450, 550, 730):
                rows, data = await page(feed.client, asset, now - days * 86400, 9000)
                flat = sum(r[2] == r[3] for r in rows.values())
                print("SONDE", asset, f"J-{days}", "pas de réponse" if data is None else
                      f"{len(rows)} bougies, {flat} plates, {utc(min(rows))} -> {utc(max(rows))}" if rows else "vide", flush=True)
                await asyncio.sleep(0.5)
    finally:
        await feed.close()


if __name__ == "__main__":
    asyncio.run(main())
