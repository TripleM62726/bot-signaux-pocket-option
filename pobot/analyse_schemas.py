"""Idée de Mike (31/12/2026) : retenir les schémas de bougies des trades gagnants des 3 meilleurs setups du mois,
puis les tester sur la dernière semaine, qui ne sert pas à apprendre.

Usage : python -m pobot.analyse_schemas DOSSIER_NPZ FIN_SEMAINE_UTC   (npz de pobot.schemas_lignes)
RÈGLES FIXÉES AVANT DE VOIR LES RÉSULTATS
  Semaine (test) : les 7 jours avant FIN. Mois (apprentissage) : les 30 jours d'avant la semaine.
  3 meilleurs setups : plus haut taux du mois à l'expiration jugée, au moins 300 trades.
  Schéma « couleurs » : couleurs des 5 dernières bougies (la dernière = signal). Gagnant si vu >= 30 fois et >= 55 %.
  Schéma « exact » : couleurs + taille du corps (p/m/g). Gagnant si vu >= 10 fois et >= 60 %.
  « voisin » : le trade du mois dont les 5 bougies ressemblent le plus (OHLC) était gagnant.
  « 5 voisins » : au moins 4 des 5 trades les plus ressemblants étaient gagnants.
  Contrôles : mois plus anciens ; hasard (résultats du mois mélangés) ; même recette refaite pour chaque semaine passée
  (30 jours pour apprendre, la semaine suivante pour juger).
Taille du corps : p < 0,3 ; m < 0,8 ; g au-delà, en amplitude moyenne des 20 bougies d'avant. D = doji (corps <= 10 %).
"""
from __future__ import annotations

import glob
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from math import sqrt
from zoneinfo import ZoneInfo

import numpy as np

from .patterns import SETUPS

TZ, WEEK, MONTH = ZoneInfo("America/Port-au-Prince"), 7 * 86400, 30 * 86400
IDS = [s.id for s in SETUPS]
TOK = ["D", "Vp", "Vm", "Vg", "Rp", "Rm", "Rg"]
loc = lambda t: datetime.fromtimestamp(int(t), TZ)


def wl(r):
    return int((r == 1).sum()), int((r == -1).sum())


def show(r) -> str:
    w, l = wl(r)
    n = w + l
    if not n:
        return "0 trade"
    p, z = w / n, 1.96
    c, m, k = p + z * z / (2 * n), z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)), 1 + z * z / n
    return f"{p:.1%} [{(c - m) / k:.1%} ; {(c + m) / k:.1%}] sur {n} ({w} G, {l} P)"


def load(folder: str):
    parts, assets, files = [], [], sorted(glob.glob(os.path.join(folder, "**", "*.npz"), recursive=True))
    for f in files:
        a = os.path.basename(f).split("__")[0]
        if a not in assets:
            assets.append(a)
        z = np.load(f)
        parts.append((np.full(len(z["ts"]), assets.index(a), np.uint8), z["ts"], z["sid"], z["dir"], z["res"], z["vec"]))
    A, ts, sid, dr, res, vec = (np.concatenate(x) for x in zip(*parts))
    key = ts * 100000 + A.astype(np.int64) * 1000 + sid.astype(np.int64) * 2 + (dr > 0)
    _, i = np.unique(key, return_index=True)  # dédoublonne les périodes qui se recouvrent, trie par date
    return assets, A[i], ts[i], sid[i], dr[i], res[i], vec[i]


def encode(vec, dr):
    c = vec.reshape(-1, 5, 4)
    body, rng = c[:, :, 3] - c[:, :, 0], c[:, :, 1] - c[:, :, 2]
    size = np.digitize(np.abs(body), [.3, .8])
    tok = np.where(np.abs(body) <= .1 * rng + 1e-9, 0, np.where(body > 0, 1, 4) + size)
    col = np.where(tok == 0, 0, np.where(tok < 4, 1, 2))
    side = (dr > 0).astype(np.int64)
    return (col * 3 ** np.arange(5)).sum(1) * 2 + side, (tok * 7 ** np.arange(5)).sum(1) * 2 + side


def name(code: int, exact: bool) -> str:
    code, base = code // 2, 7 if exact else 3
    return " ".join((TOK if exact else ["D", "V", "R"])[code // base ** i % base] for i in range(5))


def winners(codes, r, exact: bool):
    ok = (r == 1) | (r == -1)
    u, inv = np.unique(codes[ok], return_inverse=True)
    w, n = np.bincount(inv, r[ok] == 1), np.bincount(inv)
    keep = (w >= .6 * n) & (n >= 10) if exact else (w >= .55 * n) & (n >= 30)
    return u[keep], w[keep].astype(int), n[keep]


def neighbours(vt, dt, rt, vq, dq):
    """Pour chaque trade : (le plus proche était gagnant, nombre de gagnants parmi les 5 plus proches)."""
    ok = (rt == 1) | (rt == -1)
    f = lambda v, d: np.hstack([np.clip(v, -8, 8), 100 * d[:, None]]).astype(np.float32)
    T, win = f(vt[ok], dt[ok]), rt[ok] == 1
    T2, one, five = (T * T).sum(1), [], []
    for s in range(0, len(vq), 4000):
        Q = f(vq[s: s + 4000], dq[s: s + 4000])
        D = T2 - 2 * Q @ T.T
        near = np.argpartition(D, 5, axis=1)[:, :5]
        one.append(win[D.argmin(1)]); five.append(win[near].sum(1))
    return (np.concatenate(one), np.concatenate(five)) if one else (np.zeros(0, bool), np.zeros(0, int))


def top3(sid, r):
    st = [(w / (w + l), w + l, k) for k in range(len(IDS)) for w, l in [wl(r[sid == k])] if w + l >= 300]
    return sorted(st, reverse=True)


def main(folder: str, end_s: str) -> None:
    assets, A, ts, sid, dr, res, vec = load(folder)
    end = int(datetime.fromisoformat(end_s).replace(tzinfo=timezone.utc).timestamp())
    start = end - WEEK
    ts_in = ts + 60  # heure d'entrée
    cc, ce = encode(vec, dr)
    # coupure de 5 min : aucun trade d'apprentissage ne se termine pendant la semaine de test
    test, mo, old = (ts_in >= start) & (ts_in < end), (ts_in >= start - MONTH) & (ts_in < start - 300), ts_in < start - MONTH - 300
    print(f"{len(assets)} paires ; mois {loc(start - MONTH)} -> {loc(start)} : {mo.sum()} trades ; semaine -> {loc(end)} : {test.sum()} ; anciens depuis {loc(ts_in[0])} : {old.sum()}")
    print("JOURS", dict(sorted(Counter(loc(t).strftime("%m-%d") for t in ts_in[mo | test]).items())))
    print("MOIS", dict(sorted(Counter(loc(t).strftime("%Y-%m") for t in ts_in[::50]).items())), "(1 trade sur 50)")
    rng = np.random.default_rng(1)
    for e, n in enumerate((1, 3, 5)):
        r = res[:, e]
        print(f"\n#### EXPIRATION {n} MIN\nTous setups : mois {show(r[mo])} ; SEMAINE {show(r[test])} ; anciens {show(r[old])}")
        rank = top3(sid[mo], r[mo])
        for _, _, k in rank[:8]:
            print(f"RANG {IDS[k]} mois {show(r[mo & (sid == k)])} ; SEMAINE {show(r[test & (sid == k)])} ; anciens {show(r[old & (sid == k)])}")
        pool = {}
        for _, _, k in rank[:3]:
            a, b, c = (np.flatnonzero(m & (sid == k)) for m in (mo, test, old))
            print(f"\n== {IDS[k]} ({n} min)")
            add = lambda label, ib, ic: pool.setdefault(label, []).append((r[b][ib], r[c][ic]))
            add("sans tri", slice(None), slice(None))
            for label, codes, exact in (("couleurs", cc, False), ("exact", ce, True)):
                u, w, m = winners(codes[a], r[a], exact)
                ia, ib, ic = (np.isin(codes[x], u) for x in (a, b, c))
                add(label, ib, ic)
                print(f"[{label}] {len(np.unique(codes[a]))} schémas vus, {len(u)} gagnants ; mois (appris dessus) {show(r[a][ia])} ; SEMAINE {show(r[b][ib])}"
                      f" ; semaine écartés {show(r[b][~ib])} ; anciens {show(r[c][ic])} ; anciens écartés {show(r[c][~ic])}")
                sim = []
                for _ in range(300):
                    us, ws, ms = winners(codes[a], r[a][rng.permutation(len(a))], exact)
                    sim.append((len(us), ws.sum() / ms.sum() if len(us) else np.nan))
                sim = np.array(sim)
                rate = np.nanmean(sim[:, 1]) if (sim[:, 0] > 0).any() else 0
                print(f"   hasard (résultats mélangés) : {sim[:, 0].mean():.1f} schémas « gagnants » (5-95 % : {np.percentile(sim[:, 0], 5):.0f}-{np.percentile(sim[:, 0], 95):.0f}), taux {rate:.1%}")
                for j in np.argsort(-w)[:15]:
                    x, y = (r[q][codes[q] == u[j]] for q in (b, c))
                    print(f"   SCHEMA {name(int(u[j]), exact)} {'CALL' if u[j] % 2 else 'PUT'} : mois {w[j]} G {m[j] - w[j]} P ({w[j] / m[j]:.1%}) ; SEMAINE {show(x)} ; anciens {show(y)}")
            (ob, fb), (oc, fc) = (neighbours(vec[a], dr[a], r[a], vec[x], dr[x]) for x in (b, c))
            add("voisin", ob, oc); add("5 voisins", fb >= 4, fc >= 4)
            print(f"[voisin gagnant] SEMAINE {show(r[b][ob])} ; voisin perdant {show(r[b][~ob])} ; anciens {show(r[c][oc])} ; perdant {show(r[c][~oc])}")
            print(f"[5 voisins, >= 4 gagnants] SEMAINE {show(r[b][fb >= 4])} ; anciens {show(r[c][fc >= 4])}")
        print(f"\nLES 3 SETUPS ENSEMBLE ({n} min)")
        for k, v in pool.items():
            print(f"   {k} : SEMAINE {show(np.concatenate([x for x, _ in v]))} ; anciens {show(np.concatenate([y for _, y in v]))}")
        # Même recette refaite pour chaque semaine passée
        got, weeks = {x: [] for x in ("sans tri", "couleurs", "exact", "voisin", "5 voisins")}, 0
        for s in range(start - WEEK, int(ts_in[0]) + MONTH, -WEEK):
            tr, te = (ts_in >= s - MONTH) & (ts_in < s - 300), (ts_in >= s) & (ts_in < s + WEEK)
            best = top3(sid[tr], r[tr])[:3]
            if len(best) < 3 or not te.any():
                continue
            weeks += 1
            for _, _, k in best:
                a, b = np.flatnonzero(tr & (sid == k)), np.flatnonzero(te & (sid == k))
                got["sans tri"].append(r[b])
                for label, codes, exact in (("couleurs", cc, False), ("exact", ce, True)):
                    got[label].append(r[b][np.isin(codes[b], winners(codes[a], r[a], exact)[0])])
                one, five = neighbours(vec[a], dr[a], r[a], vec[b], dr[b])
                got["voisin"].append(r[b][one]); got["5 voisins"].append(r[b][five >= 4])
        print(f"\nRECETTE REFAITE CHAQUE SEMAINE PASSÉE, JUGÉE SUR LA SUIVANTE ({weeks} semaines, {n} min)")
        for k, v in got.items():
            print(f"   {k} : {show(np.concatenate(v)) if v else '-'}", flush=True)
    print("FIN")


if __name__ == "__main__":
    main(*sys.argv[1:])
