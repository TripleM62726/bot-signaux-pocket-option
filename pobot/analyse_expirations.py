"""Backtest des mêmes setups avec une expiration de 1 à 5 minutes (bougies de 1 minute).

Usage : python -m pobot.analyse_expirations HISTORIQUE
Entrée à la clôture de la bougie signal, sortie à la clôture n minutes plus tard. Les pistes sont choisies
sur la 1re moitié et contrôlées sur la 2e. N'affiche que des statistiques. Heures d'Haïti.
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

from . import __version__
from .analyse import BE, CONTIGUOUS, TZ, p_value
from .analyse_mois import WINDOW
from .backtest import Stats, asset_name, outcome
from .candles import load_csv
from .context import Settings, build_context
from .engine import blocked_reason, pattern_ok
from .patterns import SETUPS

EXPIRIES = (1, 2, 3, 4, 5)
# Pistes repérées sur le mois du 26/11 au 27/12/2026, à juger sur d'autres mois : (famille, clé)
TRACKS = (("setup_heure", "R9|03h"), ("setup_heure", "R9|04h"), ("setup_heure", "R5|13h"), ("setup_heure", "R26|02h"),
          ("setup_heure", "R30|02h"), ("setup_heure", "R1|16h"), ("setup_heure", "R25|16h"), ("setup", "Q5"), ("setup", "R4"),
          ("setup", "R7"), ("setup_paire", "Q22|EURGBP_otc"), ("setup_paire", "R25|EURGBP_otc"),
          ("setup_paire", "R4|EURUSD_otc"), ("setup_paire", "Q7|USDCHF_otc"), ("setup_paire", "R20|AUDUSD_otc"))


def replay(path: str):
    cs = load_csv(path)
    settings = Settings.profile("rapide")
    rows = []
    for i in range(settings.min_history - 1, len(cs) - 1):
        if cs[i].ts - cs[i - CONTIGUOUS + 1].ts != 60 * (CONTIGUOUS - 1):
            continue
        win = cs[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(win, settings)
        if blocked_reason(win, ctx):
            continue
        hits = [(s.id, d) for s in SETUPS if pattern_ok(win, s) for d in [s.detect(win, ctx)] if d]
        if hits:
            # Résultat d'un CALL à chaque expiration ; None s'il manque une bougie. Un PUT est l'opposé.
            call = [outcome("CALL", cs[i].close, cs[i + n].close)
                    if i + n < len(cs) and cs[i + n].ts - cs[i].ts == 60 * n else None for n in EXPIRIES]
            rows.append((cs[i].ts, call, hits))
    return asset_name(path), rows


def add(into: Stats, *parts: Stats) -> Stats:
    for s in parts:
        into.wins, into.losses, into.ties = into.wins + s.wins, into.losses + s.losses, into.ties + s.ties
    return into


def main(folder: str) -> None:
    with ProcessPoolExecutor() as ex:
        data = dict(ex.map(replay, sorted(glob.glob(os.path.join(folder, "*_60s.csv")))))
    stamps = [r[0] for rows in data.values() for r in rows]
    first, last = min(stamps), max(stamps)
    middle = (first + last) / 2
    fmt = lambda t: datetime.fromtimestamp(t, TZ).strftime("%d/%m/%Y %H:%M")
    print(f"Version {__version__} | {len(data)} paires | {fmt(first)} -> {fmt(last)} | moitiés coupées au {fmt(middle)}")
    st = defaultdict(lambda: defaultdict(lambda: (Stats(), Stats())))  # (famille, expiration) -> clé -> moitiés
    for a, rows in data.items():
        for ts, call, hits in rows:
            half = 0 if ts < middle else 1
            hh = f"{datetime.fromtimestamp(ts + 60, TZ).hour:02d}h"
            single = len({d for _, d in hits}) == 1
            for n, r in zip(EXPIRIES, call):
                if r is None:
                    continue
                for sid, d in hits:
                    x = r if d == "CALL" else -r
                    for fam, key in (("setup", sid), ("setup_paire", f"{sid}|{a}"), ("setup_heure", f"{sid}|{hh}")):
                        st[fam, n][key][half].add(x)
                if single:
                    x = r if hits[0][1] == "CALL" else -r
                    for fam, key in (("total", "tous"), ("paire", a), ("heure", hh), ("paire_heure", f"{a}|{hh}")):
                        st[fam, n][key][half].add(x)
    full = lambda fam, n, k: add(Stats(), *st[fam, n][k])

    print("\n## Tous les signaux\nexpiration;trades;gagnes;perdus;egalites;reussite")
    for n in EXPIRIES:
        s = full("total", n, "tous")
        print(f"{n} min;{s.n};{s.wins};{s.losses};{s.ties};{s.winrate():.2%}")
    for fam, title in (("paire", "Par paire"), ("heure", "Par heure"), ("setup", "Par setup")):
        print(f"\n## {title} (réussite à 1, 2, 3, 4 et 5 min)\ncle;trades;" + ";".join(f"{n} min" for n in EXPIRIES))
        keys = [s.id for s in SETUPS] if fam == "setup" else sorted(st[fam, 1])
        for k in keys:
            ss = [full(fam, n, k) for n in EXPIRIES]
            if ss[0].n:
                print(f"{k};{ss[0].n};" + ";".join(f"{s.winrate():.1%}" for s in ss))

    print("\n## Pistes du mois du 26/11 au 27/12\ncle;trades;" + ";".join(f"{n} min" for n in EXPIRIES))
    for fam, k in TRACKS:
        ss = [full(fam, n, k) for n in EXPIRIES]
        print(f"{k};{ss[0].n};" + ";".join(f"{s.winrate():.1%}" for s in ss))

    print(f"\n## Choix sur la 1re moitié (plus de {BE:.1%}), contrôle sur la 2e")
    for fam, need in (("setup", 200), ("setup_paire", 100), ("setup_heure", 100), ("paire", 200), ("heure", 200),
                      ("paire_heure", 200)):
        for n in EXPIRIES:
            book = st[fam, n]
            keys = [k for k in list(book) if book[k][0].n >= need]
            chosen = [k for k in keys if book[k][0].winrate() > BE]
            p1, p2 = (add(Stats(), *(book[k][h] for k in chosen)) for h in (0, 1))
            good = [k for k in chosen if book[k][1].winrate() > BE]
            print(f"[{fam}] {n} min : testés {len(keys)}, choisis {len(chosen)}, confirmés {len(good)} ; "
                  f"1re moitié {p1.winrate():.1%} ({p1.n}), 2e moitié {p2.winrate():.1%} ({p2.n})")
            best = sorted(good, key=lambda k: p_value(full(fam, n, k).wins, full(fam, n, k).n))[:4]
            for k in best:
                s1, s2, m = *book[k], full(fam, n, k)
                print(f"    {k} : {s1.winrate():.1%} ({s1.n}) puis {s2.winrate():.1%} ({s2.n}) ; "
                      f"total {m.winrate():.1%} ({m.n}), p {p_value(m.wins, m.n):.5f}")
    print("\n## Setups de 200 trades et plus au-dessus du seuil sur tout le mois")
    for n in EXPIRIES:
        ok = [(k, full("setup", n, k)) for k in list(st["setup", n])]
        ok = [(k, s) for k, s in ok if s.n >= 200]
        top = sorted(ok, key=lambda x: -x[1].winrate())[:3]
        print(f"{n} min : {sum(s.winrate() > BE for _, s in ok)} sur {len(ok)} ; meilleurs : "
              + ", ".join(f"{k} {s.winrate():.1%} ({s.n})" for k, s in top))
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
