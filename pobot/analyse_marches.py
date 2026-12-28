"""Test des setups sur tous les marchés de Pocket Option (expiration 1 minute).

Usage :
  python -m pobot.analyse_marches decouverte ACTIFS.json PISTES.json DOSSIER [DOSSIER2 ...]
  python -m pobot.analyse_marches actifs PISTES.json [DOSSIER_DEJA ...]   (actifs à télécharger pour le contrôle, un par ligne)
  python -m pobot.analyse_marches controle PISTES.json DOSSIER [DOSSIER2 ...]
« decouverte » cherche des pistes sur un mois ; « controle » les rejoue sur des mois plus anciens, jamais vus.
Les minutes figées (marché fermé, cotation arrêtée) sont écartées avec les seules bougies passées.
N'affiche que des statistiques.
"""
from __future__ import annotations

import glob
import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

from .analyse import BE, CONTIGUOUS, p_value
from .analyse_expirations import add
from .analyse_mois import WINDOW
from .backtest import Stats, asset_name, outcome
from .candles import load_csv
from .context import Settings, build_context
from .engine import blocked_reason, pattern_ok
from .patterns import SETUPS

MAX_FLAT = 3  # bougies plates tolérées parmi les 30 dernières
TYPES = {"currency": "forex", "cryptocurrency": "crypto", "commodity": "matières premières", "stock": "actions", "index": "indices"}


def replay(path: str):
    """(actif, bougies, évaluées, plates, gains contre la dernière bougie, trades) ; un trade = (signal seul ?, setup, résultat, résultat entrée à l'ouverture suivante)."""
    cs = load_csv(path)
    settings = Settings.profile("rapide")
    flat = [c.high == c.low for c in cs]
    against, book, both = Stats(), defaultdict(lambda: (Stats(), Stats())), 0
    evaluated = 0
    for i in range(settings.min_history - 1, len(cs) - 1):
        if cs[i + 1].ts - cs[i].ts != 60 or cs[i].ts - cs[i - CONTIGUOUS + 1].ts != 60 * (CONTIGUOUS - 1):
            continue
        if flat[i] or sum(flat[max(0, i - 29):i + 1]) > MAX_FLAT:
            continue
        evaluated += 1
        up = outcome("CALL", cs[i].close, cs[i + 1].close)
        up2 = outcome("CALL", cs[i + 1].open, cs[i + 1].close)
        if cs[i].green or cs[i].red:
            against.add(-up if cs[i].green else up)
        win = cs[max(0, i - WINDOW + 1): i + 1]
        ctx = build_context(win, settings)
        if blocked_reason(win, ctx):
            continue
        hits = [(s.id, d) for s in SETUPS if pattern_ok(win, s) for d in [s.detect(win, ctx)] if d]
        for sid, d in hits:
            for st, r in zip(book[sid], (up, up2)):
                st.add(r if d == "CALL" else -r)
        if hits and len({d for _, d in hits}) == 1:
            for st, r in zip(book["TOUS"], (up, up2)):
                st.add(r if hits[0][1] == "CALL" else -r)
    dump = lambda s: (s.wins, s.losses, s.ties)
    return asset_name(path), len(cs), evaluated, sum(flat), dump(against), {k: (dump(a), dump(b)) for k, (a, b) in book.items()}


def load(t) -> Stats:
    s = Stats()
    s.wins, s.losses, s.ties = t
    return s


def run(folders):
    paths = {}
    for f in folders:
        for p in sorted(glob.glob(os.path.join(f, "*_60s.csv"))):
            paths.setdefault(os.path.basename(p), p)
    with ProcessPoolExecutor() as ex:
        return list(ex.map(replay, paths.values(), chunksize=1))


def row(name: str, s: Stats, extra: str = "") -> str:
    return f"{name};{s.n};{s.ties};{s.winrate():.1%};{p_value(s.wins, s.n):.5f}{extra}"


def discover(meta_path: str, out: str, folders) -> None:
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    groups = defaultdict(lambda: defaultdict(Stats))
    setups_all, markets, combos = defaultdict(Stats), {}, []
    print("MARCHES\n## Par marché\nactif;categorie;payout;bougies;evaluees;plates;trades;egalites;reussite;p;entree_ouverture;contre_derniere_bougie")
    unused = []
    for a, n, ev, flat, against, book in sorted(run(folders)):
        m = meta.get(a, {})
        cat = TYPES.get(m.get("type"), m.get("type", "?")) + (" OTC" if a.endswith("_otc") else " réel")
        if ev < 2000 or "TOUS" not in book:
            unused.append(f"{a} ({ev})")
            continue
        s, s2 = (load(t) for t in book["TOUS"])
        markets[a] = s
        print(f"{a};{cat};{m.get('payout')};{n};{ev};{flat};" + row("", s, f";{s2.winrate():.1%};{load(against).winrate():.1%}")[1:])
        for sid, (t, t2) in book.items():
            x = load(t)
            add(groups[cat][sid], x)
            add(setups_all[sid], x)
            if sid != "TOUS" and x.n >= 100:
                combos.append((p_value(x.wins, x.n), sid, a, x, load(t2)))
    print("\nÉcartés (moins de 2000 minutes actives) :", ", ".join(unused) or "aucun")
    print("\n## Par catégorie\ncategorie;trades;egalites;reussite;p")
    for c in sorted(groups):
        print(row(c, groups[c]["TOUS"]))
    print("\n## Par setup, tous marchés\nsetup;trades;egalites;reussite;p")
    for sid in ["TOUS"] + [s.id for s in SETUPS]:
        if setups_all[sid].n:
            print(row(sid, setups_all[sid]))
    tracks = [["marche", a, "TOUS"] for a, s in markets.items() if s.n >= 200 and p_value(s.wins, s.n) < 0.01]
    print("\n## Setup par catégorie, 200 trades et plus, au-dessus du seuil\ncle;trades;egalites;reussite;p")
    for c in sorted(groups):
        for sid, s in groups[c].items():
            if s.n >= 200 and s.winrate() > BE:
                print(row(f"{sid}|{c}", s))
                tracks.append(["categorie", c, sid])
    combos.sort(key=lambda x: x[0])
    above = [x for x in combos if x[3].winrate() > BE]
    print(f"\n## Setup par marché : {len(combos)} combinaisons de 100 trades et plus, {len(above)} au-dessus de {BE:.1%}, attendues par hasard : "
          f"{sum(p_value(int(x[3].n * BE) + 1, x[3].n) for x in combos):.0f}")
    print(f"p < 0,001 : {sum(x[0] < 0.001 for x in combos)}, attendues par hasard : {len(combos) * 0.001:.0f}\ncle;trades;egalites;reussite;p;entree_ouverture")
    for p, sid, a, s, s2 in above[:60]:
        print(row(f"{sid}|{a}", s, f";{s2.winrate():.1%}"))
        tracks.append(["marche", a, sid])
    cats = {a: TYPES.get(m.get("type"), "?") + (" OTC" if a.endswith("_otc") else " réel") for a, m in meta.items()}
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"tracks": tracks, "cats": cats}, f, ensure_ascii=False)
    print("Pistes à contrôler :", len(tracks), "sur", len({t[1] for t in tracks if t[0] == "marche"}), "marchés\nFIN")


def needed(tracks_path: str, folders) -> list[str]:
    """Marchés des pistes et marchés des catégories retenues, moins ceux déjà présents ; OTC d'abord (toujours ouverts, ils calent l'horloge)."""
    with open(tracks_path, encoding="utf-8") as f:
        d = json.load(f)
    groups = {k for kind, k, _ in d["tracks"] if kind == "categorie"}
    names = {k for kind, k, _ in d["tracks"] if kind == "marche"} | {a for a, c in d["cats"].items() if c in groups}
    have = {asset_name(p) for f in folders for p in glob.glob(os.path.join(f, "*_60s.csv"))}
    return sorted(names - have, key=lambda a: (not a.endswith("_otc"), a))


def control(tracks_path: str, folders) -> None:
    with open(tracks_path, encoding="utf-8") as f:
        d = json.load(f)
    data = {r[0]: r[5] for r in run(folders) if r[2] >= 2000}
    pool = Stats()
    print("CONTROLE\n## Setup par catégorie\ncle;trades;egalites;reussite;p;marches")
    for kind, k, sid in d["tracks"]:
        if kind != "categorie":
            continue
        members = [a for a in data if d["cats"].get(a) == k and sid in data[a]]
        s = Stats()
        for a in members:
            add(s, load(data[a][sid][0]))
        print(row(f"{sid}|{k}", s, f";{len(members)}") if s.n else f"{sid}|{k};0")
    print("\n## Setup par marché\ncle;trades;egalites;reussite;p;entree_ouverture")
    for kind, k, sid in d["tracks"]:
        if kind != "marche":
            continue
        if k not in data or sid not in data[k]:
            print(f"{sid}|{k};0")
            continue
        s, s2 = (load(t) for t in data[k][sid])
        if sid != "TOUS":
            add(pool, s)
        print(row(f"{sid}|{k}", s, f";{s2.winrate():.1%}"))
    print(row("ENSEMBLE des pistes setup par marché", pool))
    print("FIN")


if __name__ == "__main__":
    if len(sys.argv) >= 5 and sys.argv[1] == "decouverte":
        discover(sys.argv[2], sys.argv[3], sys.argv[4:])
    elif len(sys.argv) >= 3 and sys.argv[1] == "actifs":
        print("\n".join(needed(sys.argv[2], sys.argv[3:])))
    elif len(sys.argv) >= 4 and sys.argv[1] == "controle":
        control(sys.argv[2], sys.argv[3:])
    else:
        raise SystemExit(__doc__)
