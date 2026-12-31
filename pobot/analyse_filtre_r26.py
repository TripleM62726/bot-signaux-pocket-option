"""Filtre de Mike sur R26 : la bougie verte (B3) après la grande rouge (B2) reste sous 50 % de B2 et sans longues mèches.

Usage : python -m pobot.analyse_filtre_r26 DOSSIER [DOSSIER...]   (dossiers de ACTIF_60s.csv)
Règle principale, fixée avant de voir les résultats :
  moitié : la clôture de B3 ne dépasse pas le milieu du corps de B2 ;
  mèches : les deux mèches de B3 réunies font au plus la moitié de la bougie (corps >= 50 %).
Les autres lignes sont des variantes, données pour voir si le résultat dépend du seuil. R25 = le cas miroir (CALL).
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from .analyse_r10_r26 import EXPIRIES, TZ, WINDOW, line
from .backtest import Stats, asset_name, outcome
from .candles import load_csv
from .combos import MIN_CLARITY, clarity
from .context import Settings, build_context
from .engine import blocked_reason, combine, detect
from .patterns import SETUPS
from datetime import datetime

IDS = ("R26", "R25")
MAIN = "PRINCIPAL moitié + mèches<=50%"
STRICT = "var. mèche haute comprise sous 50%, mèches<=50%"


def features(b2, b3, atr: float) -> dict:
    """Retour de B3 dans B2 (0 = clôture de B2, 1 = ouverture de B2), dans le sens du setup."""
    body2 = b2.body
    sign = 1 if b2.red else -1
    far = b3.high if b2.red else b3.low
    return {"close": sign * (b3.close - b2.close) / body2, "far": sign * (far - b2.close) / body2,
            "size": b3.body / body2, "wick": 1 - b3.body / b3.range if b3.range else 1.0,
            "maxw": max(b3.upper_wick, b3.lower_wick) / b3.body if b3.body else 9.0,
            "big": b2.range / atr if atr else 0.0}


RULES = {
    "sans filtre": lambda f: True,
    MAIN: lambda f: f["close"] <= .5 and f["wick"] <= .5,
    "écartés par PRINCIPAL": lambda f: not (f["close"] <= .5 and f["wick"] <= .5),
    "moitié seule": lambda f: f["close"] <= .5,
    "mèches<=50% seules": lambda f: f["wick"] <= .5,
    STRICT: lambda f: f["far"] <= .5 and f["wick"] <= .5,
    "var. taille B3<=50% de B2, mèches<=50%": lambda f: f["size"] <= .5 and f["wick"] <= .5,
    "var. moitié + mèches<=30%": lambda f: f["close"] <= .5 and f["wick"] <= .3,
    "var. moitié + mèches<=40%": lambda f: f["close"] <= .5 and f["wick"] <= .4,
    "var. moitié + mèches<=60%": lambda f: f["close"] <= .5 and f["wick"] <= .6,
    "var. moitié + chaque mèche<=50% du corps": lambda f: f["close"] <= .5 and f["maxw"] <= .5,
    "var. PRINCIPAL + B2 >= 1,5 ATR": lambda f: f["close"] <= .5 and f["wick"] <= .5 and f["big"] >= 1.5,
}


def replay(path: str):
    settings, cs, out = Settings.profile("rapide"), load_csv(path), []
    mine = [s for s in SETUPS if s.id in IDS]
    for i in range(99, len(cs) - 1):
        if cs[i].ts - cs[i - 99].ts != 99 * 60:
            continue
        if "".join(c.color for c in cs[i - 2: i + 1]) not in ("GRG", "RGR"):
            continue  # couleurs obligatoires de R26 et R25 : évite un calcul inutile, ne change aucun résultat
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
            out.append((cs[i].ts, sid, clear if sig and sid in sig.setups else 0.0,
                        features(cs[i - 1], cs[i], ctx.atr), res))
    return asset_name(path), out


def main(folders) -> None:
    files = [p for f in folders for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    rows = {}
    with ProcessPoolExecutor() as ex:
        for a, out in ex.map(replay, files, chunksize=1):
            rows.update({(a, ts, sid): (c, f, res) for ts, sid, c, f, res in out})
    stamps = [k[1] for k in rows]
    middle = (min(stamps) + max(stamps)) / 2
    loc = lambda t: datetime.fromtimestamp(t, TZ)
    print(f"{len({k[0] for k in rows})} paires, {loc(min(stamps))} -> {loc(max(stamps))}, milieu {loc(middle)}")
    for sid in IDS:
        for name, rule in RULES.items():
            kept = {k: v for k, v in rows.items() if k[2] == sid and rule(v[1])}
            best = {}  # règles d'envoi du robot appliquées après le filtre : un seul marché par bougie
            for (a, ts, _), (c, f, res) in kept.items():
                if c >= MIN_CLARITY and c > best.get(ts, ("", 0))[1]:
                    best[ts] = (a, c)
            st = defaultdict(Stats)
            for (a, ts, _), (c, f, res) in kept.items():
                for n, r in zip(EXPIRIES, res):
                    if r is None:
                        continue
                    st[n, "total"].add(r)
                    st[n, "moitie1" if ts < middle else "moitie2"].add(r)
                    if best.get(ts, ("",))[0] == a:
                        st[n, "robot"].add(r)
                    if name in (MAIN, STRICT, "sans filtre"):
                        st[n, "mois " + loc(ts).strftime("%Y-%m")].add(r)
            print(f"\n## {sid} {name} : {len(kept)} signaux")
            for key in sorted(st):
                print(f"{key[0]} min;{key[1]};{line(st[key])}")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
