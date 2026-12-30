"""R26 et R10 : bougies de 1 min, expiration 1 (repère), 3 et 5 min, sur plusieurs dossiers d'historique OTC.

Usage : python -m pobot.analyse_r10_r26 DOSSIER [DOSSIER...]   (dossiers de ACTIF_60s.csv)
Entrée à la clôture de la bougie signal, sortie à la clôture n minutes plus tard, égalités remboursées.
« setup » = chaque apparition de la figure, filtres du document et du moteur compris.
« robot » = ce que le mode R26 / R10 enverrait : aucun setup contraire, netteté suffisante, un seul marché par bougie
(sur les 15 paires, sans filtre de gain : les payouts passés ne sont pas connus). Heures d'Haïti.
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from math import erfc, sqrt
from zoneinfo import ZoneInfo

from .backtest import Stats, asset_name, outcome
from .candles import load_csv
from .combos import MIN_CLARITY, clarity
from .context import Settings, build_context
from .engine import blocked_reason, combine, detect
from .patterns import SETUPS

TZ = ZoneInfo("America/Port-au-Prince")
WINDOW, EXPIRIES, IDS = 400, (1, 3, 5), ("R26", "R10")
BE = 1 / 1.92  # gain de 92 %


def replay(path: str):
    settings, cs, out = Settings.profile("rapide"), load_csv(path), []
    mine = [s for s in SETUPS if s.id in IDS]
    for i in range(99, len(cs) - 1):
        if cs[i].ts - cs[i - 99].ts != 99 * 60:
            continue
        w = cs[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(w, settings)
        if blocked_reason(w, ctx):
            continue
        hits = [(s.id, d) for s in mine for d in [detect(w, ctx, s)] if d]
        if not hits:
            continue
        sig = combine(cs[i].ts, [(s, d) for s in SETUPS for d in [detect(w, ctx, s)] if d])
        clear = clarity(w, sig.setups) if sig else 0.0
        call = [outcome("CALL", cs[i].close, cs[i + n].close)
                if i + n < len(cs) and cs[i + n].ts - cs[i].ts == 60 * n else None for n in EXPIRIES]
        for sid, d in hits:
            res = [None if r is None else r if d == "CALL" else -r for r in call]
            out.append((cs[i].ts, sid, d, clear if sig and sid in sig.setups else 0.0, res))
    return asset_name(path), len(cs), cs[0].ts, cs[-1].ts, out


def line(s: Stats) -> str:
    if not s.n:
        return "0"
    p, z = s.winrate(), 1.96
    c, m, k = p + z * z / (2 * s.n), z * sqrt(p * (1 - p) / s.n + z * z / (4 * s.n * s.n)), 1 + z * z / s.n
    pv = erfc((p - .5) * 2 * sqrt(s.n) / sqrt(2)) / 2
    return (f"{p:.2%} [{(c - m) / k:.1%} ; {(c + m) / k:.1%}] G {s.wins} P {s.losses} E {s.ties} "
            f"p>50% {pv:.3f} gain/mise à 92% {s.ev(.92):+.3f}")


def main(folders) -> None:
    files = [p for f in folders for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    rows, n_c = {}, 0
    with ProcessPoolExecutor() as ex:
        for a, n, t0, t1, out in ex.map(replay, files, chunksize=1):
            n_c += n
            print("FICHIER", a, n, datetime.fromtimestamp(t0, TZ), datetime.fromtimestamp(t1, TZ), len(out))
            rows.update({(a, ts, sid): (d, c, res) for ts, sid, d, c, res in out})  # dédoublonne les recouvrements
    stamps = [k[1] for k in rows]
    middle = (min(stamps) + max(stamps)) / 2
    loc = lambda t: datetime.fromtimestamp(t, TZ)
    print(f"{n_c} bougies, {len({k[0] for k in rows})} paires, {loc(min(stamps))} -> {loc(max(stamps))}, milieu {loc(middle)}")
    best = {}
    for (a, ts, sid), (d, c, res) in rows.items():
        if c >= MIN_CLARITY and c > best.get((ts, sid), ("", 0))[1]:
            best[ts, sid] = (a, c)
    st = defaultdict(Stats)
    for (a, ts, sid), (d, c, res) in rows.items():
        kinds = ["setup"] + (["robot"] if best.get((ts, sid), ("",))[0] == a else [])
        for k, n, r in ((k, n, r) for k in kinds for n, r in zip(EXPIRIES, res) if r is not None):
            for key in (("total", ""), ("mois", loc(ts).strftime("%Y-%m")), ("paire", a),
                        ("heure", loc(ts + 60).strftime("%Hh")), ("moitie", "1" if ts < middle else "2"),
                        ("sens", d), ("paire/m" + ("1" if ts < middle else "2"), a),
                        ("heure/m" + ("1" if ts < middle else "2"), loc(ts + 60).strftime("%Hh"))):
                st[k, sid, n, *key].add(r)
    for k in ("setup", "robot"):
        for sid in IDS:
            for n in EXPIRIES:
                print(f"\n## {k} {sid} {n} min")
                for fam in ("total", "sens", "moitie", "mois", "paire", "heure"):
                    for key in sorted(x for x in list(st) if x[:4] == (k, sid, n, fam)):
                        print(f"{fam};{key[4]};{line(st[key])}")
                for fam in ("paire", "heure"):
                    names = sorted(x[4] for x in list(st) if x[:4] == (k, sid, n, fam + "/m1"))
                    ch = [x for x in names if st[k, sid, n, fam + "/m1", x].winrate() > BE]
                    tot = Stats()
                    for x in ch:
                        s = st[k, sid, n, fam + "/m2", x]
                        tot.wins, tot.losses, tot.ties = tot.wins + s.wins, tot.losses + s.losses, tot.ties + s.ties
                    print(f"CHOIX {fam} sur moitié 1 {ch} -> moitié 2 : {line(tot)}")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
