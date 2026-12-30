"""Taux de chaque setup sur les 21 paires du forex réel (détecteurs du robot, expiration 1 minute).

Usage : python -m pobot.stats_forex_reel DOSSIER   (dossier de pobot.historique)
Deux lectures : règles complètes du robot, puis sans le marché demandé par le document (range, SNR, tendance).
Minutes figées écartées : bougie signal plate, plus de 3 plates sur 30, ou trou dans les 10 dernières.
Affiche des comptes (gagnés, perdus, égalités) à additionner entre périodes.
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone

from . import __version__
from .backtest import Stats, outcome
from .candles import load_csv
from .context import Settings, build_context
from .engine import blocked_reason, detect, market_ok
from .patterns import SETUPS

PAIRS = ("AUDCAD AUDCHF AUDJPY AUDUSD CADCHF CADJPY CHFJPY EURAUD EURCAD EURCHF EURGBP EURJPY EURUSD "
         "GBPAUD GBPCAD GBPCHF GBPJPY GBPUSD USDCAD USDCHF USDJPY").split()
WINDOW, CONTIGUOUS, MAX_FLAT = 300, 10, 3


def replay(path: str):
    settings, cs, book = Settings.profile("rapide"), load_csv(path), defaultdict(Stats)
    flat, used = [c.high == c.low for c in cs], []
    for i in range(settings.min_history - 1, len(cs) - 1):
        if cs[i + 1].ts - cs[i].ts != 60 or cs[i].ts - cs[i - CONTIGUOUS + 1].ts != 60 * (CONTIGUOUS - 1):
            continue
        if flat[i] or sum(flat[max(0, i - 29):i + 1]) > MAX_FLAT:
            continue
        used.append(cs[i].ts)
        w = cs[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(w, settings)
        if blocked_reason(w, ctx):
            continue
        for s in SETUPS:
            d = detect(w, ctx, s, market=False)
            if d:
                r = outcome(d, cs[i].close, cs[i + 1].close)
                book[s.id, "sans_marche"].add(r)
                if market_ok(w, ctx, s, d):
                    book[s.id, "complet"].add(r)
    return used, {k: (s.wins, s.losses, s.ties) for k, s in book.items()}


def main(folder: str) -> None:
    paths = [p for p in (os.path.join(folder, f"{a}_60s.csv") for a in PAIRS) if os.path.exists(p)]
    with ProcessPoolExecutor() as ex:
        res = list(ex.map(replay, paths, chunksize=1))
    total = defaultdict(lambda: [0, 0, 0])
    for _, book in res:
        for k, v in book.items():
            total[k] = [a + b for a, b in zip(total[k], v)]
    stamps = [t for used, _ in res if used for t in (used[0], used[-1])]
    fmt = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%d/%m/%Y %H:%M")
    print(f"FOREX v{__version__};{sum(1 for u, _ in res if u)} paires actives sur {len(paths)};{fmt(min(stamps))} -> {fmt(max(stamps))} UTC")
    for (sid, kind), v in sorted(total.items()):
        print("LIGNE", sid, kind, *v)
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
