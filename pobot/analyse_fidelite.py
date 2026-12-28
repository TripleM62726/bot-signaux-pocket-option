"""Ce que changent les écarts entre le robot et les PDF (vérification du 28/12/2026). Ne touche pas au robot.

Usage : python -m pobot.analyse_fidelite DOSSIER [DOSSIER...]   (dossiers de ACTIF_60s.csv)
Trois versions de chaque setup : « service » (robot actuel), « figure » (détecteur corrigé d'après la figure
du document), « filtres » (figure + marché demandé par le document : range, SNR, tendance).
Entrée à la clôture de la bougie signal, sortie 1 bougie après, égalités remboursées.
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone

from .backtest import Stats, asset_name, outcome
from .candles import is_doji, load_csv
from .context import Settings, build_context
from .engine import blocked_reason, pattern_ok
from .patterns import CALL, PUT, SETUPS, SETUPS_BY_ID, Setup, colors

WINDOW = 400
BE92 = 1 / 1.92


# ---------------------------------------------------------------- Détecteurs corrigés d'après les figures
def r19(cs, ctx):
    g, b1, b2 = cs[-3:]
    ok = ctx.trend == 1 and g.green and b1.red and b2.green and b2.high <= b1.high + ctx.touch_tol and b2.close < b1.open
    return CALL if ok else None


def r20(cs, ctx):
    r, b1, b2 = cs[-3:]
    ok = ctx.trend == -1 and r.red and b1.green and b2.red and b2.low >= b1.low - ctx.touch_tol and b2.close > b1.open
    return PUT if ok else None


def r27(cs, ctx):
    """Les trois bougies de la boîte ne cassent pas B1 avec leur corps (leurs mèches peuvent dépasser)."""
    b1, inside, d = cs[-5], cs[-4:-1], cs[-1]
    ok = (b1.green and not is_doji(b1) and colors(inside) == "RRR"
          and all(c.bottom >= b1.open - ctx.touch_tol and c.top <= b1.close + ctx.touch_tol for c in inside)
          and d.green and d.close > b1.high and d.open <= min(c.bottom for c in inside))
    return CALL if ok else None


def r28(cs, ctx):
    b1, inside, d = cs[-5], cs[-4:-1], cs[-1]
    ok = (b1.red and not is_doji(b1) and colors(inside) == "GGG"
          and all(c.top <= b1.open + ctx.touch_tol and c.bottom >= b1.close - ctx.touch_tol for c in inside)
          and d.red and d.close < b1.low and d.open >= max(c.top for c in inside))
    return PUT if ok else None


def q5(cs, ctx):
    a, b, c = cs[-3:]
    ok = (ctx.trend == 0 and colors([a, b, c]) == "RRG" and b.high <= a.high
          and all(x.lower_wick >= 0.4 * x.body for x in (a, b)))
    return PUT if ok else None


def seq_bull(cs, ctx):
    """La dernière lettre de GRRG / RGRG / GGRG / GGGRG est la bougie à prendre, pas une bougie à attendre."""
    return CALL if colors(cs[-3:]) in ("GRR", "RGR", "GGR") else None


def seq_bear(cs, ctx):
    return PUT if colors(cs[-3:]) in ("RGG", "GRG", "RRG") else None


def ug10(cs, ctx):
    """Tendance ; la bougie laisse une grande mèche : la suivante va la remplir."""
    c = cs[-1]
    if ctx.trend == -1 and c.red and c.lower_wick >= 2 * c.body and c.lower_wick > c.upper_wick:
        return PUT
    if ctx.trend == 1 and c.green and c.upper_wick >= 2 * c.body and c.upper_wick > c.lower_wick:
        return CALL
    return None


FIXED = {
    **{k: replace(SETUPS_BY_ID[k], detect=f) for k, f in
       (("R19", r19), ("R20", r20), ("R27", r27), ("R28", r28), ("Q5", q5))},
    **{k: replace(SETUPS_BY_ID[k], detect=f, lookback=3) for k, f in (("SEQ_BULL", seq_bull), ("SEQ_BEAR", seq_bear))},
    **{k: replace(SETUPS_BY_ID[k], allow_hammer=True) for k in ("R21", "R22", "UG6", "UG7")},
    "UG10": Setup("UG10", "Ultimate Guide", "Grande mèche à remplir", ug10, 1, allow_hammer=True),
}


# ---------------------------------------------------------------- Marché demandé par le document
def in_range(cs, ctx, d, n):
    return ctx.trend == 0


def on_snr(cs, ctx, d, n):
    """Une bougie du pattern touche un niveau."""
    return any(c.low - ctx.touch_tol <= lv <= c.high + ctx.touch_tol for c in cs[-n:] for lv in ctx.levels)


def with_trend(cs, ctx, d, n):
    return ctx.trend == (1 if d == CALL else -1)


def trending(cs, ctx, d, n):
    return ctx.trend != 0


FILTERS = {
    **dict.fromkeys(("R3", "R4"), (on_snr,)),
    **dict.fromkeys(("R5", "R6", "R9", "R10", "R15", "R16", "R23", "R24", "R27", "R28", "R29", "R30"), (in_range,)),
    **dict.fromkeys(("R11", "R12"), (on_snr, with_trend)),
    **dict.fromkeys(("R17", "R18", "R21", "R22", "R25", "R26"), (on_snr, in_range)),
    **dict.fromkeys(("UG1", "UG2", "UG5", "UG6", "UG7", "UG8", "UG9"), (trending,)),
}
IDS = sorted(set(FIXED) | set(FILTERS), key=lambda k: ([s.id for s in SETUPS] + ["UG10"]).index(k))


def replay(path: str):
    s, out = Settings.profile("rapide"), []
    cs = load_csv(path)
    for i in range(WINDOW - 1, len(cs) - 1):
        if cs[i + 1].ts - cs[i].ts != 60 or cs[i].ts - cs[i - 99].ts != 99 * 60:
            continue
        w = cs[i - WINDOW + 1: i + 1]
        ctx = build_context(w, s)
        if blocked_reason(w, ctx):
            continue
        for k in IDS:
            old = SETUPS_BY_ID.get(k)
            new = FIXED.get(k, old)
            if old and pattern_ok(w, old):
                d = old.detect(w, ctx)
                if d:
                    out.append((cs[i].ts, k, "service", outcome(d, cs[i].close, cs[i + 1].close)))
            if pattern_ok(w, new):
                d = new.detect(w, ctx)
                if d:
                    r = outcome(d, cs[i].close, cs[i + 1].close)
                    out.append((cs[i].ts, k, "figure", r))
                    if all(f(w, ctx, d, max(new.lookback, 1)) for f in FILTERS.get(k, ())):
                        out.append((cs[i].ts, k, "filtres", r))
    return asset_name(path), len(cs), out


def main(folders) -> None:
    paths = [p for f in folders for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    with ProcessPoolExecutor() as ex:
        res = list(ex.map(replay, paths, chunksize=1))
    trades = {(a, ts, k, v): r for a, _, rows in res for ts, k, v, r in rows}  # recouvrement éventuel entre dossiers
    stamps = sorted({ts for _, ts, _, _ in trades})
    middle = (stamps[0] + stamps[-1]) // 2
    day = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%d/%m/%Y")
    print(f"{sum(n for _, n, _ in res)} bougies, {len(paths)} fichiers, {day(stamps[0])} -> {day(stamps[-1])}, coupure {day(middle)}")
    g = defaultdict(Stats)
    for (_, ts, k, v), r in trades.items():
        for key in ((k, v, "tout"), (k, v, "1" if ts < middle else "2"), ("TOTAL", v, "tout")):
            g[key].add(r)
    print(f"seuil {BE92:.1%} (gain 92 %)\nsetup;version;trades;reussite;moitie1;moitie2")
    for k in IDS + ["TOTAL"]:
        for v in ("service", "figure", "filtres"):
            t = g[k, v, "tout"]
            print(f"{k};{v};{t.n};{t.winrate():.1%};{g[k, v, '1'].winrate():.1%};{g[k, v, '2'].winrate():.1%}")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
