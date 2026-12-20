"""Lecture des bougies Pocket Option via la bibliothèque non officielle pocketoptionapi-async.

LECTURE SEULE : ce module n'appelle jamais place_order. Le SSID est lu dans la variable
d'environnement PO_SSID et n'est jamais écrit dans un fichier ni dans les logs.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import List, Optional

from .candles import Candle


def _to_candle(c) -> Candle:
    ts = c.timestamp
    ts = int(ts.timestamp()) if isinstance(ts, datetime) else int(ts)
    return Candle(ts, float(c.open), float(c.high), float(c.low), float(c.close))


def build_auth(raw: str, uid: Optional[str] = None, demo: bool = True) -> str:
    """Accepte soit le message complet 42["auth",{...}], soit seulement la valeur de session
    (cookie ci_session ou champ "session"). Dans ce cas, fabrique le message d'authentification
    au même format que le navigateur. L'uid (identifiant du compte, visible dans le profil)
    vient de PO_UID ; 0 sinon."""
    raw = raw.strip().strip("'").strip()
    if "%3A" in raw or "%7B" in raw:  # cookie copié encodé (a%3A4%3A%7B...)
        from urllib.parse import unquote
        raw = unquote(raw)
    if raw.startswith("a:") and "session_id" in raw and demo:
        # Cookie ci_session complet (format PHP) : le compte démo n'utilise que le session_id.
        import re
        m = re.search(r'session_id";s:\d+:"([^"]+)"', raw)
        if m:
            raw = m.group(1)
    if raw.startswith('42["auth",'):
        return raw
    if raw.startswith("{") and '"session"' in raw:  # objet JSON seul, sans 42["auth",
        return '42["auth",' + raw + "]"
    uid_val = str(uid or os.environ.get("PO_UID") or "0").strip()
    data = {"session": raw, "isDemo": 1 if demo else 0,
            "uid": int(uid_val) if uid_val.isdigit() else 0,
            "platform": 2, "isFastHistory": True, "isOptimized": True}
    return '42["auth",' + json.dumps(data, separators=(",", ":")) + "]"


class PocketOptionFeed:
    def __init__(self, ssid: Optional[str] = None, demo: bool = True) -> None:
        from pocketoptionapi_async import AsyncPocketOptionClient

        ssid = ssid or os.environ.get("PO_SSID")
        if not ssid:
            raise SystemExit("Variable d'environnement PO_SSID manquante (voir README).")
        ssid = build_auth(ssid, demo=demo)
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
