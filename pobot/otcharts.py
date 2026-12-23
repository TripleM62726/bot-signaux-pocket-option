"""Collecte des bougies OTC de Pocket Option via l'API OTCharts, sans SSID.

L'offre gratuite donne 200 requêtes le premier mois et environ 3 jours de bougies 1 min par requête.
Chaque passage fait une requête par actif et complète les CSV existants : lancé tous les 2 jours, il
accumule un historique continu, lisible par pobot.backtest.

Usage : OTCHARTS_API_KEY=... python -m pobot.otcharts --out data
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, List, Optional

from .candles import Candle, load_csv, save_csv

BASE = "https://otcharts.com"
FREE_ASSETS = ["EURUSD_otc", "GBPUSD_otc", "USDJPY_otc", "AUDUSD_otc", "BTCUSD_otc"]


class ApiError(Exception):
    pass


def clean_key(raw: str) -> str:
    """Retrouve la clé même si du texte de la page a été copié avec elle. N'affiche jamais le contenu."""
    keys = set(re.findall(r"otc_live_[A-Za-z0-9_-]+", raw))
    if len(keys) != 1:
        raise ApiError("la variable OTCHARTS_API_KEY " + ("est vide" if not raw.strip() else
                       "contient plusieurs clés" if keys else "ne contient pas de clé commençant par otc_live_"))
    return keys.pop()


def api_get(path: str, key: str, params: Optional[dict] = None) -> dict:
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json",
                                               "User-Agent": "pobot/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise ApiError(f"HTTP {e.code} : {e.read().decode('utf-8', 'replace')[:300]}") from None
    except (OSError, ValueError) as e:
        raise ApiError(f"réponse illisible ou serveur injoignable : {e}") from None


def clock_offset(newest_ts: int, now: float) -> int:
    """Avance de l'horloge de Pocket Option sur UTC, en secondes, arrondie à l'heure.

    La bougie la plus récente s'est ouverte il y a moins de deux minutes : l'écart avec l'heure réelle
    est donc le décalage. On refuse un écart inattendu plutôt que d'enregistrer des heures fausses.
    """
    diff = newest_ts - now
    offset = round(diff / 3600) * 3600
    if not 0 <= offset <= 3 * 3600 or abs(diff - offset) > 600:
        raise ApiError(f"horodatage inattendu : la dernière bougie est à {diff / 60:+.0f} min de l'heure UTC")
    return offset


def to_utc(rows: List[dict], tf: int, now: float) -> List[Candle]:
    """Bougies clôturées, horodatées en UTC."""
    if not rows:
        return []
    offset = clock_offset(max(int(r["time"]) for r in rows), now)
    out = [Candle(int(r["time"]) - offset, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
           for r in rows]
    return sorted((c for c in out if c.ts + tf <= now), key=lambda c: c.ts)


def merge(path: str, new: List[Candle]) -> List[Candle]:
    """Ajoute les nouvelles bougies au CSV, sans doublon."""
    by_ts: Dict[int, Candle] = {c.ts: c for c in load_csv(path)} if os.path.exists(path) else {}
    by_ts.update({c.ts: c for c in new})
    merged = [by_ts[t] for t in sorted(by_ts)]
    save_csv(path, merged)
    return merged


def missing_bars(candles: List[Candle], tf: int) -> int:
    return sum((b.ts - a.ts) // tf - 1 for a, b in zip(candles, candles[1:]))


def main() -> None:
    ap = argparse.ArgumentParser(description="Collecte des bougies OTC via OTCharts")
    ap.add_argument("--assets", nargs="+", default=FREE_ASSETS)
    ap.add_argument("--timeframe", type=int, default=60)
    ap.add_argument("--limit", type=int, default=5000)
    ap.add_argument("--out", default="data")
    args = ap.parse_args()

    try:
        key = clean_key(os.environ.get("OTCHARTS_API_KEY", ""))
        req = api_get("/v1/usage", key).get("requests", {})  # appel non décompté
    except ApiError as e:
        raise SystemExit(f"Clé OTCharts refusée ou service indisponible : {e}")
    remaining = int(req.get("remaining", 0))
    print(f"Requêtes restantes : {remaining} sur {req.get('quota')} ({req.get('per')})")
    if remaining < len(args.assets):
        raise SystemExit("Quota OTCharts épuisé : aucune bougie téléchargée.")

    os.makedirs(args.out, exist_ok=True)
    failed = 0
    for asset in args.assets:
        try:
            data = api_get("/v1/candles", key, {"venue": "otc", "symbol": asset, "tf": args.timeframe,
                                                "limit": args.limit})
            now = time.time()
            rows = data.get("candles", [])
            new = to_utc(rows, args.timeframe, now)
            if not new:
                raise ApiError("aucune bougie reçue")
        except ApiError as e:
            failed += 1
            print(f"{asset} : échec ({e})")
            continue
        total = merge(os.path.join(args.out, f"{asset}_{args.timeframe}s.csv"), new)
        offset = clock_offset(max(int(r["time"]) for r in rows), now)
        days = (total[-1].ts - total[0].ts) / 86400
        print(f"{asset} : {len(new)} reçues, {len(total)} au total sur {days:.1f} jours, "
              f"{missing_bars(total, args.timeframe)} minutes manquantes, horloge UTC+{offset // 3600}")
    if failed == len(args.assets):
        raise SystemExit("Aucun actif n'a pu être téléchargé.")


if __name__ == "__main__":
    main()
