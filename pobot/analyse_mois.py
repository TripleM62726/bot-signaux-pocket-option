"""Backtest sur un long historique OTC : pistes déjà repérées, puis choix sur la 1re moitié et contrôle sur la 2e.

Usage : python -m pobot.analyse_mois HISTORIQUE [ENREGISTREMENTS]
HISTORIQUE : dossier de pobot.historique. ENREGISTREMENTS : bougies du robot, pour vérifier la concordance.
N'affiche que des statistiques. Heures d'Haïti.
"""
from __future__ import annotations

import glob
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

from . import __version__
from .analyse import BE, CONTIGUOUS, SLOTS, TZ, p_value, table
from .backtest import Stats, asset_name, outcome
from .candles import load_csv
from .context import Settings, build_context
from .engine import blocked_reason, pattern_ok
from .patterns import SETUPS

WINDOW = 300  # comme le robot en ligne
# Les pistes ont été repérées sur les bougies à partir du 25/12 8 h 26 : tout ce qui précède est « jamais vu ».
SEEN_FROM = datetime(2026, 12, 25, 8, 26, tzinfo=TZ).timestamp()
LIVE_SETUPS = ["R6", "R25", "R10"]  # ordre de classement des signaux de test
LIVE_ASSETS = {"GBPUSD_otc", "AUDCAD_otc", "AUDCHF_otc", "EURJPY_otc", "GBPJPY_otc"}


def replay(path: str):
    cs = load_csv(path)
    settings = Settings.profile("rapide")
    rows = []
    for i in range(settings.min_history - 1, len(cs) - 1):
        if cs[i + 1].ts - cs[i].ts != 60 or cs[i].ts - cs[i - CONTIGUOUS + 1].ts != 60 * (CONTIGUOUS - 1):
            continue
        win = cs[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(win, settings)
        if blocked_reason(win, ctx):
            continue
        hits = [(s.id, d) for s in SETUPS if pattern_ok(win, s) for d in [s.detect(win, ctx)] if d]
        if hits:
            up, down = (outcome(d, cs[i].close, cs[i + 1].close) for d in ("CALL", "PUT"))
            rows.append((cs[i].ts, [(sid, up if d == "CALL" else down, d) for sid, d in hits]))
    return asset_name(path), rows


def compare(folder: str, ref: str) -> None:
    print("\n## Concordance avec les bougies enregistrées par le robot\npaire;communes;identiques;meme_couleur;ecart_cloture_max")
    for path in sorted(glob.glob(os.path.join(folder, "*_60s.csv"))):
        other = os.path.join(ref, os.path.basename(path))
        if not os.path.exists(other):
            continue
        a, b = ({c.ts: c for c in load_csv(p)} for p in (path, other))
        common = sorted(set(a) & set(b))
        if common:
            same = sum((a[t].open, a[t].high, a[t].low, a[t].close) == (b[t].open, b[t].high, b[t].low, b[t].close) for t in common)
            color = sum(a[t].color == b[t].color for t in common)
            gap = max(abs(a[t].close - b[t].close) / b[t].close for t in common)
            print(f"{asset_name(path)};{len(common)};{same / len(common):.1%};{color / len(common):.1%};{gap:.4%}")


def line(name: str, s: Stats) -> None:
    if s.n:
        print(f"{name};{s.n};{s.wins};{s.losses};{s.ties};{s.winrate():.1%};{p_value(s.wins, s.n):.4f}")


def main(folder: str, ref: str | None = None) -> None:
    paths = sorted(glob.glob(os.path.join(folder, "*_60s.csv")))
    fmt = lambda t: datetime.fromtimestamp(t, TZ).strftime("%d/%m/%Y %H:%M")
    print(f"Version {__version__} | heures d'Haïti")
    print("\n## Bougies\npaire;bougies;debut;fin;trous;minutes_manquantes;bougies_plates")
    for p in paths:
        cs = load_csv(p)
        if cs:
            gaps = [(y.ts - x.ts) // 60 - 1 for x, y in zip(cs, cs[1:]) if y.ts - x.ts != 60]
            print(f"{asset_name(p)};{len(cs)};{fmt(cs[0].ts)};{fmt(cs[-1].ts)};{len(gaps)};{sum(gaps)};{sum(c.range == 0 for c in cs)}")
    if ref:
        compare(folder, ref)
    with ProcessPoolExecutor() as ex:
        data = dict(ex.map(replay, paths))

    stamps = [t for rows in data.values() for t, _ in rows]
    first, last = min(stamps), min(max(stamps), int(SEEN_FROM))
    middle = (first + last) / 2  # moitiés de la période jamais vue
    print(f"\nJamais vu : {fmt(first)} -> {fmt(last)} | moitiés coupées au {fmt(middle)}")
    names = ("H1", "H2", "vu")
    # Toutes les clés sont comptées par période : st[famille][clé][période]
    st = defaultdict(lambda: defaultdict(lambda: defaultdict(Stats)))
    live = defaultdict(dict)
    for a, rows in data.items():
        for ts, hits in rows:
            per = names[2] if ts >= SEEN_FROM else names[0] if ts < middle else names[1]
            t = datetime.fromtimestamp(ts + 60, TZ)
            hh = f"{t.hour:02d}h"
            slot = [n for h, n in SLOTS if t.hour >= h][-1]
            wd = ("1-lun", "2-mar", "3-mer", "4-jeu", "5-ven", "6-sam", "7-dim")[t.weekday()]
            week = f"sem {t.isocalendar()[1]}"
            for sid, r, _ in hits:
                for fam, key in (("setup", sid), ("setup_paire", f"{sid}|{a}"), ("setup_heure", f"{sid}|{hh}"),
                                 ("setup_tranche", f"{sid}|{slot}"), ("setup_semaine", f"{sid}|{week}")):
                    st[fam][key][per].add(r)
            if len({d for _, _, d in hits}) == 1:
                r = hits[0][1]
                for fam, key in (("total", "tous les signaux"), ("paire", a), ("heure", hh), ("tranche", slot),
                                 ("jour", wd), ("semaine", week), ("paire_heure", f"{a}|{hh}"),
                                 ("jour_heure", f"{wd}|{hh}"), ("accord", f"{min(len(hits), 4)} setups")):
                    st[fam][key][per].add(r)
            # Signaux de test envoyés à Mike : le mieux classé de chaque minute
            if a in LIVE_ASSETS:
                for sid, r, _ in hits:
                    if sid in LIVE_SETUPS:
                        rank = (LIVE_SETUPS.index(sid), a)
                        if ts not in live or rank < live[ts]["rank"]:
                            live[ts] = {"rank": rank, "r": r, "per": per}
    for x in live.values():
        st["test"]["signaux de test Telegram"][x["per"]].add(x["r"])

    def merged(fam: str, key: str, periods=("H1", "H2")) -> Stats:
        out = Stats()
        for p in periods:
            s = st[fam][key][p]
            out.wins, out.losses, out.ties = out.wins + s.wins, out.losses + s.losses, out.ties + s.ties
        return out

    unseen = lambda fam: {k: merged(fam, k) for k in list(st[fam])}
    table("Total jamais vu", unseen("total"))
    for k, t in (("paire", "Par paire"), ("heure", "Par heure"), ("tranche", "Par tranche"), ("jour", "Par jour de la semaine"),
                 ("semaine", "Par semaine"), ("accord", "Par nombre de setups d'accord")):
        table(f"{t} (jamais vu)", unseen(k))
    table("Par setup (jamais vu)", unseen("setup"), [s.id for s in SETUPS])

    print("\n## Pistes repérées le 27/12, contrôle sur les bougies jamais vues\ncle;trades;gagnes;perdus;egalites;reussite;p_hasard")
    for sid in LIVE_SETUPS + ["R5"]:
        line(sid, merged("setup", sid))
    line("12h", merged("heure", "12h"))
    line("signaux de test Telegram", merged("test", "signaux de test Telegram"))
    for a in sorted(LIVE_ASSETS):
        line(a, merged("paire", a))
    table("Pistes par semaine", {k: v for k, v in unseen("setup_semaine").items() if k.split("|")[0] in LIVE_SETUPS})
    table("Pistes par paire (100 trades et plus)", {k: v for k, v in unseen("setup_paire").items()
                                                   if k.split("|")[0] in LIVE_SETUPS and v.n >= 100})

    print("\n## Choix sur la 1re moitié (plus de 54,1 %), contrôle sur la 2e")
    for fam, need in (("setup", 200), ("setup_paire", 100), ("setup_heure", 100), ("setup_tranche", 200),
                      ("heure", 200), ("paire_heure", 200), ("jour_heure", 200)):
        keys = [k for k in st[fam] if st[fam][k]["H1"].n >= need]
        chosen = sorted((k for k in keys if st[fam][k]["H1"].winrate() > BE), key=lambda k: -st[fam][k]["H1"].winrate())
        pool1, pool2 = Stats(), Stats()
        for k in chosen:
            for pool, per in ((pool1, "H1"), (pool2, "H2")):
                s = st[fam][k][per]
                pool.wins, pool.losses = pool.wins + s.wins, pool.losses + s.losses
        good = [k for k in chosen if st[fam][k]["H2"].n and st[fam][k]["H2"].winrate() > BE]
        print(f"\n[{fam}] testés {len(keys)} ({need} trades et plus), choisis {len(chosen)}, confirmés {len(good)} ; "
              f"ensemble : 1re moitié {pool1.winrate():.1%} ({pool1.n}), 2e moitié {pool2.winrate():.1%} ({pool2.n})")
        for k in sorted(good, key=lambda k: -merged(fam, k).winrate())[:15]:
            s1, s2, m = st[fam][k]["H1"], st[fam][k]["H2"], merged(fam, k)
            v = st[fam][k]["vu"]
            print(f"  {k} : {s1.winrate():.1%} ({s1.n}) puis {s2.winrate():.1%} ({s2.n}) ; total {m.winrate():.1%} ({m.n}), "
                  f"p {p_value(m.wins, m.n):.5f} ; du 25 au 27/12 : {v.winrate():.1%} ({v.n})")
    mt = unseen("setup")
    big = [s for s in mt.values() if s.n >= 200]
    print(f"\nSetups avec 200 trades et plus : {len(big)} ; au-dessus de {BE:.1%} : {sum(s.winrate() > BE for s in big)} ; "
          f"attendus par hasard : {sum(p_value(int(s.n * BE) + 1, s.n) for s in big):.1f}")
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
