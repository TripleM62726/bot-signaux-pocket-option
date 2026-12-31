"""Backtest de « OTC Reaction Sniper V2.1 » (document envoyé par Mike le 31/12/2026), setups A et B.

Usage : python -m pobot.analyse_reaction_sniper [--debut AAAA-MM-JJ] DOSSIER [DOSSIER...]   (dossiers de ACTIF_60s.csv)
Test PRINCIPAL : toutes les conditions du setup sont obligatoires. Entrée à la clôture de la bougie de
confirmation, égalités remboursées, sorties qui tombent dans un trou écartées.

Donné par le document : EMA 20/50, RSI 14, Bollinger 20/2, ATR 14 (RMA) / sa moyenne sur 20, pivots 3+3,
100 bougies d'historique, tolérance 0,15 ATR, corps de cassure >= 60 %, 2 tests du niveau, confirmation
sur la bougie qui suit le balayage, barème du score.
Absent du document, FIXÉ PAR CLAUDE AVANT DE VOIR LES RÉSULTATS :
- pente = variation de l'EMA 20 sur 5 bougies, en ATR ; « peu inclinée » : moins de 0,5
- RANGE : pente < 0,5, écart EMA 20/50 < 1 ATR, au moins 2 passages du prix de part et d'autre de l'EMA 20 en 20 bougies
- TENDANCE : EMA dans l'ordre, pente >= 0,5 et écart >= 0,5 ATR dans le même sens
- INSTABLE : ratio ATR > 2 ou au moins 3 croisements EMA 20/50 en 50 bougies ; ratio < 0,7 : pas d'entrée
- mèche significative : au moins 50 % de la bougie
- niveau mort dès qu'une bougie clôture au-delà de la tolérance ; niveau = l'extrême des touches
- reprise du RSI (A) : il remonte sur la confirmation, et (il était sous 30 dans les 5 bougies et repasse au-dessus,
  ou divergence avec la dernière touche)
- confirmation : A, bougie dans le sens du signal clôturant au-delà de la clôture du balayage ;
  B, bougie dans le sens du signal clôturant du bon côté du niveau, touche sur cette bougie ou la précédente
- retest attendu 10 bougies au plus, annulé par une clôture de l'autre côté du niveau
- régime lu à la clôture de la confirmation
Les order blocks ne figurent ni dans les règles finales ni dans le score : non testés.
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from math import sqrt

from .analyse_smc_sniper import BE, TZ, ema, line, result, rsi_wilder
from .backtest import Stats, asset_name
from .candles import load_csv

WARMUP = 300
EXPIRIES = (1, 2, 3, 4, 5)
MAIN = "PRINCIPAL"
DEFAULT = dict(slope=.5, wick=.5, touches=2, wait=10, vmax=2.0, regime=True, rsi=True, confirm_high=False, bb=False, score=0)
VARIANTS = {
    MAIN: {},
    "score >= 85 au lieu de tout obligatoire": dict(score=85),
    "score >= 75 au lieu de tout obligatoire": dict(score=75),
    "volatilité normale seulement (0,7 à 1,5)": dict(vmax=1.5),
    "avec Bollinger": dict(bb=True),
    "sans filtre de marché": dict(regime=False),
    "sans RSI": dict(rsi=False),
    "pente 0,25": dict(slope=.25),
    "pente 1": dict(slope=1.0),
    "mèche 30 %": dict(wick=.3),
    "niveau touché 1 fois": dict(touches=1),
    "niveau touché 3 fois": dict(touches=3),
    "retest en 5 bougies": dict(wait=5),
    "retest en 20 bougies": dict(wait=20),
    "confirmation A au-delà de la mèche du balayage": dict(confirm_high=True),
    "idée nue : niveau touché 1 fois, sans filtre de marché ni RSI": dict(touches=1, regime=False, rsi=False),
}


def sma(v, n):
    out, s = [None] * len(v), 0.0
    for i, x in enumerate(v):
        s += x or 0.0
        if i >= n:
            s -= v[i - n] or 0.0
        if i >= n - 1 and v[i - n + 1] is not None:
            out[i] = s / n
    return out


def rma_atr(hi, lo, cl, n=14):
    out, a = [None] * len(cl), 0.0
    for i in range(len(cl)):
        tr = hi[i] - lo[i] if i == 0 else max(hi[i], cl[i - 1]) - min(lo[i], cl[i - 1])
        a = a + tr / n if i < n else (a * (n - 1) + tr) / n
        if i >= n - 1:
            out[i] = a
    return out


def prepare(cs):
    """Indicateurs vus côté CALL ; mirror() donne le côté PUT."""
    d = dict(ts=[c.ts for c in cs], op=[c.open for c in cs], hi=[c.high for c in cs], lo=[c.low for c in cs],
             cl=[c.close for c in cs])
    cl, n = d["cl"], len(cs)
    d["e20"], d["e50"], d["rsi"] = ema(cl, 20), ema(cl, 50), rsi_wilder(cl)
    d["atr"] = rma_atr(d["hi"], d["lo"], cl)
    m = sma(d["atr"], 20)
    d["ratio"] = [None if not b else a / b for a, b in zip(d["atr"], m)]
    d["px"], d["ex"] = crossings(cl, d["e20"], 20), crossings(d["e20"], d["e50"], 50)
    mid, d["bb"], width = sma(cl, 20), [None] * n, [None] * n
    for i in range(19, n):
        sd = sqrt(sum((x - mid[i]) ** 2 for x in cl[i - 19: i + 1]) / 20)
        d["bb"][i], width[i] = (mid[i] - 2 * sd, mid[i] + 2 * sd), 4 * sd
    # compression : largeur dans le quart le plus bas des 100 dernières bougies
    d["tight"] = [i >= 120 and sum(w < width[i] for w in width[i - 99: i + 1]) < 25 for i in range(n)]
    return d


def crossings(a, b, n):
    """Nombre de changements de côté de a par rapport à b sur les n dernières bougies."""
    side, flips, out, s = 0, [0] * len(a), [], 0
    for i, (x, y) in enumerate(zip(a, b)):
        k = 0 if x is None or y is None else (x > y) - (x < y)
        if k and side and k != side:
            flips[i] = 1
        side = k or side
        s += flips[i] - (flips[i - n] if i >= n else 0)
        out.append(s)
    return out


def mirror(d):
    neg = lambda v: [None if x is None else -x for x in v]
    m = dict(d, op=neg(d["op"]), hi=neg(d["lo"]), lo=neg(d["hi"]), cl=neg(d["cl"]), e20=neg(d["e20"]), e50=neg(d["e50"]),
             rsi=[None if x is None else 100 - x for x in d["rsi"]],
             bb=[None if x is None else (-x[1], -x[0]) for x in d["bb"]])
    return m


def regime(d, i, slope=.5):
    """RANGE / UP / DOWN / UNSTABLE / None (entre deux), à la clôture de i."""
    a = d["atr"][i]
    if d["ratio"][i] is None or d["e50"][i - 5] is None or not a:
        return None
    if d["ratio"][i] > 2 or d["ex"][i] >= 3:
        return "UNSTABLE"
    s, gap = (d["e20"][i] - d["e20"][i - 5]) / a, (d["e20"][i] - d["e50"][i]) / a
    if abs(s) < slope:
        return "RANGE" if abs(gap) < 1 and d["px"][i] >= 2 else None
    if s * gap > 0 and abs(gap) >= .5:
        return "UP" if s > 0 else "DOWN"
    return None


def levels(pivots, tol, touches):
    """Supports : (niveau le plus bas du groupe, dernière touche) pour chaque groupe assez testé."""
    for p in pivots:
        g = [q for q in pivots if abs(q[1] - p[1]) <= tol]
        if len(g) >= touches:
            yield min(q[1] for q in g), g[-1][0]


def calls(d, **changes):
    """Signaux CALL : liste de (indice de la bougie de confirmation, setup)."""
    p = {**DEFAULT, **changes}
    op, hi, lo, cl, atr, rsi, ratio = (d[k] for k in ("op", "hi", "lo", "cl", "atr", "rsi", "ratio"))
    lows, highs = [], []       # creux et sommets encore valides : (indice, prix)
    sweep = brk = None         # (barre, dernière touche) ; [niveau, barre, tolérance]
    out = []

    def keep(i, setup, ok_rsi, ok_confirm, ok_bb, retest=True):
        if p["bb"] and not ok_bb:
            return False
        vol = .7 <= ratio[i] <= p["vmax"]
        r = regime(d, i, p["slope"])
        market = r == ("RANGE" if setup == "A" else "UP")
        order = abs(d["e20"][i] - d["e50"][i]) < atr[i] if setup == "A" else d["e20"][i] > d["e50"][i]
        if p["score"]:
            return r != "UNSTABLE" and (20 + 20 * market + 20 * retest + 10 * ok_rsi + 10 * order + 10 * ok_confirm
                                        + 10 * vol) >= p["score"]
        return (vol and ok_confirm and retest and (ok_rsi or not p["rsi"]) and (market or not p["regime"])
                and (setup == "A" or order))

    for i in range(60, len(cl)):
        if not atr[i] or ratio[i] is None:
            sweep = brk = None
            continue
        green, tol = cl[i] > op[i], .15 * atr[i]
        # A : la bougie d'avant était un balayage
        if sweep:
            s, touch = sweep
            back = min(rsi[s - 4: s + 1]) < 30 < rsi[i] or rsi[s] > rsi[touch]
            ok = green and cl[i] > (hi[s] if p["confirm_high"] else cl[s])
            band = d["bb"][s][0]
            if keep(i, "A", back and rsi[i] > rsi[s], ok, lo[s] < band < cl[s]):
                out.append((i, "A"))
        sweep = None
        # B : cassure en attente de retest
        if brk:
            level, b, t = brk
            if cl[i] < level - t or i - b > p["wait"]:
                brk = None
            else:
                touched = lo[i] <= level + t or (i - 1 > b and lo[i - 1] <= level + t)
                early = p["score"] and i == b + 1 and not touched and green
                if (touched and green and cl[i] > level) or early:
                    if keep(i, "B", rsi[i] > 50, True, d["tight"][b - 1], touched):
                        out.append((i, "B"))
                        brk = None
                    elif touched:
                        brk = None  # seule la première confirmation compte
        lows = [q for q in lows if q[0] >= i - 100]
        highs = [q for q in highs if q[0] >= i - 100]
        rng = hi[i] - lo[i]
        if rng > 0 and min(op[i], cl[i]) - lo[i] >= p["wick"] * rng:
            hit = [x for x in levels(lows, tol, p["touches"]) if lo[i] < x[0] < cl[i]]
            if hit:
                sweep = (i, min(hit)[1])
        if rng > 0 and cl[i] - op[i] >= .6 * rng:
            neg = [(j, -v) for j, v in highs]
            hit = [-x[0] for x in levels(neg, tol, p["touches"]) if cl[i] > -x[0] + tol and cl[i - 1] <= -x[0] + tol]
            if hit:
                brk = [max(hit), i, tol]
        lows = [q for q in lows if cl[i] >= q[1] - tol]
        highs = [q for q in highs if cl[i] <= q[1] + tol]
        # pivot 3+3 confirmé à cette clôture, utilisable dès la bougie suivante
        j = i - 3
        if lo[j] < min(lo[j + 1: i + 1]) and lo[j] <= min(lo[j - 3: j]) and min(cl[j: i + 1]) >= lo[j] - tol:
            lows.append((j, lo[j]))
        if hi[j] > max(hi[j + 1: i + 1]) and hi[j] >= max(hi[j - 3: j]):
            highs.append((j, hi[j]))
    return out


def signals(d, m, **changes):
    return sorted([(i, 1, s) for i, s in calls(d, **changes)] + [(i, -1, s) for i, s in calls(m, **changes)])


def replay(job):
    asset, paths, start = job
    book = {}
    for path in paths:
        book.update((c.ts, c) for c in load_csv(path))
    cs = [book[t] for t in sorted(book)]
    d = prepare(cs)
    m, ts, cl = mirror(d), d["ts"], d["cl"]
    first = next((i for i, t in enumerate(ts) if t >= start), len(ts))
    first = max(first, WARMUP)
    regimes = defaultdict(int)
    for i in range(first, len(ts)):
        regimes[str(regime(d, i))] += 1
    out = {name: [(ts[i], k, s, str(regime(d, i)), [result(ts, cl, i, k, n) for n in EXPIRIES], result(ts, cl, i, k, 3, 1))
                  for i, k, s in signals(d, m, **ch) if i >= first] for name, ch in VARIANTS.items()}
    ratio = [x for x in d["ratio"][first:] if x is not None]
    vol = (sum(x < .7 for x in ratio), sum(x > 1.5 for x in ratio), sum(x > 2 for x in ratio), len(ratio))
    return asset, len(cs) - first, sum(b - a != 60 for a, b in zip(ts[first:], ts[first + 1:])), ts[first], ts[-1], regimes, vol, out


def main(argv) -> None:
    start = 0
    if argv[0] == "--debut":
        start, argv = datetime.fromisoformat(argv[1]).replace(tzinfo=TZ).timestamp(), argv[2:]
    files = defaultdict(list)
    for f in argv:
        for p in sorted(glob.glob(os.path.join(f, "**", "*_60s.csv"), recursive=True)):
            files[asset_name(p)].append(p)
    loc = lambda t: datetime.fromtimestamp(t, TZ)
    short = lambda t: loc(t).strftime("%d/%m/%Y %H:%M")
    rows, regimes, vol, n_c = defaultdict(list), defaultdict(int), [0] * 4, 0
    with ProcessPoolExecutor() as ex:
        for a, n, gaps, t0, t1, rg, v, out in ex.map(replay, [(a, files[a], start) for a in sorted(files)]):
            n_c += n
            vol = [x + y for x, y in zip(vol, v)]
            for k, x in rg.items():
                regimes[k] += x
            print(f"PAIRE {a} {n} bougies {short(t0)} -> {short(t1)}, {gaps} trous, {len(out[MAIN])} signaux")
            for name, sig in out.items():
                rows[name] += [(a, *s) for s in sig]
    print(f"TOTAL {n_c} bougies, {len(files)} paires")
    print("régimes :", {k: f"{x / n_c:.1%}" for k, x in sorted(regimes.items())})
    print("ratio ATR : < 0,7 {:.2%}, > 1,5 {:.2%}, > 2 {:.3%}".format(*(x / vol[3] for x in vol[:3])))
    stamps = [r[1] for rs in rows.values() for r in rs]
    middle = (min(stamps) + max(stamps)) / 2
    print(f"milieu {short(middle)} ; seuil {BE:.2%}")
    x3 = EXPIRIES.index(3)
    for name, rs in rows.items():
        st = defaultdict(Stats)
        for a, ts, k, setup, rg, res, late in rs:
            half = "1" if ts < middle else "2"
            for s in (setup, "A+B"):
                for n, r in zip(EXPIRIES, res):
                    if r is not None:
                        st[s, "expiration", f"{n} min"].add(r)
                        if name == MAIN:
                            st[s, f"moitié {half}", f"{n} min"].add(r)
                            if n in (2, 3, 5):
                                st[s, f"paire {n} min", a].add(r)
                if late is not None:
                    st[s, "entrée 1 min plus tard", "3 min"].add(late)
                r = res[x3]
                if name == MAIN and r is not None:
                    hour = loc(ts + 60).strftime("%Hh")
                    for fam, key in (("mois", loc(ts).strftime("%Y-%m")), ("sens", "CALL" if k > 0 else "PUT"),
                                     ("heure", hour), ("paire/m" + half, a), ("heure/m" + half, hour)):
                        st[s, fam, key].add(r)
                if name == "sans filtre de marché" and r is not None:
                    st[s, "régime", rg].add(r)
        print(f"\n## {name} : {len(rs)} signaux")
        for key in sorted(st):
            if "/m" not in key[1]:
                print(f"{key[0]};{key[1]};{key[2]};{line(st[key])}")
        if name == MAIN:
            for s in ("A", "B", "A+B"):
                for fam in ("paire", "heure"):
                    ch = sorted(k[2] for k in list(st) if k[:2] == (s, fam + "/m1") and st[k].winrate() > BE)
                    tot = Stats()
                    for k in ch:
                        x = st[s, fam + "/m2", k]
                        tot.wins, tot.losses, tot.ties = tot.wins + x.wins, tot.losses + x.losses, tot.ties + x.ties
                    print(f"CHOIX {s} {fam} sur moitié 1 {ch} -> moitié 2 : {line(tot)}")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
