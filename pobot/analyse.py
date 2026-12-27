"""Analyse descriptive des enregistrements OTC : réussite par setup, par paire et par heure (Haïti).

Usage : python -m pobot.analyse DOSSIER   (dossier contenant ACTIF_60s.csv, voir merge_records)
Rejoue les setups de la version actuelle sur les bougies : entrée à la clôture de la bougie signal,
sortie une minute plus tard. N'affiche que des statistiques.
« Signal » = ce que le robot envoie (setups groupés, contradictions écartées) ; « setup » = chaque
déclenchement pris seul.
"""
from __future__ import annotations

import csv
import glob
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime
from math import comb, erfc
from zoneinfo import ZoneInfo

from . import __version__
from .backtest import WINDOW, Stats, asset_name, outcome
from .candles import load_csv
from .context import Settings, build_context
from .engine import blocked_reason, pattern_ok
from .patterns import SETUPS

TZ = ZoneInfo("America/Port-au-Prince")
BE = 1 / 1.85  # seuil d'équilibre avec un payout de 85 %
# Fin de la première analyse : les pistes repérées avant se jugent sur les bougies d'après.
CUTOFF = datetime(2026, 12, 25, 15, 15, tzinfo=TZ).timestamp()
SLOTS = ((0, "00h-05h"), (6, "06h-11h"), (12, "12h-17h"), (18, "18h-23h"))
CONTIGUOUS = 10  # bougies sans trou exigées avant le signal (le plus long pattern en compte 8)


def p_value(wins: int, n: int) -> float:
    """Probabilité d'obtenir au moins `wins` gains sur `n` au hasard (pile ou face)."""
    if not n:
        return 1.0
    if n > 1000:  # loi normale avec correction de continuité : le calcul exact devient très lent
        return 0.5 * erfc((wins - 0.5 - n / 2) / (n / 2) ** 0.5)
    return sum(comb(n, k) for k in range(wins, n + 1)) / 2 ** n


def table(title: str, groups: dict, keys=None) -> None:
    print(f"\n## {title}")
    print("cle;trades;gagnes;perdus;egalites;reussite;p_hasard")
    for k in keys if keys is not None else sorted(groups):
        s = groups.get(k)
        if s and s.n:
            print(f"{k};{s.n};{s.wins};{s.losses};{s.ties};{s.winrate():.1%};{p_value(s.wins, s.n):.3f}")


def main(folder: str) -> None:
    settings = Settings.profile("rapide")
    sig = {k: defaultdict(Stats) for k in ("total", "paire", "heure", "moitie", "sens", "nb_setups",
                                           "heure_jour", "tranche", "tranche_jour", "periode", "paire_periode")}
    st = {k: defaultdict(Stats) for k in ("total", "setup", "setup_paire", "setup_periode",
                                          "setup_tranche")}
    data = {asset_name(p): load_csv(p) for p in sorted(glob.glob(os.path.join(folder, "*_60s.csv")))}
    if not data:
        raise SystemExit("Aucune bougie trouvée")
    fmt = lambda t: datetime.fromtimestamp(t, TZ).strftime("%d/%m %H:%M")
    print(f"Version {__version__} | heures d'Haïti")
    print("\n## Bougies\npaire;bougies;debut;fin;trous;minutes_manquantes;bougies_plates")
    for a, cs in data.items():
        gaps = [(y.ts - x.ts) // 60 - 1 for x, y in zip(cs, cs[1:]) if y.ts - x.ts != 60]
        print(f"{a};{len(cs)};{fmt(cs[0].ts)};{fmt(cs[-1].ts)};{len(gaps)};{sum(gaps)};{sum(c.range == 0 for c in cs)}")
    evaluated = Counter()
    blocked = Counter()
    rows = []
    for a, cs in data.items():
        for i in range(settings.min_history - 1, len(cs) - 1):
            if cs[i + 1].ts - cs[i].ts != 60 or cs[i].ts - cs[i - CONTIGUOUS + 1].ts != 60 * (CONTIGUOUS - 1):
                continue
            win = cs[max(0, i - WINDOW + 1): i + 1]
            hour = datetime.fromtimestamp(cs[i].ts + 60, TZ).strftime("%d/%m %Hh")
            evaluated[hour] += 1
            ctx = build_context(win, settings)
            why = blocked_reason(win, ctx)
            if why:
                blocked[why] += 1
                continue
            hits = [(s.id, d) for s in SETUPS if pattern_ok(win, s) for d in [s.detect(win, ctx)] if d]
            if hits:
                rows.append((cs[i].ts, a, hour, hits, cs[i].close, cs[i + 1].close))
    if not rows:
        raise SystemExit("Aucun trade")
    # Moitiés de la période, coupées au milieu des signaux
    middle = sorted(r[0] for r in rows)[len(rows) // 2]
    conflicts = 0
    for ts, a, hour, hits, entry, exit_ in rows:
        half = "1re moitié" if ts < middle else "2e moitié"
        period = "avant" if ts < CUTOFF else "après"
        day, hh = hour.split()
        slot = [n for h, n in SLOTS if int(hh[:2]) >= h][-1]
        for sid, d in hits:
            r = outcome(d, entry, exit_)
            for k, key in (("total", "tous"), ("setup", sid), ("setup_paire", f"{sid}|{a}"),
                           ("setup_periode", f"{sid}|{period}"), ("setup_tranche", f"{sid}|{slot}")):
                st[k][key].add(r)
        dirs = {d for _, d in hits}
        if len(dirs) > 1:
            conflicts += 1
            continue
        d = dirs.pop()
        r = outcome(d, entry, exit_)
        for k, key in (("total", "tous"), ("paire", a), ("heure", hour),
                       ("moitie", half), ("sens", d), ("nb_setups", min(len(hits), 4)),
                       ("heure_jour", hh), ("tranche", slot), ("tranche_jour", f"{slot}|{day}"),
                       ("periode", period), ("paire_periode", f"{a}|{period}")):
            sig[k][key].add(r)
    print(f"\nBougies évaluées : {sum(evaluated.values())} | bloquées : {dict(blocked)} | contradictions : {conflicts}")
    print("Évaluées par heure :", dict(sorted(evaluated.items())), "| moitié à", fmt(middle))
    for k, t in (("total", "Signaux du robot"), ("periode", "Signaux avant / après la 1re analyse"),
                 ("tranche", "Signaux par tranche horaire"), ("tranche_jour", "Signaux par tranche et jour"),
                 ("heure_jour", "Signaux par heure de la journée"), ("heure", "Signaux par date et heure"), ("paire", "Signaux par paire"),
                 ("moitie", "Signaux par moitié"), ("sens", "Signaux par sens"),
                 ("nb_setups", "Signaux par nombre de setups d'accord"),
                 ("paire_periode", "Signaux par paire, avant / après la 1re analyse")):
        table(t, sig[k])
    table("Déclenchements de setups (tous)", st["total"])
    table("Par setup", st["setup"], [s.id for s in SETUPS])
    table("Par setup, avant / après la 1re analyse", st["setup_periode"])
    big = [k for k in sorted(st["setup_tranche"]) if st["setup_tranche"][k].n >= 100]
    table("Par setup et tranche horaire (100 trades et plus)", st["setup_tranche"], big)
    big = [k for k in sorted(st["setup_paire"]) if st["setup_paire"][k].n >= 100]
    table("Par setup et paire (100 trades et plus)", st["setup_paire"], big)
    pairs = {p for p in data if data[p][0].ts < CUTOFF - 300 * 60}
    print("\nPaires suivies depuis la 1re analyse :", ", ".join(sorted(pairs)))
    never = [s.id for s in SETUPS if s.id not in st["setup"]]
    print("\nJamais déclenchés :", ", ".join(never) or "aucun")
    # Combien de setups dépasseraient le seuil par pur hasard ?
    exp = sum(p_value(int(s.n * BE) + 1, s.n) for s in st["setup"].values() if s.n >= 200)
    seen = sum(s.winrate() > BE for s in st["setup"].values() if s.n >= 200)
    print(f"Setups avec 200 trades et plus : {sum(s.n >= 200 for s in st['setup'].values())} ; "
          f"au-dessus de {BE:.1%} : {seen} ; attendus par hasard : {exp:.1f}")
    path = os.path.join(folder, "journal_signaux.csv")
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            print("Journal du robot (versions mélangées) :", dict(Counter(r["resultat"] for r in csv.DictReader(f))))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
