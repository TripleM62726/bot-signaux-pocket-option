"""Backtest de la stratégie support-résistance + RSI + Momentum + 2 moyennes mobiles + Alligator (demande de Mike, 27/12/2026).

Usage : python -m pobot.analyse_confluence DOSSIER [DOSSIER2 ...]   (dossiers de pobot.historique)
Réglages courants : RSI 14, Momentum 10, EMA 9 et 21, Alligator 13/8, 8/5, 5/3 (moyenne lissée du prix médian).
Quatre lectures fixées avant de voir les résultats (exemple pour un achat, la vente est le miroir) :
- REBOND   : rebond sur un support + les 4 indicateurs haussiers ;
- CASSURE  : clôture au-dessus d'une résistance déjà touchée 2 fois + les 4 indicateurs haussiers ;
- RETOURNEMENT : rebond sur un support, RSI passé sous 30 dans les 3 dernières bougies, Momentum qui remonte
  (les moyennes et l'Alligator sont forcément en retard sur un retournement : ils ne filtrent pas) ;
- ALIGNEMENT : première bougie où les 4 indicateurs deviennent haussiers ensemble, sans support-résistance.
Haussier = RSI entre 50 et 70, Momentum positif, EMA rapide au-dessus de la lente, Alligator ouvert vers le haut.
N'affiche que des statistiques. Heures d'Haïti.
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from typing import List, Sequence

from .analyse import BE, TZ, p_value
from .analyse_expirations import EXPIRIES, add
from .analyse_mois import WINDOW
from .backtest import Stats, asset_name, outcome
from .candles import Candle, load_csv
from .context import Settings, build_context, ema
from .engine import blocked_reason
from .patterns import SR_MIN_TOUCHES, _touches_before, sr1, sr2

RSI_N, MOM_N = 14, 10
MA_PAIRS = ((9, 21), (5, 20), (20, 50))  # la première est la stratégie, les autres un contrôle de sensibilité
NAMES = ("REBOND", "CASSURE", "RETOURNEMENT", "ALIGNEMENT")
WARMUP = 200


def smma(values: Sequence[float], n: int) -> List[float]:
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + (v - out[-1]) / n)
    return out


def rsi(closes: Sequence[float], n: int = RSI_N) -> List[float]:
    out, up, down = [50.0], 0.0, 0.0
    for a, b in zip(closes, closes[1:]):
        up += (max(b - a, 0.0) - up) / n
        down += (max(a - b, 0.0) - down) / n
        out.append(50.0 if up + down == 0 else 100 * up / (up + down))
    return out


def indicators(cs: Sequence[Candle]) -> dict:
    """Votes de chaque indicateur (+1 haussier, -1 baissier, 0 neutre) pour chaque bougie, sans regarder le futur."""
    closes = [c.close for c in cs]
    med = [(c.high + c.low) / 2 for c in cs]
    jaw, teeth, lips = smma(med, 13), smma(med, 8), smma(med, 5)
    r = rsi(closes)
    out = {"rsi_val": r, "mom_val": [closes[i] - closes[i - MOM_N] if i >= MOM_N else 0.0 for i in range(len(cs))]}
    out["rsi"] = [1 if 50 < v < 70 else -1 if 30 < v < 50 else 0 for v in r]
    out["mom"] = [(v > 0) - (v < 0) for v in out["mom_val"]]
    out["alli"] = [0] * len(cs)
    for i in range(8, len(cs)):
        j, t, l = jaw[i - 8], teeth[i - 5], lips[i - 3]  # lignes décalées vers l'avant de 8, 5 et 3 bougies
        out["alli"][i] = 1 if l > t > j else -1 if l < t < j else 0
    for f, s in MA_PAIRS:
        a, b = ema(closes, f), ema(closes, s)
        out[f"ma{f}/{s}"] = [(x > y) - (x < y) for x, y in zip(a, b)]
    return out


def breakout(cs, ctx) -> int:
    """+1 si la bougie clôture au-dessus d'une résistance déjà touchée 2 fois, -1 sous un support, 0 sinon."""
    prev, c = cs[-2:]
    for lv in ctx.levels:
        if c.green and prev.close <= lv < c.close and _touches_before(cs, lv, 2 * ctx.touch_tol, False) >= SR_MIN_TOUCHES:
            return 1
        if c.red and prev.close >= lv > c.close and _touches_before(cs, lv, 2 * ctx.touch_tol, True) >= SR_MIN_TOUCHES:
            return -1
    return 0


def replay(path: str):
    cs = load_csv(path)
    settings = Settings.profile("rapide")
    ind = indicators(cs)
    rows = []

    def together(i: int, ma: str) -> int:
        d = ind[ma][i]
        return d if d and d == ind["rsi"][i] == ind["mom"][i] == ind["alli"][i] else 0

    for i in range(WARMUP, len(cs) - 1):
        if cs[i].ts - cs[i - 99].ts != 60 * 99:
            continue
        win = cs[i - WINDOW + 1 if i >= WINDOW else 0: i + 1]
        ctx = build_context(win, settings)
        if blocked_reason(win, ctx):
            continue
        hits = []
        bounce = 1 if sr1(win, ctx) else -1 if sr2(win, ctx) else 0
        brk = breakout(win, ctx)
        for f, s in MA_PAIRS:
            ma = f"ma{f}/{s}"
            d, main = together(i, ma), (f, s) == MA_PAIRS[0]
            tag = "" if main else f" (EMA {f}/{s})"
            if d and bounce == d:
                hits.append(("REBOND" + tag, d))
            if d and brk == d:
                hits.append(("CASSURE" + tag, d))
            if d and together(i - 1, ma) != d:
                hits.append(("ALIGNEMENT" + tag, d))
        if bounce:
            r, m = ind["rsi_val"], ind["mom_val"]
            extreme = min(r[i - 2:i + 1]) < 30 if bounce > 0 else max(r[i - 2:i + 1]) > 70
            if extreme and (m[i] - m[i - 1]) * bounce > 0:
                hits.append(("RETOURNEMENT", bounce))
            # Apport de chaque indicateur ajouté au rebond
            hits.append(("etape 1 : support-résistance seul", bounce))
            for k, names in enumerate((("ma9/21",), ("ma9/21", "alli"), ("ma9/21", "alli", "mom")), start=2):
                if all(ind[n][i] == bounce for n in names):
                    hits.append((f"etape {k} : + " + " + ".join({"ma9/21": "2 moyennes", "alli": "Alligator", "mom": "Momentum"}[n] for n in names), bounce))
        if hits:
            call = [outcome("CALL", cs[i].close, cs[i + n].close)
                    if i + n < len(cs) and cs[i + n].ts - cs[i].ts == 60 * n else None for n in EXPIRIES]
            rows.append((cs[i].ts, call, hits))
    return asset_name(path), rows


def main(folders: List[str]) -> None:
    paths = [p for f in folders for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    with ProcessPoolExecutor() as ex:
        results = list(ex.map(replay, paths))
    stamps = [r[0] for _, rows in results for r in rows]
    t0, t1 = min(stamps), max(stamps) + 1
    fmt = lambda t: datetime.fromtimestamp(t, TZ).strftime("%d/%m/%Y %H:%M")
    print(f"CONFLUENCE | {len({a for a, _ in results})} paires | {fmt(t0)} -> {fmt(t1)} | mois coupés au "
          + ", ".join(fmt(t0 + (t1 - t0) * k / 3) for k in (1, 2)))
    st = defaultdict(lambda: (Stats(), Stats(), Stats()))  # (famille, clé, expiration) -> 3 mois
    seen = set()
    for a, rows in results:
        for ts, call, hits in rows:
            if (a, ts) in seen:  # recouvrement éventuel entre deux dossiers
                continue
            seen.add((a, ts))
            m = min(2, int((ts - t0) * 3 / (t1 - t0)))
            hh = f"{datetime.fromtimestamp(ts + 60, TZ).hour:02d}h"
            for n, r in zip(EXPIRIES, call):
                if r is None:
                    continue
                for name, d in hits:
                    x = r * d
                    st["tout", name, n][m].add(x)
                    if name in NAMES:
                        st["paire", f"{name}|{a}", n][m].add(x)
                        st["heure", f"{name}|{hh}", n][m].add(x)
    keys = sorted({k for f, k, _ in st if f == "tout"}, key=lambda k: (k.startswith("etape"), "(" in k, k))
    print("\n## Résultats\nlecture;expiration;trades;gagnes;perdus;egalites;reussite;mois1;mois2;mois3;p_hasard")
    for k in keys:
        for n in EXPIRIES:
            ms = st["tout", k, n]
            s = add(Stats(), *ms)
            if s.n:
                print(f"{k};{n} min;{s.n};{s.wins};{s.losses};{s.ties};{s.winrate():.1%};"
                      + ";".join(f"{x.winrate():.1%}" for x in ms) + f";{p_value(s.wins, s.n):.4f}")
    print(f"\n## Par paire et par heure : choix sur les 2 premiers mois (plus de {BE:.1%}, 100 trades et plus), contrôle sur le 3e")
    for fam in ("paire", "heure"):
        for name in NAMES:
            for n in EXPIRIES:
                ks = [k for f, k, e in list(st) if f == fam and e == n and k.startswith(name + "|")]
                a = {k: add(Stats(), *st[fam, k, n][:2]) for k in ks}
                tested = [k for k in ks if a[k].n >= 100]
                chosen = [k for k in tested if a[k].winrate() > BE]
                p1, p2 = add(Stats(), *(a[k] for k in chosen)), add(Stats(), *(st[fam, k, n][2] for k in chosen))
                good = [k for k in chosen if st[fam, k, n][2].winrate() > BE]
                print(f"[{fam}] {name} {n} min : testés {len(tested)}, choisis {len(chosen)}, confirmés {len(good)} ; "
                      f"{p1.winrate():.1%} ({p1.n}) puis {p2.winrate():.1%} ({p2.n})"
                      + "".join(f" | {k.split('|')[1]} {a[k].winrate():.1%} ({a[k].n}) puis {st[fam, k, n][2].winrate():.1%} ({st[fam, k, n][2].n})" for k in good))
    for name in NAMES:
        print(f"\n## {name}, 1 et 5 min, par paire puis par heure (3 mois)")
        for fam in ("paire", "heure"):
            for k in sorted({k for f, k, _ in st if f == fam and k.startswith(name + "|")}):
                s1, s5 = (add(Stats(), *st[fam, k, n]) for n in (1, 5))
                print(f"{k.split('|')[1]};{s1.n};{s1.winrate():.1%};{s5.winrate():.1%}")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
