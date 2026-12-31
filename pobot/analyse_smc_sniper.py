"""Backtest de « SMC OTC Sniper V1.0 » (code Pine Script envoyé par Mike le 31/12/2026, licence MPL 2.0).

Usage : python -m pobot.analyse_smc_sniper [--debut AAAA-MM-JJ] [--robot DOSSIER] DOSSIER [DOSSIER...]   (dossiers de ACTIF_60s.csv)
--debut : premier jour compté (heure d'Haïti) ; les bougies d'avant ne servent qu'à stabiliser les moyennes.
Traduction barre par barre du code, réglages par défaut = test PRINCIPAL. Entrée à la clôture du signal,
sortie à la clôture 3 minutes plus tard, égalités remboursées, sorties qui tombent dans un trou écartées.
--robot : bougies enregistrées par le robot ; leurs signaux sont aussi comptés à part.
Variantes fixées avant de voir les résultats, données seulement pour voir si tout dépend d'un réglage.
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

from .backtest import Stats, asset_name
from .candles import load_csv

TZ = ZoneInfo("America/Port-au-Prince")
BE = 1 / 1.92  # gain de 92 %
WARMUP = 3000  # bougies avant le premier signal compté : EMA 200 en M5 stabilisée
EXPIRIES = (1, 2, 3, 4, 5, 10)
DEFAULT = dict(pivot=2, window=8, lookback=8, max_age=40, ratio=1.5, min_score=85, trend=True, rsi=True, strict=False)
MAIN = "PRINCIPAL"
VARIANTS = {
    MAIN: {},
    "score minimum 75 ou 80": dict(min_score=80),
    "score minimum 100": dict(min_score=100),
    "creux/sommets sur 3 bougies": dict(pivot=3),
    "creux/sommets sur 5 bougies": dict(pivot=5),
    "creux/sommets sans égalité": dict(strict=True),
    "sans tendance M5": dict(trend=False, min_score=70),
    "sans RSI": dict(rsi=False, min_score=80),
}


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


def m5_trend(ts, close, fast=50, slow=200):
    """1 / -1 / 0 selon EMA rapide et lente de la dernière bougie M5 CLÔTURÉE (celle d'avant la M5 en cours)."""
    keys, closes = [], []
    for t, c in zip(ts, close):
        if keys and keys[-1] == t // 300:
            closes[-1] = c
        else:
            keys.append(t // 300)
            closes.append(c)
    f, s = ema(closes, fast), ema(closes, slow)
    before = {k: (0 if j == 0 or s[j - 1] is None else (f[j - 1] > s[j - 1]) - (f[j - 1] < s[j - 1]))
              for j, k in enumerate(keys)}
    return [before[t // 300] for t in ts]


def body_ok(op, close, ratio):
    b = [abs(c - o) for o, c in zip(op, close)]
    return [i >= 9 and b[i] <= sum(b[i - 9: i + 1]) / 10 * ratio for i in range(len(b))]


def prepare(cs):
    ts, op, cl = [c.ts for c in cs], [c.open for c in cs], [c.close for c in cs]
    return (ts, op, [c.high for c in cs], [c.low for c in cs], cl, m5_trend(ts, cl), rsi_wilder(cl))


def signals(data, **changes):
    """Liste de (indice de la bougie signal, 1 CALL / -1 PUT, score)."""
    p = {**DEFAULT, **changes}
    ts, op, hi, lo, cl, trend, rsi = data
    ok = body_ok(op, cl, p["ratio"])
    k, window, age = p["pivot"], p["window"], p["max_age"]
    last_h = last_l = None
    sweep_up = sweep_dn = -10 ** 9
    bull = bear = None  # (haut, bas, barre)
    out = []
    for i in range(len(cl)):
        o, h, l, c = op[i], hi[i], lo[i], cl[i]
        if last_l is not None and l < last_l < c:
            sweep_up = i
        if last_h is not None and h > last_h > c:
            sweep_dn = i
        up_recent, dn_recent = i - sweep_up <= window, i - sweep_dn <= window
        bos_up = up_recent and last_h is not None and c > last_h and i > sweep_up
        bos_dn = dn_recent and last_l is not None and c < last_l and i > sweep_dn
        j = i - k
        if j >= k:  # sommet / creux confirmé k bougies plus tard, utilisable dès la bougie suivante
            v, left, right = hi[j], max(hi[j - k: j]), max(hi[j + 1: i + 1])
            if v > right and (v > left or (v == left and not p["strict"])):
                last_h = v
            v, left, right = lo[j], min(lo[j - k: j]), min(lo[j + 1: i + 1])
            if v < right and (v < left or (v == left and not p["strict"])):
                last_l = v
        if bos_up:
            for q in range(i - 1, max(-1, i - p["lookback"] - 1), -1):
                if cl[q] < op[q]:
                    bull, bear = (hi[q], lo[q], i), None
                    break
        if bos_dn:
            for q in range(i - 1, max(-1, i - p["lookback"] - 1), -1):
                if cl[q] > op[q]:
                    bear, bull = (hi[q], lo[q], i), None
                    break
        if bull and (c < bull[1] or i - bull[2] > age):
            bull = None
        if bear and (c > bear[0] or i - bear[2] > age):
            bear = None
        if not ok[i] or rsi[i] is None:
            continue
        if (bull and not bos_up and l <= bull[0] and h >= bull[1] and c > o and c > (bull[0] + bull[1]) / 2
                and (trend[i] > 0 or not p["trend"]) and (rsi[i] > 50 or not p["rsi"])):
            score = 60 + 15 * (trend[i] > 0) + 20 * up_recent + 5 * (rsi[i] > 50)
            if score >= p["min_score"]:
                out.append((i, 1, score))
                bull = None
        if (bear and not bos_dn and h >= bear[1] and l <= bear[0] and c < o and c < (bear[0] + bear[1]) / 2
                and (trend[i] < 0 or not p["trend"]) and (rsi[i] < 50 or not p["rsi"])):
            score = 60 + 15 * (trend[i] < 0) + 20 * dn_recent + 5 * (rsi[i] < 50)
            if score >= p["min_score"]:
                out.append((i, -1, score))
                bear = None
    return out


def result(ts, cl, i, d, n, delay=0):
    a, b = i + delay, i + delay + n
    if b >= len(cl) or ts[b] - ts[i] != 60 * (b - i):
        return None
    return d * ((cl[b] > cl[a]) - (cl[b] < cl[a]))


def replay(job):
    asset, paths, robot_paths, start = job
    book, robot = {}, set()
    for path in paths:
        book.update((c.ts, c) for c in load_csv(path))
    diff = 0
    for path in robot_paths:
        for c in load_csv(path):
            diff += c.ts in book and book[c.ts] != c
            robot.add(c.ts)
            book.setdefault(c.ts, c)
    cs = [book[t] for t in sorted(book)]
    data = prepare(cs)
    ts, cl = data[0], data[4]
    gaps = sum(b - a != 60 for a, b in zip(ts, ts[1:]))
    out = {name: [(ts[i], d, score, ts[i] in robot, [result(ts, cl, i, d, n) for n in EXPIRIES],
                   result(ts, cl, i, d, 3, 1))
                  for i, d, score in signals(data, **ch) if i >= WARMUP and ts[i] >= start] for name, ch in VARIANTS.items()}
    return asset, len(cs), gaps, ts[0], ts[-1], len(robot), min(robot, default=0), max(robot, default=0), diff, out


def line(s: Stats) -> str:
    if not s.n:
        return "0"
    p, z = s.winrate(), 1.96
    c, m, k = p + z * z / (2 * s.n), z * sqrt(p * (1 - p) / s.n + z * z / (4 * s.n * s.n)), 1 + z * z / s.n
    pv = erfc((p - .5) * 2 * sqrt(s.n) / sqrt(2)) / 2
    return (f"{p:.2%} [{(c - m) / k:.1%} ; {(c + m) / k:.1%}] n {s.n} G {s.wins} P {s.losses} E {s.ties} "
            f"p>50% {pv:.3f} gain/mise à 92% {s.ev(.92):+.3f}")


def main(argv) -> None:
    robot, start = [], 0
    if argv[0] == "--debut":
        start, argv = datetime.fromisoformat(argv[1]).replace(tzinfo=TZ).timestamp(), argv[2:]
    if argv[0] == "--robot":
        robot, argv = [argv[1]], argv[2:]
    files, rfiles = defaultdict(list), defaultdict(list)
    for f in argv:
        for p in sorted(glob.glob(os.path.join(f, "**", "*_60s.csv"), recursive=True)):
            files[asset_name(p)].append(p)
    for f in robot:
        for p in glob.glob(os.path.join(f, "**", "*_60s.csv"), recursive=True):
            rfiles[asset_name(p)].append(p)
    loc = lambda t: datetime.fromtimestamp(t, TZ)
    short = lambda t: loc(t).strftime("%d/%m/%Y %H:%M")
    rows = defaultdict(list)
    n_c = 0
    print("Bougies du robot sans historique (non testées) :", sorted(set(rfiles) - set(files)))
    with ProcessPoolExecutor() as ex:
        jobs = [(a, files[a], rfiles.get(a, []), start) for a in sorted(files)]
        for a, n, gaps, t0, t1, nr, r0, r1, diff, out in ex.map(replay, jobs):
            n_c += n
            print(f"PAIRE {a} {n} bougies {short(t0)} -> {short(t1)}, {gaps} trous ; robot {nr} bougies "
                  f"{short(r0) if nr else '-'} -> {short(r1) if nr else '-'}, {diff} différentes ; {len(out[MAIN])} signaux")
            for name, sig in out.items():
                rows[name] += [(a, *s) for s in sig]
    print(f"TOTAL {n_c} bougies, {len(files)} paires")
    stamps = [r[1] for r in rows[MAIN]]
    middle = (min(stamps) + max(stamps)) / 2
    print(f"signaux du {short(min(stamps))} au {short(max(stamps))}, milieu {short(middle)}")
    x3 = EXPIRIES.index(3)
    for name, rs in rows.items():
        st = defaultdict(Stats)
        for a, ts, d, score, rec, res, late in rs:
            half = "1" if ts < middle else "2"
            for n, r in zip(EXPIRIES, res):
                if r is not None:
                    st["expiration", f"{n:02d} min"].add(r)
                    if rec:
                        st["ROBOT expiration", f"{n:02d} min"].add(r)
            if late is not None:
                st["entrée 1 min plus tard, 3 min", ""].add(late)
            r = res[x3]
            if r is None:
                continue
            for key in (("moitié", half), ("sens", "CALL" if d > 0 else "PUT"), ("score", score)):
                st[key].add(r)
            if name == MAIN:
                hour = loc(ts + 60).strftime("%Hh")
                for key in (("mois", loc(ts).strftime("%Y-%m")), ("paire", a), ("heure", hour), ("paire/m" + half, a),
                            ("heure/m" + half, hour)):
                    st[key].add(r)
                if rec:
                    st["ROBOT jour", loc(ts).strftime("%Y-%m-%d")].add(r)
                    st["ROBOT paire", a].add(r)
        print(f"\n## {name} : {len(rs)} signaux")
        for key in sorted(st, key=str):
            if "/m" not in key[0]:
                print(f"{key[0]};{key[1]};{line(st[key])}")
        if name == MAIN:
            for fam in ("paire", "heure"):
                ch = sorted(k[1] for k in list(st) if k[0] == fam + "/m1" and st[k].winrate() > BE)
                tot = Stats()
                for k in ch:
                    s = st[fam + "/m2", k]
                    tot.wins, tot.losses, tot.ties = tot.wins + s.wins, tot.losses + s.losses, tot.ties + s.ties
                print(f"CHOIX {fam} sur moitié 1 {ch} -> moitié 2 : {line(tot)}")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
