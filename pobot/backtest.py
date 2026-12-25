"""Backtest par marché et par setup, avec validation sur des périodes jamais vues.

Principe (walk-forward) : l'historique est coupé en tranches chronologiques. Pour chaque tranche,
les setups sont choisis UNIQUEMENT avec les données d'avant, puis joués sur la tranche, qu'aucune
décision n'a vue. Les taux de réussite affichés dans les signaux sont ceux de ces périodes jamais vues.

Usage :
  python -m pobot.backtest data/*.csv                         # walk-forward en 5 tranches
  python -m pobot.backtest data/*.csv --split-date 2026-01-01 # choix avant la date, test après
"""
from __future__ import annotations

import argparse
import json
import os
import re
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Dict, List, Sequence, Tuple

from . import __version__
from .candles import Candle, load_csv
from .context import Settings, build_context
from .engine import blocked_reason, pattern_ok
from .patterns import SETUPS

WINDOW = 600  # bougies de contexte (largement assez pour l'EMA 200)
Trade = Tuple[int, str, int]  # (horodatage, setup, résultat : 1 gagné, -1 perdu, 0 égalité)


class Stats:
    def __init__(self) -> None:
        self.wins = self.losses = self.ties = 0

    @property
    def n(self) -> int:
        return self.wins + self.losses

    def add(self, r: int) -> None:
        if r > 0:
            self.wins += 1
        elif r < 0:
            self.losses += 1
        else:
            self.ties += 1

    def winrate(self) -> float:
        return self.wins / self.n if self.n else 0.0

    def lower_bound(self, z: float = 1.645) -> float:
        """Borne basse de Wilson (95 % unilatéral) du taux de réussite : protège contre la chance."""
        n = self.n
        if n == 0:
            return 0.0
        p = self.wins / n
        centre = p + z * z / (2 * n)
        marge = z * ((p * (1 - p) + z * z / (4 * n)) / n) ** 0.5
        return (centre - marge) / (1 + z * z / n)

    def ev(self, payout: float) -> float:
        """Gain moyen par unité misée (les égalités sont remboursées)."""
        total = self.n + self.ties
        return (self.wins * payout - self.losses) / total if total else 0.0


def outcome(direction: str, entry: float, exit_: float) -> int:
    if exit_ == entry:
        return 0
    up = exit_ > entry
    return 1 if (up and direction == "CALL") or (not up and direction == "PUT") else -1


def asset_name(path: str) -> str:
    """data/EURUSD_otc_60s.csv -> EURUSD_otc"""
    base = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"_\d+s$", "", base)


def trades_of(candles: Sequence[Candle], settings: Settings) -> List[Trade]:
    """Tous les trades que chaque setup aurait pris : entrée à la clôture, sortie à la bougie suivante."""
    out: List[Trade] = []
    for i in range(settings.min_history, len(candles) - 1):
        cs = candles[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(cs, settings)
        if blocked_reason(cs, ctx):
            continue
        entry, exit_ = candles[i].close, candles[i + 1].close
        for s in SETUPS:
            if pattern_ok(cs, s):
                d = s.detect(cs, ctx)
                if d:
                    out.append((candles[i].ts, s.id, outcome(d, entry, exit_)))
    return out


def _trades_from_file(path: str, cache_dir: str | None = None, profile: str = "rapide") -> Tuple[str, int, List[Trade]]:
    """Calcule (ou relit depuis le cache) les trades d'un fichier. Le cache dépend de la date du CSV et de la version du robot."""
    cache = None
    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        cache = os.path.join(cache_dir, f"{os.path.basename(path)}.{profile}.v{__version__}.{int(os.path.getmtime(path))}.json")
        if os.path.exists(cache):
            with open(cache) as f:
                d = json.load(f)
            return d["asset"], d["n"], [tuple(t) for t in d["trades"]]
    candles = load_csv(path)
    res = (asset_name(path), len(candles), trades_of(candles, Settings.profile(profile)))
    if cache:
        with open(cache, "w") as f:
            json.dump({"asset": res[0], "n": res[1], "trades": res[2]}, f)
    return res


def stats_between(trades: Sequence[Trade], start: float, end: float) -> Dict[str, Stats]:
    out: Dict[str, Stats] = defaultdict(Stats)
    for ts, sid, r in trades:
        if start <= ts < end:
            out[sid].add(r)
    return out


def selected(stats: Dict[str, Stats], be: float, min_trades: int) -> List[str]:
    """Règle de sélection, appliquée uniquement aux données d'apprentissage."""
    return [sid for sid, st in stats.items() if st.n >= min_trades and st.lower_bound() > be]


def windows(t0: int, t1: int, folds: int, split_ts: int | None) -> List[Tuple[int, int, int]]:
    """(fin de l'apprentissage, début du test, fin du test). L'apprentissage commence toujours à t0."""
    if split_ts:
        return [(split_ts, split_ts, t1 + 1)]
    step = (t1 + 1 - t0) / folds
    bounds = [int(t0 + k * step) for k in range(folds)] + [t1 + 1]
    return [(bounds[k], bounds[k], bounds[k + 1]) for k in range(1, folds)]


def evaluate(trades: Sequence[Trade], t0: int, t1: int, wins_: Sequence[Tuple[int, int, int]],
             be: float, payout: float, min_trades: int, min_oos: int) -> Dict[str, dict]:
    full = stats_between(trades, t0, t1 + 1)
    oos: Dict[str, Stats] = defaultdict(Stats)  # trades joués sur périodes jamais vues, quand le setup était choisi
    raw_oos: Dict[str, Stats] = defaultdict(Stats)  # tous les trades des périodes de test (pour info)
    train_span = t1 + 1 - t0
    for train_end, test_start, test_end in wins_:
        # Le minimum de trades est proportionnel à la durée d'apprentissage disponible
        need = max(30, int(min_trades * (train_end - t0) / train_span))
        chosen = set(selected(stats_between(trades, t0, train_end), be, need))
        for ts, sid, r in trades:
            if test_start <= ts < test_end:
                raw_oos[sid].add(r)
                if sid in chosen:
                    oos[sid].add(r)
    res = {}
    for s in SETUPS:
        f = full.get(s.id)
        if not f or f.n == 0:
            continue
        o, ro = oos.get(s.id, Stats()), raw_oos.get(s.id, Stats())
        kept = (s.id in selected(full, be, min_trades)) and o.n >= min_oos and o.winrate() > be
        res[s.id] = {
            "trades": f.n, "winrate": round(f.winrate(), 4), "min95": round(f.lower_bound(), 4),
            "trades_oos": o.n, "winrate_oos": round(o.winrate(), 4) if o.n else None,
            "ev_oos": round(o.ev(payout), 4) if o.n else None,
            "trades_test_all": ro.n, "winrate_test_all": round(ro.winrate(), 4) if ro.n else None,
            "kept": kept,
            "verdict": "GARDÉ" if kept else ("jamais choisi" if o.n == 0 else
                                             "trop peu de trades" if o.n < min_oos else "échoue hors échantillon"),
        }
    return res


def pct(x) -> str:
    return "-" if x is None else f"{x:.1%}"


def print_table(title: str, res: Dict[str, dict]) -> None:
    print(f"\n=== {title} ===")
    print(f"{'Setup':<10}{'Trades':>8}{'Réussite':>10}{'Test brut':>11}{'Jamais vu':>11}{'Trades JV':>11}{'Gain/mise JV':>14}  Verdict")
    for s in SETUPS:
        r = res.get(s.id)
        if not r:
            continue
        ev = "-" if r["ev_oos"] is None else f"{r['ev_oos']:+.3f}"
        print(f"{s.id:<10}{r['trades']:>8}{r['winrate']:>10.1%}{pct(r['winrate_test_all']):>11}"
              f"{pct(r['winrate_oos']):>11}{r['trades_oos']:>11}{ev:>14}  {r['verdict']}")
    kept = [k for k, r in res.items() if r["kept"]]
    print(f"Gardés : {', '.join(kept) or 'aucun'}")


def main(argv: List[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Backtest des setups par marché, validé sur périodes jamais vues")
    ap.add_argument("csv", nargs="+", help="Un CSV par actif, nommé ACTIF_60s.csv (ex. EURUSD_otc_60s.csv)")
    ap.add_argument("--payout", type=float, default=0.85, help="Payout Pocket Option (0.85 = 85 %%)")
    ap.add_argument("--min-trades", type=int, default=200, help="Trades minimum pour choisir un setup")
    ap.add_argument("--min-oos", type=int, default=50, help="Trades minimum sur périodes jamais vues pour le garder")
    ap.add_argument("--folds", type=int, default=5, help="Nombre de tranches du walk-forward")
    ap.add_argument("--split-date", help="Au lieu du walk-forward : choisir avant cette date (AAAA-MM-JJ), tester après")
    ap.add_argument("--out", default="setup_stats.json", help="Statistiques lues par le robot live")
    ap.add_argument("--cache", default=".cache_trades", help="Dossier de cache des trades (vide = pas de cache)")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--profile", choices=["rapide", "complet"], default="rapide",
                    help="Mêmes réglages que le robot live (rapide : EMA 50/80 · complet : EMA 50/200)")
    args = ap.parse_args(argv)

    be = 1 / (1 + args.payout)
    split_ts = None
    if args.split_date:
        split_ts = int(datetime.fromisoformat(args.split_date).replace(tzinfo=timezone.utc).timestamp())

    with ProcessPoolExecutor(max_workers=max(1, min(args.jobs, len(args.csv)))) as ex:
        results = list(ex.map(_trades_from_file, args.csv, [args.cache] * len(args.csv), [args.profile] * len(args.csv)))

    all_trades: List[Trade] = [t for _, _, tr in results for t in tr]
    stamps = [t[0] for t in all_trades] or [0]
    g0, g1 = min(stamps), max(stamps)
    mode = f"choix avant {args.split_date}, test après" if split_ts else f"walk-forward en {args.folds} tranches"
    print(f"Bougies : {sum(n for _, n, _ in results)}  |  payout {args.payout:.0%}  |  équilibre {be:.1%}  |  {mode}")
    book = {"payout": args.payout, "breakeven": round(be, 4), "min_trades": args.min_trades,
            "min_oos": args.min_oos, "mode": mode, "assets": {}}
    for asset, n, trades in results:
        if not trades:
            continue
        a0, a1 = min(t[0] for t in trades), max(t[0] for t in trades)
        res = evaluate(trades, a0, a1, windows(a0, a1, args.folds, split_ts), be, args.payout, args.min_trades, args.min_oos)
        book["assets"][asset] = res
        print_table(asset, res)
    book["all"] = evaluate(all_trades, g0, g1, windows(g0, g1, args.folds, split_ts), be, args.payout,
                           args.min_trades, args.min_oos)
    print_table("TOUS LES MARCHÉS", book["all"])
    print("\nRéussite = toute la période (optimiste).  Test brut = toutes les périodes de test, setup choisi ou non."
          "\nJamais vu = trades pris seulement quand le setup avait été choisi AVANT la période : c'est le chiffre honnête,"
          " affiché dans les signaux.\nGARDÉ = choisi sur tout l'historique ET rentable sur les périodes jamais vues.")
    with open(args.out, "w") as f:
        json.dump(book, f, indent=2, ensure_ascii=False)
    print(f"Écrit : {args.out}")


if __name__ == "__main__":
    main()
