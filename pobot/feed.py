"""Lecture des bougies Pocket Option via la bibliothèque non officielle pocketoptionapi-async.

LECTURE SEULE : ce module n'appelle jamais place_order. Le SSID est lu dans la variable
d'environnement PO_SSID et n'est jamais écrit dans un fichier ni dans les logs.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import List, Optional

from .candles import Candle


def _to_candle(c) -> Candle:
    ts = c.timestamp
    ts = int(ts.timestamp()) if isinstance(ts, datetime) else int(ts)
    return Candle(ts, float(c.open), float(c.high), float(c.low), float(c.close))


class PocketOptionFeed:
    def __init__(self, ssid: Optional[str] = None, demo: bool = True) -> None:
        from pocketoptionapi_async import AsyncPocketOptionClient

        ssid = ssid or os.environ.get("PO_SSID")
        if not ssid:
            raise SystemExit("Variable d'environnement PO_SSID manquante (voir README).")
        self.client = AsyncPocketOptionClient(ssid, is_demo=demo, persistent_connection=True,
                                              auto_reconnect=True, enable_logging=False)

    async def connect(self) -> None:
        ok = await self.client.connect()
        if not ok:
            raise SystemExit("Connexion à Pocket Option impossible : SSID expiré ou mal copié ?")

    async def close(self) -> None:
        await self.client.disconnect()

    async def candles(self, asset: str, timeframe_s: int, count: int = 300,
                      end_time: Optional[datetime] = None) -> List[Candle]:
        raw = await self.client.get_candles(asset, timeframe_s, count=count, end_time=end_time)
        out = sorted({c.ts: c for c in map(_to_candle, raw)}.values(), key=lambda c: c.ts)
        return out
