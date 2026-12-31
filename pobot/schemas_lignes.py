"""Rejoue tous les setups sur un dossier ACTIF_60s.csv et garde, pour chaque trade, ses 5 dernières bougies.

Usage : python -m pobot.schemas_lignes DOSSIER SORTIE   (écrit SORTIE/ACTIF__DOSSIER.npz)
Règles actuelles du robot, bougies de 1 min, entrée à la clôture ; résultats à 1, 3 et 5 min (1 gagné, -1 perdu, 0 égalité, 9 inconnu).
"""
from __future__ import annotations

import glob
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from functools import partial

import numpy as np

from .backtest import asset_name, outcome
from .candles import load_csv
from .context import Settings, build_context
from .engine import blocked_reason, detect
from .patterns import SETUPS

WINDOW, CONTIGUOUS, N = 300, 25, 5
EXPIRIES = (1, 3, 5)


def replay(path: str, out: str, tag: str):
    settings, cs = Settings.profile("rapide"), load_csv(path)
    ts, sid, dr, res, vec = [], [], [], [], []
    for i in range(settings.min_history - 1, len(cs) - 1):
        t = cs[i].ts
        if cs[i + 1].ts - t != 60 or t - cs[i - CONTIGUOUS + 1].ts != 60 * (CONTIGUOUS - 1):
            continue
        w = cs[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(w, settings)
        if blocked_reason(w, ctx):
            continue
        hits = [(k, d) for k, s in enumerate(SETUPS) for d in [detect(w, ctx, s)] if d]
        if not hits:
            continue
        # unité de taille : amplitude moyenne des 20 bougies d'avant le schéma ; prix comptés depuis la clôture du signal
        unit = sum(c.range for c in cs[i - 24: i - 4]) / 20 or 1e-12
        shape = [(p - cs[i].close) / unit for c in cs[i - N + 1: i + 1] for p in (c.open, c.high, c.low, c.close)]
        call = [outcome("CALL", cs[i].close, cs[i + n].close)
                if i + n < len(cs) and cs[i + n].ts - t == 60 * n else 9 for n in EXPIRIES]
        for k, d in hits:
            ts.append(t); sid.append(k); dr.append(1 if d == "CALL" else -1); vec.append(shape)
            res.append([r if r == 9 or d == "CALL" else -r for r in call])
    a = asset_name(path)
    np.savez_compressed(os.path.join(out, f"{a}__{tag}.npz"), ts=np.array(ts, np.int64), sid=np.array(sid, np.uint8),
                        dir=np.array(dr, np.int8), res=np.array(res, np.int8).reshape(-1, 3),
                        vec=np.array(vec, np.float32).reshape(-1, 4 * N))
    return f"{a} {len(cs)} bougies, {len(ts)} trades"


if __name__ == "__main__":
    src, dst = sys.argv[1:3]
    os.makedirs(dst, exist_ok=True)
    with ProcessPoolExecutor() as ex:
        for m in ex.map(partial(replay, out=dst, tag=os.path.basename(src.rstrip("/"))),
                        sorted(glob.glob(os.path.join(src, "*_60s.csv"))), chunksize=1):
            print(m, flush=True)
