"""Écrit setup_stats.json (lu par pobot/stats.py) à partir de l'historique OTC, expiration 1 minute.

Usage : python -m pobot.stats_setups SORTIE.json DOSSIER [DOSSIER2 ...]
Taux sur toute la période, sans sélection. kept = au-dessus du seuil sur les deux premiers tiers ET sur le dernier.
"""
from __future__ import annotations

import glob
import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from .analyse import BE
from .analyse_expirations import add, replay
from .backtest import Stats
from .patterns import SETUPS

MIN_TRADES = 200  # en dessous, le taux par paire est trop incertain : le robot affiche alors le taux global


def main(out: str, folders) -> None:
    paths = [p for f in folders for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    with ProcessPoolExecutor() as ex:
        data = list(ex.map(replay, paths, chunksize=1))
    stamps = [r[0] for _, rows in data for r in rows]
    cut = min(stamps) + (max(stamps) - min(stamps)) * 2 / 3
    book = defaultdict(lambda: defaultdict(lambda: (Stats(), Stats())))  # actif -> setup -> (avant, après la coupure)
    seen = set()
    for asset, rows in data:
        for ts, call, hits in rows:
            if call[0] is None or (asset, ts) in seen:
                continue
            seen.add((asset, ts))
            for sid, d in hits:
                r = call[0] if d == "CALL" else -call[0]
                for scope in (asset, "all"):
                    book[scope][sid][ts >= cut].add(r)

    def entry(a: Stats, b: Stats) -> dict:
        s = add(Stats(), a, b)
        kept = a.n > 0 and b.n > 0 and s.n >= MIN_TRADES and min(a.winrate(), b.winrate()) > BE
        return {"winrate_oos": round(s.winrate(), 4) if s.n else 0.0, "trades_oos": s.n, "kept": kept}

    scope = lambda k: {s.id: entry(*book[k][s.id]) for s in SETUPS}
    result = {"min_trades": MIN_TRADES, "min_oos": MIN_TRADES, "all": scope("all"),
              "assets": {a: scope(a) for a in sorted(book) if a != "all"}}
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)
    print("STATS " + json.dumps(result, separators=(",", ":")).replace('},"', '},\nSTATS "'))
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2:])
