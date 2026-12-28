"""Lecture des bougies Pocket Option (client WebSocket maison, pobot/poclient.py).

LECTURE SEULE : aucun ordre n'est jamais envoyé. Le SSID est lu dans la variable d'environnement
PO_SSID (ou le fichier .env) et n'est jamais écrit dans un fichier ni affiché.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from typing import List, Optional

from .candles import Candle
from .poclient import AuthRefused, PocketOptionClient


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
    def __init__(self, ssid: Optional[str] = None, demo: bool = True, urls: Optional[List[str]] = None) -> None:
        ssid = ssid or os.environ.get("PO_SSID")
        if not ssid:
            raise SystemExit("Variable d'environnement PO_SSID manquante (voir README).")
        raw = ssid
        auth = build_auth(ssid, demo=demo)
        try:
            session = str(json.loads(auth[2:])[1].get("session", ""))
        except Exception:
            session = ""
        self._secrets = [x for x in (raw.strip(), auth, session) if x and len(x) >= 6]
        self.client = PocketOptionClient(auth, demo=demo, log=self._log, urls=urls)

    def _clean(self, text: str) -> str:
        for sec in self._secrets:
            text = text.replace(sec, "***")
        return text

    def _log(self, text: str) -> None:
        print(self._clean(text), flush=True)

    async def connect(self) -> None:
        try:
            await self.client.connect()
        except AuthRefused as e:
            raise SystemExit("Connexion à Pocket Option refusée : " + self._clean(str(e)) +
                             "\nLe SSID a probablement expiré : recopie la ligne 42[\"auth\",...] du compte démo.")
        except Exception as e:
            raise SystemExit("Connexion à Pocket Option impossible : " + self._clean(str(e)))

    async def close(self) -> None:
        await self.client.close()

    async def reconnect(self) -> None:
        try:
            await self.client.reconnect()
        except AuthRefused as e:
            raise SystemExit("Pocket Option refuse la session (SSID expiré ?) : " + self._clean(str(e)))

    def payout(self, asset: str):
        """Dernier payout connu de l'actif (en %), ou None."""
        return self.client.payouts.get(asset)

    async def candles(self, asset: str, timeframe_s: int, count: int = 300,
                      end_time: Optional[datetime] = None) -> List[Candle]:
        try:
            return await self.client.candles(asset, timeframe_s, count)
        except AuthRefused as e:
            raise SystemExit("Pocket Option refuse la session (SSID expiré ?) : " + self._clean(str(e)))
