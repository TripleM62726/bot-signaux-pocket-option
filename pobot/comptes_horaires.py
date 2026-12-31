"""Gains et pertes de chaque setup par heure d'Haïti, avec les règles actuelles du robot (expiration 1 minute).

Usage : python -m pobot.comptes_horaires DOSSIER [DEBUT] [FIN]   (dates UTC AAAA-MM-JJTHH:MM, début inclus, fin exclue)
Affiche des comptes à additionner entre périodes : LIGNE jour heure setup gagnés perdus égalités. L'heure est celle de l'entrée.
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from functools import partial
from zoneinfo import ZoneInfo

from . import __version__
from .backtest import Stats, outcome
from .candles import load_csv
from .context import Settings, build_context
from .engine import blocked_reason, detect
from .patterns import SETUPS

TZ, WINDOW, CONTIGUOUS = ZoneInfo("America/Port-au-Prince"), 300, 10


def replay(path: str, start: float, end: float):
    settings, cs, book = Settings.profile("rapide"), load_csv(path), defaultdict(Stats)
    for i in range(settings.min_history - 1, len(cs) - 1):
        ts = cs[i].ts
        if not start <= ts < end or cs[i + 1].ts - ts != 60 or ts - cs[i - CONTIGUOUS + 1].ts != 60 * (CONTIGUOUS - 1):
            continue
        w = cs[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(w, settings)
        if blocked_reason(w, ctx):
            continue
        when = datetime.fromtimestamp(ts + 60, TZ)
        for s in SETUPS:
            d = detect(w, ctx, s)
            if d:
                book[when.strftime("%Y-%m-%d"), when.hour, s.id].add(outcome(d, cs[i].close, cs[i + 1].close))
    return {k: (s.wins, s.losses, s.ties) for k, s in book.items()}, (cs[0].ts, cs[-1].ts, len(cs)) if cs else None


def main(folder: str, start: str | None = None, end: str | None = None) -> None:
    stamp = lambda t, default: datetime.fromisoformat(t).replace(tzinfo=timezone.utc).timestamp() if t else default
    paths = sorted(glob.glob(os.path.join(folder, "*_60s.csv")))
    with ProcessPoolExecutor() as ex:
        res = list(ex.map(partial(replay, start=stamp(start, 0), end=stamp(end, float("inf"))), paths, chunksize=1))
    total = defaultdict(lambda: [0, 0, 0])
    for book, _ in res:
        for k, v in book.items():
            total[k] = [a + b for a, b in zip(total[k], v)]
    fmt = lambda t: datetime.fromtimestamp(t, TZ).strftime("%d/%m/%Y %H:%M")
    spans = [s for _, s in res if s]
    print(f"COMPTES v{__version__};{len(spans)} paires;{fmt(min(s[0] for s in spans))} -> {fmt(max(s[1] for s in spans))};"
          f"{min(s[2] for s in spans)} à {max(s[2] for s in spans)} bougies;retenu {start} -> {end}")
    for (day, hour, sid), v in sorted(total.items()):
        print("LIGNE", day, hour, sid, *v)
    print("FIN")


if __name__ == "__main__":
    if not 2 <= len(sys.argv) <= 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
