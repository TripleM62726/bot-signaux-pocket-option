"""Recalcule setup_stats.json (taux affichés dans les signaux) avec les détecteurs et les filtres du robot.

Usage : python -m pobot.stats_documents DOSSIER [DOSSIER...]   (dossiers de ACTIF_60s.csv)
Bougies de 1 min, entrée à la clôture de la bougie signal, sortie 1 bougie après, égalités remboursées.
Écrit setup_stats.json et l'affiche (lignes « STATS »), puis le bilan des signaux réellement émis par le moteur.
kept = au-dessus du seuil sur les deux premiers tiers ET sur le dernier. L'entrée ICT existante est conservée.
"""
from __future__ import annotations

import glob
import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from .backtest import Stats, asset_name, outcome
from .candles import load_csv
from .context import Settings, build_context
from .engine import blocked_reason, combine, detect
from .patterns import SETUPS

WINDOW = 400
MIN_TRADES = 500  # en dessous, le taux par paire est trop incertain : le robot affiche alors le taux global
BREAK_EVEN = 1 / 1.85
SCAN, SCAN_STRICT = "_signaux", "_signaux_sans_SEQ"


def replay(path: str):
    settings, cs, out = Settings.profile("rapide"), load_csv(path), []
    for i in range(WINDOW - 1, len(cs) - 1):
        if cs[i + 1].ts - cs[i].ts != 60 or cs[i].ts - cs[i - 99].ts != 99 * 60:
            continue
        w = cs[i - WINDOW + 1: i + 1]
        ctx = build_context(w, settings)
        if blocked_reason(w, ctx):
            continue
        found = [(s, d) for s, d in ((s, detect(w, ctx, s)) for s in SETUPS) if d]
        rows = [(s.id, d) for s, d in found]
        for name, kept in ((SCAN, found), (SCAN_STRICT, [(s, d) for s, d in found if not s.weak])):
            sig = combine(cs[i].ts, kept)
            if sig:
                rows.append((name, sig.direction))
        out += [(cs[i].ts, name, outcome(d, cs[i].close, cs[i + 1].close)) for name, d in rows]
    return asset_name(path), out


def main(folders, path: str = "setup_stats.json") -> None:
    files = [p for f in folders for p in sorted(glob.glob(os.path.join(f, "*_60s.csv")))]
    with ProcessPoolExecutor() as ex:
        trades = {(a, ts, sid): r for a, rows in ex.map(replay, files, chunksize=1) for ts, sid, r in rows}
    stamps = [ts for _, ts, _ in trades]
    cut = min(stamps) + (max(stamps) - min(stamps)) * 2 / 3
    book = defaultdict(lambda: (Stats(), Stats()))  # (paire, setup) -> (avant, après la coupure)
    for (a, ts, sid), r in trades.items():
        for scope in (a, "all"):
            book[scope, sid][ts >= cut].add(r)

    def entry(scope: str, sid: str) -> dict:
        a, b = book[scope, sid]
        n, wins = a.n + b.n, a.wins + b.wins
        kept = a.n > 0 and b.n > 0 and n >= MIN_TRADES and min(a.winrate(), b.winrate()) > BREAK_EVEN
        return {"winrate_oos": round(wins / n, 4) if n else 0.0, "trades_oos": n, "kept": kept}

    with open(path, encoding="utf-8") as f:
        ict = json.load(f)["all"].get("ICT")
    table = lambda scope: {s.id: entry(scope, s.id) for s in SETUPS}
    result = {"min_trades": MIN_TRADES, "min_oos": MIN_TRADES, "all": {**({"ICT": ict} if ict else {}), **table("all")},
              "assets": {a: table(a) for a in sorted({a for a, _, _ in trades})}}
    text = json.dumps(result, separators=(",", ":")).replace('},"', '},\n"')
    with open(path, "w", encoding="utf-8") as f:
        f.write(text + "\n")
    print("\n".join("STATS " + line for line in text.split("\n")))
    for name in (SCAN, SCAN_STRICT):
        print(name, entry("all", name))
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
