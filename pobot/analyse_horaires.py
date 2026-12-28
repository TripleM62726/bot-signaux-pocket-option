"""Meilleurs setups pour chaque heure d'Haïti (paires OTC, expiration 1 minute) et contrôle de ce choix.

Usage : python -m pobot.analyse_horaires DOSSIER [DOSSIER2 ...]
Classement par borne basse de Wilson (tient compte du nombre de trades). Contrôle : le choix est fait sur
une partie des jours, puis jugé sur des jours qui n'ont pas servi à choisir. N'affiche que des statistiques.
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

from .analyse import BE, TZ, p_value
from .analyse_expirations import add, replay
from .backtest import Stats

TOP, MIN_TRADES = 3, 200
LIVE = ("R6", "R25", "R10")
WEEK = 7 * 86400


def low(s: Stats, z: float = 1.645) -> float:
    n, p = s.n, s.winrate()
    return (p + z * z / (2 * n) - z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)


def total(book: dict, weeks) -> dict:
    """Somme par (heure, setup) sur les semaines données."""
    out = defaultdict(Stats)
    for w in weeks:
        for k, s in book[w].items():
            add(out[k], s)
    return out


def choose(stats: dict, top: int, need: int) -> dict[int, list[str]]:
    ranked = defaultdict(list)
    for (h, sid), s in stats.items():
        if s.n >= need:
            ranked[h].append((low(s), sid))
    return {h: [sid for _, sid in sorted(v, reverse=True)[:top]] for h, v in ranked.items()}


def score(stats: dict, choice: dict) -> Stats:
    return add(Stats(), *(stats[h, sid] for h, sids in choice.items() for sid in sids if (h, sid) in stats))


def show(name: str, s: Stats) -> str:
    return f"{name};{s.n};{s.winrate():.1%};{p_value(s.wins, s.n):.4f}"


def main(folders) -> None:
    paths = [p for f in folders for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    with ProcessPoolExecutor() as ex:
        data = list(ex.map(replay, paths, chunksize=1))
    first = min(r[0] for _, rows in data for r in rows)
    book = defaultdict(lambda: defaultdict(Stats))  # semaine -> (heure, setup) -> stats
    seen, last = set(), first
    for asset, rows in data:
        for ts, call, hits in rows:
            if call[0] is None or (asset, ts) in seen:
                continue
            seen.add((asset, ts))
            last = max(last, ts)
            h = datetime.fromtimestamp(ts + 60, TZ).hour
            for sid, d in hits:
                book[(ts - first) // WEEK][h, sid].add(call[0] if d == "CALL" else -call[0])
    weeks = sorted(book)
    fmt = lambda t: datetime.fromtimestamp(t, TZ).strftime("%d/%m/%Y %H:%M")
    print(f"HORAIRES\n{len({a for a, _ in data})} paires, {fmt(first)} -> {fmt(last)}, {len(weeks)} semaines, seuil {BE:.1%}")
    full = total(book, weeks)
    live = {h: list(LIVE) for h in range(24)}

    print("\n## Contrôle 1 : choix sur deux tiers des semaines, jugé sur le tiers restant\nchoix;trades;reussite;p")
    thirds = [weeks[i * len(weeks) // 3:(i + 1) * len(weeks) // 3] for i in range(3)]
    for top in (1, TOP):
        pooled_in, pooled_out = Stats(), Stats()
        for i, test in enumerate(thirds):
            train = total(book, [w for w in weeks if w not in test])
            c, t = choose(train, top, MIN_TRADES * 2 // 3), total(book, test)
            add(pooled_in, score(train, c))
            add(pooled_out, score(t, c))
            print(show(f"top {top}, tiers {i + 1} : période du choix", score(train, c)))
            print(show(f"top {top}, tiers {i + 1} : période de contrôle", score(t, c)))
        print(show(f"top {top}, ENSEMBLE période du choix", pooled_in))
        print(show(f"top {top}, ENSEMBLE période de contrôle", pooled_out))

    print("\n## Contrôle 2 : chaque semaine, choix refait sur toutes les semaines passées (4 au moins)\nchoix;trades;reussite;p")
    for top in (1, TOP):
        res = [score(total(book, [w]), choose(total(book, weeks[:i]), top, 100)) for i, w in enumerate(weeks) if i >= 4]
        print(show(f"top {top} par heure", add(Stats(), *res)), "| par semaine :", " ".join(f"{s.winrate():.1%}" for s in res))
    print(show("R6 R25 R10 toute la journée, mêmes semaines", score(total(book, weeks[4:]), live)))
    print(show("tous les setups, mêmes semaines", add(Stats(), *total(book, weeks[4:]).values())))

    tested = [(k, s) for k, s in full.items() if s.n >= MIN_TRADES]
    print(f"\n## Combinaisons heure x setup de {MIN_TRADES} trades et plus : {len(tested)}, au-dessus du seuil : "
          f"{sum(s.winrate() > BE for _, s in tested)}, attendues par hasard : "
          f"{sum(p_value(int(s.n * BE) + 1, s.n) for _, s in tested):.0f} ; p < 0,001 : "
          f"{sum(p_value(s.wins, s.n) < 0.001 for _, s in tested)}, attendues par hasard : {len(tested) * 0.001:.1f}")

    print(f"\n## TABLEAU : {TOP} meilleurs setups par heure, sur toute la période\nheure;setup;trades;reussite;reussite de chaque tiers")
    parts = [total(book, t) for t in thirds]
    for h, sids in sorted(choose(full, TOP, MIN_TRADES).items()):
        for sid in sids:
            s = full[h, sid]
            print(f"{h:02d}h;{sid};{s.n};{s.winrate():.1%};" + " / ".join(f"{p[h, sid].winrate():.1%}" for p in parts))
    print("\n## Toutes les combinaisons\nheure;setup;trades;reussite")
    for (h, sid), s in sorted(full.items()):
        if s.n >= MIN_TRADES:
            print(f"{h:02d}h;{sid};{s.n};{s.winrate():.1%}")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
