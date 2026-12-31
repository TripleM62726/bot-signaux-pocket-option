"""Mode 🏦 ICT-SMC, version « OTC Reaction Sniper V2.1 » (document de Mike, 31/12/2026), setups A et B.

Règles reprises À L'IDENTIQUE du test (pobot/analyse_reaction_sniper.py, règle PRINCIPAL, branche
claude/project-thread-jmzadr) : EMA 20/50, RSI 14, ATR 14 (RMA) / sa moyenne sur 20, Bollinger 20/2, pivots 3+3,
niveaux sur 100 bougies, tolérance 0,15 ATR, cassure à corps >= 60 %, niveau touché 2 fois.
  A (rejet de liquidité, marché en range) : balayage d'un support / d'une résistance avec mèche >= 50 %, puis
    bougie de confirmation ; RSI qui reprend.
  B (retest après cassure, marché en tendance) : cassure d'une résistance / d'un support, retour au niveau en
    10 bougies au plus, confirmation ; RSI du bon côté de 50 ; EMA 20/50 dans le bon ordre.
Résultat du test sur 3 mois OTC : 49 à 52 %, sous les 52,1 % qu'il faut avec 92 % de gain : NON validé.
L'ancienne stratégie ICT-SMC reste dans pobot/ict.py (USE_SNIPER = False dans live.py pour y revenir).
"""
from __future__ import annotations

from math import sqrt
from typing import Optional, Sequence

from .candles import Candle
from .engine import Signal

SETUP_IDS = ("SNIPER_A", "SNIPER_B")
MIN_CANDLES = 150
DEFAULT = dict(slope=.5, wick=.5, touches=2, wait=10, vmax=2.0, regime=True, rsi=True, confirm_high=False, bb=False, score=0)


def ema(values, n):
    """ta.ema de Pine : vide jusqu'à n valeurs, départ sur la moyenne simple."""
    out, e, a = [None] * len(values), None, 2 / (n + 1)
    for i, v in enumerate(values):
        if e is not None:
            e += a * (v - e)
        elif i == n - 1:
            e = sum(values[:n]) / n
        out[i] = e
    return out


def rsi_wilder(close, n=14):
    out, up, dn = [None] * len(close), 0.0, 0.0
    for i in range(1, len(close)):
        d = close[i] - close[i - 1]
        u, v = max(d, 0.0), max(-d, 0.0)
        if i <= n:
            up, dn = up + u / n, dn + v / n
        else:
            up, dn = (up * (n - 1) + u) / n, (dn * (n - 1) + v) / n
        if i >= n:
            out[i] = 100.0 if dn == 0 else 0.0 if up == 0 else 100 - 100 / (1 + up / dn)
    return out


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


def sniper_signal(cs: Sequence[Candle], tf: int = 60) -> Optional[Signal]:
    """Signal si la DERNIÈRE bougie (clôturée) est une bougie de confirmation A ou B. L'expiration suit le bouton
    Durée du robot, comme les autres modes (choix de Mike, 31/12)."""
    if len(cs) < MIN_CANDLES:
        return None
    d = prepare(cs)
    last = len(cs) - 1
    for direction, data in (("CALL", d), ("PUT", mirror(d))):
        hit = [s for i, s in calls(data) if i == last]
        if hit:
            names = {"A": "rejet de liquidité (range)", "B": "retest après cassure (tendance)"}
            return Signal(cs[-1].ts, direction, [f"SNIPER_{hit[0]}"],
                          notes=(f"Reaction Sniper {hit[0]} : {names[hit[0]]}",))
    return None
