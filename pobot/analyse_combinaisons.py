"""Recherche de la meilleure combinaison de R6, R25 ou R10 avec 2 ou 3 indicateurs (demande de Mike, 28/12/2026).

Usage : python -m pobot.analyse_combinaisons CHOIX[,CHOIX2...] CONTROLE[,CONTROLE2...]   (dossiers de pobot.historique)
Toutes les combinaisons sont notées sur la période CHOIX ; seules les meilleures sont jugées sur CONTROLE, jamais utilisée
pour choisir. Expiration 1 minute, égalités remboursées. N'affiche que des statistiques.
Chaque condition est « avec » (l'indicateur va dans le sens du trade) ou « contre » (sens opposé) ; « survente » vaut
achat quand l'indicateur est trop bas et vente quand il est trop haut.
"""
from __future__ import annotations

import glob
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from itertools import combinations

import numpy as np

from .analyse import BE, TZ, p_value
from .analyse_confluence import rsi, smma
from .analyse_mois import WINDOW
from .backtest import asset_name, outcome
from .candles import load_csv
from .context import Settings, build_context, ema
from .engine import blocked_reason, pattern_ok
from .patterns import SETUPS

IDS = ("R6", "R25", "R10")
WARMUP = 200
GOAL = 0.60
MIN_TRADES = (300, 1000)
SHUFFLES = 10


def roll(x: np.ndarray, n: int, f) -> np.ndarray:
    """f sur les n dernières valeurs, valeur courante comprise (nan au début)."""
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = f(np.lib.stride_tricks.sliding_window_view(x, n), axis=1)
    return out


def features(cs) -> tuple[dict, dict]:
    """(séries signées +1/-1/0, séries neutres vrai/faux) par bougie, avec les seules bougies passées. Clé = (famille, réglage)."""
    o, h, l, c = (np.array([getattr(x, k) for x in cs], dtype=float) for k in ("open", "high", "low", "close"))
    E = lambda x, n: np.array(ema(list(x), n))
    S = lambda x, n: np.array(smma(list(x), n))
    side = lambda x: np.nan_to_num(np.sign(x)).astype(np.int8)
    ext = lambda x, lo, hi: (x < lo).astype(np.int8) - (x > hi).astype(np.int8)
    sg, ne = {}, {}
    for n in (7, 14, 21):
        r = np.array(rsi(list(c), n))
        sg["RSI", f"RSI {n} côté 50"] = side(r - 50)
        sg["RSI", f"RSI {n} survente 30/70"] = ext(r, 30, 70)
        sg["RSI", f"RSI {n} survente 40/60"] = ext(r, 40, 60)
    for n in (5, 14):
        hi, lo = roll(h, n, np.max), roll(l, n, np.min)
        k = np.nan_to_num(np.where(hi > lo, 100 * (c - lo) / np.where(hi > lo, hi - lo, 1), 50), nan=50.0)
        k = np.nan_to_num(roll(k, 3, np.mean), nan=50.0)
        d = np.nan_to_num(roll(k, 3, np.mean), nan=50.0)
        sg["STOCH", f"Stochastique {n},3,3 %K/%D"] = side(k - d)
        sg["STOCH", f"Stochastique {n},3,3 survente 20/80"] = ext(k, 20, 80)
    for a, b, s in ((12, 26, 9), (6, 13, 5)):
        m = E(c, a) - E(c, b)
        sg["MACD", f"MACD {a},{b},{s} ligne/signal"] = side(m - E(m, s))
        sg["MACD", f"MACD {a},{b},{s} côté 0"] = side(m)
    for a, b in ((3, 10), (9, 21), (20, 50)):
        sg["EMA", f"EMA {a}/{b}"] = side(E(c, a) - E(c, b))
    sg["EMA", "prix/EMA 100"] = side(c - E(c, 100))
    for n, w in ((20, 2.0), (20, 2.5), (10, 2.0)):
        mid, sd = roll(c, n, np.mean), roll(c, n, np.std)
        sg["BB", f"Bollinger {n},{w:g} hors bande"] = (c < mid - w * sd).astype(np.int8) - (c > mid + w * sd).astype(np.int8)
        if w == 2.0:
            sg["BB", f"Bollinger {n} côté milieu"] = side(c - mid)
    tp = (h + l + c) / 3
    for n in (14, 20):
        mid = roll(tp, n, np.mean)
        dev = np.full(len(tp), np.nan)
        dev[n - 1:] = np.abs(np.lib.stride_tricks.sliding_window_view(tp, n) - mid[n - 1:, None]).mean(axis=1)
        cci = np.nan_to_num((tp - mid) / np.where(dev > 0, 0.015 * dev, np.inf))
        sg["CCI", f"CCI {n} côté 0"] = side(cci)
        sg["CCI", f"CCI {n} survente 100"] = ext(cci, -100, 100)
    for n in (5, 10, 20):
        m = np.zeros(len(c))
        m[n:] = c[n:] - c[:-n]
        sg["MOM", f"Momentum {n}"] = side(m)
    pc = np.concatenate(([c[0]], c[:-1]))
    tr = np.maximum(h - l, np.maximum(abs(h - pc), abs(l - pc)))
    up, dn = np.diff(h, prepend=h[0]), -np.diff(l, prepend=l[0])
    pdm, mdm = np.where((up > dn) & (up > 0), up, 0.0), np.where((dn > up) & (dn > 0), dn, 0.0)
    for n in (7, 14):
        a, b = S(pdm, n), S(mdm, n)
        adx = S(100 * abs(a - b) / np.where(a + b > 0, a + b, 1), n)
        sg["ADX", f"DI+/DI- {n}"] = side(a - b)
        ne["ADX", f"ADX {n} > 25"], ne["ADX", f"ADX {n} < 20"] = adx > 25, adx < 20
    med = (h + l) / 2
    jaw, teeth, lips = (np.concatenate((np.full(s, np.nan), S(med, n)[:-s])) for n, s in ((13, 8), (8, 5), (5, 3)))
    sg["ALLI", "Alligator 13,8,5"] = ((lips > teeth) & (teeth > jaw)).astype(np.int8) - ((lips < teeth) & (teeth < jaw)).astype(np.int8)
    for n, w in ((10, 3.0), (7, 2.0)):
        a, t = S(tr, n), np.zeros(len(c), dtype=np.int8)
        ub, lb, cur = med + w * a, med - w * a, 1
        fu, fl = ub[0], lb[0]
        for i in range(1, len(c)):
            fu = ub[i] if ub[i] < fu or c[i - 1] > fu else fu
            fl = lb[i] if lb[i] > fl or c[i - 1] < fl else fl
            cur = 1 if c[i] > fu else -1 if c[i] < fl else cur
            t[i] = cur
        sg["SUPER", f"Supertrend {n},{w:g}"] = t
    ratio = S(tr, 14) / np.maximum(S(tr, 60), 1e-15)
    ne["ATR", "volatilité en hausse (ATR 14/60 > 1,1)"], ne["ATR", "volatilité en baisse (ATR 14/60 < 0,9)"] = ratio > 1.1, ratio < 0.9
    return sg, ne


def replay(path: str):
    """(actif, noms des conditions, horodatage, setup, résultat ±1, matrice conditions)."""
    cs = load_csv(path)
    settings = Settings.profile("rapide")
    setups = [s for s in SETUPS if s.id in IDS]
    rows = []
    for i in range(WARMUP, len(cs) - 1):
        if cs[i + 1].ts - cs[i].ts != 60 or cs[i].ts - cs[i - 99].ts != 60 * 99:
            continue
        win = cs[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(win, settings)
        if blocked_reason(win, ctx):
            continue
        for s in setups:
            d = s.detect(win, ctx) if pattern_ok(win, s) else None
            if d:
                r = outcome(d, cs[i].close, cs[i + 1].close)
                if r:  # égalité : mise remboursée, hors du taux de réussite
                    rows.append((i, IDS.index(s.id), 1 if d == "CALL" else -1, r))
    sg, ne = features(cs)
    names = [(f, f"{k} {w}") for (f, k) in sg for w in ("avec", "contre")] + list(ne)
    a = np.array(rows, dtype=np.int64).reshape(-1, 4)
    i, d = a[:, 0], a[:, 2]
    cols = [x for v in sg.values() for x in (v[i] == d, v[i] == -d)] + [v[i] for v in ne.values()]
    ts = np.array([c.ts for c in cs])[i]
    return asset_name(path), names, ts, a[:, 1], a[:, 3], np.array(cols, dtype=bool).T.reshape(len(a), len(names))


def load(folders: str):
    paths = [p for f in folders.split(",") for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    with ProcessPoolExecutor() as ex:
        res = list(ex.map(replay, paths, chunksize=1))
    asset = np.concatenate([np.full(len(r[2]), hash_name(r[0], res)) for r in res])
    ts, sid, r, x = (np.concatenate([q[k] for q in res]) for k in (2, 3, 4, 5))
    _, first = np.unique(np.stack([asset, ts, sid]), axis=1, return_index=True)  # recouvrement éventuel entre dossiers
    return res[0][1], sorted({q[0] for q in res}), ts[first], sid[first], r[first], x[first]


def hash_name(a: str, res) -> int:
    return sorted({q[0] for q in res}).index(a)


def configs(names):
    """Combinaisons de 2 et 3 conditions, toutes de familles différentes."""
    fam = [f for f, _ in names]
    pairs = [(a, b) for a, b in combinations(range(len(names)), 2) if fam[a] != fam[b]]
    return pairs, [[c for c in range(b + 1, len(names)) if fam[c] not in (fam[a], fam[b])] for a, b in pairs]


def evaluate(x, wins, pairs, thirds):
    """(trades, gains) de chaque configuration ; wins = colonnes 0/1 (résultat réel, puis résultats mélangés)."""
    f = x.astype(np.float32)
    n, w = [], []
    for (a, b), cs in zip(pairs, thirds):
        m = x[:, a] & x[:, b]
        sub = f[m]
        sub = np.concatenate((np.ones((len(sub), 1), np.float32), sub[:, cs]), axis=1)
        n.append(sub.sum(axis=0))
        w.append(sub.T @ wins[m])
    return np.concatenate(n).astype(np.int64), np.concatenate(w).round().astype(np.int64)


def rate(w, n):
    return f"{w / n:.1%} ({n})" if n else "aucun trade"


def search(names, train, test, label):
    """Note tout sur train, puis juge les meilleures configurations sur test."""
    pairs, thirds = configs(names)
    combos = [t for (a, b), cs in zip(pairs, thirds) for t in [(a, b)] + [(a, b, c) for c in cs]]
    rng = np.random.default_rng(1)
    print(f"\n# {label} : {len(combos)} combinaisons d'indicateurs, pour chaque setup et pour les trois ensemble")
    for who, ids in [(s, [k]) for k, s in enumerate(IDS)] + [("R6+R25+R10", [0, 1, 2])]:
        (s1, r1, x1), (s2, r2, x2) = ((d[1], d[2], d[3]) for d in (train, test))
        m1, m2 = np.isin(s1, ids), np.isin(s2, ids)
        r1, x1, r2, x2 = r1[m1] > 0, x1[m1], r2[m2] > 0, x2[m2]
        real = np.stack([r1] + [rng.permutation(r1) for _ in range(SHUFFLES)], axis=1).astype(np.float32)
        n1, w1 = evaluate(x1, real, pairs, thirds)
        n2, w2 = evaluate(x2, r2[:, None].astype(np.float32), pairs, thirds)
        w2 = w2[:, 0]
        print(f"\n## {who} seul : choix {rate(r1.sum(), len(r1))}, contrôle {rate(r2.sum(), len(r2))}")
        for need in MIN_TRADES:
            ok = np.flatnonzero(n1 >= need)
            if not len(ok):
                print(f"[{need} trades et plus] aucune configuration")
                continue
            p1 = w1[ok] / n1[ok][:, None]
            order = ok[np.argsort(-p1[:, 0], kind="stable")]
            goal = ok[p1[:, 0] >= GOAL]
            above = ok[p1[:, 0] > BE]
            held = lambda idx, lim: int(((w2[idx] > lim * n2[idx]) & (n2[idx] > 0)).sum())
            top = order[:100]
            print(f"[{need} trades et plus] {len(ok)} configurations ; >= 60 % au choix : {len(goal)} "
                  f"(par hasard, résultats mélangés : {(p1[:, 1:] >= GOAL).sum(axis=0).mean():.0f}), encore >= 60 % au contrôle : {held(goal, GOAL - 1e-9)} ; "
                  f"> {BE:.1%} au choix : {len(above)} (par hasard : {(p1[:, 1:] > BE).sum(axis=0).mean():.0f}), encore au contrôle : {held(above, BE)}")
            print(f"  meilleur taux au choix {p1[:, 0].max():.1%}, meilleur taux avec des résultats mélangés : "
                  + " ".join(f"{v:.1%}" for v in p1[:, 1:].max(axis=0)))
            print(f"  les 100 meilleures : choix {rate(w1[top, 0].sum(), n1[top].sum())}, contrôle {rate(w2[top].sum(), n2[top].sum())}")
            for j in order[:5]:
                print(f"  {' + '.join(names[c][1] for c in combos[j])} ; choix {rate(w1[j, 0], n1[j])} ; contrôle {rate(w2[j], n2[j])}, p {p_value(int(w2[j]), int(n2[j])):.3f}")


def main(train: str, test: str) -> None:
    names, a1, *d1 = load(train)
    _, a2, *d2 = load(test)
    fmt = lambda t: datetime.fromtimestamp(int(t), TZ).strftime("%d/%m/%Y %H:%M")
    print(f"COMBINAISONS\nchoix : {len(a1)} paires, {fmt(d1[0].min())} -> {fmt(d1[0].max())}\n"
          f"contrôle : {len(a2)} paires, {fmt(d2[0].min())} -> {fmt(d2[0].max())}\n{len(names)} conditions, seuil {BE:.1%}")
    search(names, d1, d2, "Choix sur la période récente, contrôle sur la plus ancienne")
    search(names, d2, d1, "Sens inverse : choix sur la période ancienne, contrôle sur la récente")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
