"""Même test que pobot.analyse_schemas, pour TOUS les setups (demande de Mike, 31/12/2026).

Usage : python -m pobot.analyse_schemas_tous DOSSIER_NPZ FIN_SEMAINE_UTC
Mêmes périodes et mêmes règles, inchangées : « couleurs » gagnant si vu >= 30 fois et >= 55 % sur le mois ; « exact »
(couleurs + taille) si vu >= 10 fois et >= 60 %. Un schéma « tient » s'il fait >= 52,1 % (gain de 92 %) ensuite.
Lignes à points-virgules : SETUP;min;id;mois G;P;semaine G;P;anciens G;P
                          SCHEMA;min;type;id;sens;schéma;mois G;P;semaine G;P;anciens G;P
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

import numpy as np

from .analyse_schemas import IDS, MONTH, WEEK, encode, load, loc, name, show, winners, wl

BE, SIMS = 1 / 1.92, 200


def main(folder: str, end_s: str) -> None:
    assets, A, ts, sid, dr, res, vec = load(folder)
    end = int(datetime.fromisoformat(end_s).replace(tzinfo=timezone.utc).timestamp())
    start, t = end - WEEK, ts + 60
    cc, ce = encode(vec, dr)
    masks = ((t >= start - MONTH) & (t < start - 300), (t >= start) & (t < end), t < start - MONTH - 300)
    print(f"{len(assets)} paires ; mois {loc(start - MONTH)} -> {loc(start)} ; semaine -> {loc(end)} ; anciens depuis {loc(t[0])}")
    idx = [[np.flatnonzero(m & (sid == k)) for m in masks] for k in range(len(IDS))]
    rng = np.random.default_rng(1)
    csv = lambda *rs: ";".join(f"{w};{l}" for w, l in map(wl, rs))
    for e, n in enumerate((1, 3, 5)):
        r = res[:, e]
        for k, (a, b, c) in enumerate(idx):
            print(f"SETUP;{n};{IDS[k]};{csv(r[a], r[b], r[c])}")
        for label, codes, exact in (("couleurs", cc, False), ("exact", ce, True)):
            rows, pm, pb, pc, rb, rc, sim = [], [], [], [], [], [], np.zeros(SIMS)
            for k, (a, b, c) in enumerate(idx):
                if not len(a):
                    continue
                u, w, m = winners(codes[a], r[a], exact)
                for q, out, rest in ((a, pm, None), (b, pb, rb), (c, pc, rc)):
                    hit = np.isin(codes[q], u)
                    out.append(q[hit])
                    if rest is not None:
                        rest.append(q[~hit])
                for x in u:
                    rs = [r[q][codes[q] == x] for q in (a, b, c)]
                    rows.append([wl(v) for v in rs])
                    print(f"SCHEMA;{n};{label};{IDS[k]};{'CALL' if x % 2 else 'PUT'};{name(int(x), exact)};{csv(*rs)}")
                for s in range(SIMS):
                    sim[s] += len(winners(codes[a], r[a][rng.permutation(len(a))], exact)[0])
            v = np.array(rows, float).reshape(-1, 3, 2)
            tot = v.sum(2)
            p = v[:, :, 0] / np.maximum(tot, 1)
            week, old = (tot[:, 1] > 0) & (p[:, 1] >= BE), (tot[:, 2] > 0) & (p[:, 2] >= BE)
            print(f"BILAN {n} min {label} : {len(v)} schémas gagnants ; hasard {sim.mean():.0f} (5-95 % : {np.percentile(sim, 5):.0f}-{np.percentile(sim, 95):.0f})"
                  f" ; revus la semaine {(tot[:, 1] > 0).sum()}, tiennent la semaine {week.sum()} ; tiennent sur les anciens {old.sum()} ; les deux {(week & old).sum()}")
            for title, parts in (("mois", pm), ("SEMAINE", pb), ("semaine écartés", rb), ("anciens", pc), ("anciens écartés", rc)):
                q = np.concatenate(parts)
                key = np.unique(ts[q] * 1000 + A[q].astype(np.int64) * 2 + (dr[q] > 0), return_index=True)[1]
                print(f"   {title} : {show(r[q])} ; sans doublon entre setups {show(r[q][key])}", flush=True)
    print("FIN")


if __name__ == "__main__":
    main(*sys.argv[1:])
