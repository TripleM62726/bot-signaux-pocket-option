"""Backtest de la stratégie ICT-SMC sur l'historique OTC (demande de Mike, 28/12/2026).

Usage : python -m pobot.analyse_ict CHOIX[,CHOIX2...] CONTROLE[,CONTROLE2...]   (dossiers de ACTIF_60s.csv)
1. Les réglages par défaut (ict.DEFAULT), fixés avant tout test, sont jugés sur toutes les bougies.
2. Une grille de réglages est notée sur CHOIX ; seuls les meilleurs sont jugés sur CONTROLE, plus récente.
Entrée à la clôture de la bougie signal, égalités remboursées. N'affiche que des statistiques.
"""
from __future__ import annotations

import glob
import os
import random
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from itertools import product
from math import comb, erfc
from zoneinfo import ZoneInfo

from . import ict
from .backtest import Stats, asset_name, outcome
from .candles import load_csv

TZ = ZoneInfo("America/Port-au-Prince")
BE92, BE85 = 1 / 1.92, 1 / 1.85  # seuils d'équilibre pour un payout de 92 % et de 85 %
MIN_TRADES = 200
SHUFFLES = 20
GRID = [ict.Rules(s, lo, hi, w, z) for s, (lo, hi), w, z in product(
    (1.0, 1.5, 2.0, 2.5), ((0.0, 1.0), (0.5, 1.0), (0.62, 0.79)), (1, 2, 3), (("FVG", "OB"), ("FVG",), ("OB",)))]


def label(r: ict.Rules) -> str:
    return (f"impulsion >= {r.strength:g}x, profondeur {r.depth:g}-{r.max_depth:g}, "
            f"faiblesse >= {r.weakness}, zone {'+'.join(r.zones)}")


def p_value(wins: int, n: int) -> float:
    """Probabilité d'obtenir au moins `wins` gains sur `n` à pile ou face."""
    if not n:
        return 1.0
    if n > 1000:
        return 0.5 * erfc((wins - 0.5 - n / 2) / (n / 2) ** 0.5)
    return sum(comb(n, k) for k in range(wins, n + 1)) / 2 ** n


def replay(path: str):
    """[(actif, horodatage, configurations trouvées, clôtures 0 à 5 min après)]"""
    cs, asset, rows = load_csv(path), asset_name(path), []
    for i in range(ict.WINDOW - 1, len(cs) - 5):
        if cs[i + 5].ts - cs[i].ts != 300:
            continue
        found = ict.find(cs[i - ict.WINDOW + 1: i + 1])
        if found:
            rows.append((asset, cs[i].ts, found, [c.close for c in cs[i:i + 6]]))
    return asset, len(cs), rows


def load(folders: str):
    paths = [p for f in folders.split(",") for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    if not paths:
        raise SystemExit(f"Aucune bougie dans {folders}")
    with ProcessPoolExecutor() as ex:
        res = list(ex.map(replay, paths, chunksize=1))
    rows = {(a, ts): (a, ts, f, px) for _, _, rs in res for a, ts, f, px in rs}  # recouvrement éventuel entre dossiers
    return sum(n for _, n, _ in res), sorted(rows.values(), key=lambda r: (r[1], r[0]))


def trades(rows, rules, minutes: int = 1):
    """[(actif, horodatage, sens, résultat)]"""
    out = []
    for a, ts, found, px in rows:
        f = ict.pick(found, rules)
        if f:
            out.append((a, ts, f, outcome(f.direction, px[0], px[minutes])))
    return out


def stats(ts) -> Stats:
    s = Stats()
    for t in ts:
        s.add(t[3])
    return s


def show(name: str, s: Stats) -> None:
    print(f"{name};{s.n};{s.ties};{s.winrate():.1%};{p_value(s.wins, s.n):.3f}")


def group(title: str, ts, key) -> None:
    g = defaultdict(list)
    for t in ts:
        g[key(t)].append(t)
    print(f"\n## {title}\ncle;trades;egalites;reussite;p_hasard")
    for k in sorted(g):
        show(str(k), stats(g[k]))


def search(a, b, name: str) -> None:
    print(f"\n# {name} : {len(GRID)} réglages, {MIN_TRADES} trades au moins au choix")
    rng = random.Random(1)
    noted, fake = [], [0.0] * SHUFFLES
    luck = [{(r[0], r[1]): rng.random() < 0.5 for r in a} for _ in range(SHUFFLES)]
    for rules in GRID:
        t = [x for x in trades(a, rules) if x[3]]
        if len(t) < MIN_TRADES:
            continue
        noted.append((stats(t).winrate(), rules, stats(t)))
        for k in range(SHUFFLES):  # mêmes trades, résultats tirés à pile ou face
            fake[k] = max(fake[k], sum(luck[k][x[0], x[1]] for x in t) / len(t))
    noted.sort(key=lambda x: -x[0])
    if not noted:
        print("aucun réglage avec assez de trades")
        return
    print(f"réglages notés : {len(noted)} ; au-dessus de {BE92:.1%} : {sum(x[0] > BE92 for x in noted)} ; meilleur taux "
          f"{noted[0][0]:.1%} ; meilleur taux au hasard : {min(fake):.1%} à {max(fake):.1%}")
    print("reglage;choix;trades;controle;trades;p_hasard")
    for w, rules, s in noted[:8]:
        c = stats(trades(b, rules))
        print(f"{label(rules)};{w:.1%};{s.n};{c.winrate():.1%};{c.n};{p_value(c.wins, c.n):.3f}")


def main(choice: str, control: str) -> None:
    (na, a), (nb, b) = load(choice), load(control)
    fmt = lambda t: datetime.fromtimestamp(t, TZ).strftime("%d/%m/%Y %H:%M")
    for name, n, rows in (("choix", na, a), ("contrôle", nb, b)):
        print(f"{name} : {n} bougies, {fmt(rows[0][1])} -> {fmt(rows[-1][1])}, {len(rows)} bougies avec configuration large")
    print(f"seuils : {BE92:.1%} (payout 92 %), {BE85:.1%} (payout 85 %)")

    print(f"\n# Réglages par défaut, fixés avant le test : {label(ict.DEFAULT)}")
    print("duree;trades;egalites;reussite;p_hasard")
    for m in range(1, 6):
        show(f"{m} min, tout", stats(trades(a + b, ict.DEFAULT, m)))
    show("1 min, choix", stats(trades(a, ict.DEFAULT)))
    show("1 min, contrôle", stats(trades(b, ict.DEFAULT)))
    t = trades(a + b, ict.DEFAULT)
    group("Par paire", t, lambda x: x[0])
    group("Par sens", t, lambda x: x[2].direction)
    group("Par zone", t, lambda x: x[2].zone)
    group("Par nombre de signes de faiblesse", t, lambda x: x[2].weakness)
    group("Par mois", t, lambda x: datetime.fromtimestamp(x[1], TZ).strftime("%Y-%m"))
    group("Par heure (Haïti)", t, lambda x: datetime.fromtimestamp(x[1] + 60, TZ).strftime("%H h"))

    print("\n# Effet de chaque filtre, toutes les bougies, 1 min\nfiltres;trades;egalites;reussite;p_hasard")
    for name, r in (("zone + balayage + cassure", ict.Rules(1.0, 0, 9, 0)), ("+ impulsion 1,5x", ict.Rules(1.5, 0, 9, 0)),
                    ("+ moitié basse/haute", ict.Rules(1.5, 0.5, 1.0, 0)), ("+ 1 signe de faiblesse", ict.Rules(1.5, 0.5, 1.0, 1)),
                    ("+ 2 signes (défaut)", ict.DEFAULT), ("+ 3 signes", ict.Rules(1.5, 0.5, 1.0, 3))):
        show(name, stats(trades(a + b, r)))
    search(a, b, "Choix sur l'été, contrôle sur l'automne")
    search(b, a, "Sens inverse (information)")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
