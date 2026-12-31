"""Historique ancien de Pocket Option (bougies 1 minute) par loadHistoryPeriod, en lecture seule.

Usage :
  python -m pobot.historique --sonde                 # jusqu'où peut-on remonter ? (une paire)
  python -m pobot.historique --jours 30 --out DOSSIER  # télécharge toutes les paires
Utilise une seconde connexion démo, avec une demande à la fois, pour ne pas gêner le robot en marche.
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import os
import time
from datetime import datetime, timezone

from .candles import Candle, save_csv
from .feed import PocketOptionFeed
from .live import DEFAULT_ASSETS

TF = 60
INDEX = itertools.count(int(time.time() * 100))
utc = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%d/%m/%Y %H:%M")


async def page(client, asset: str, end: float, offset: int):
    """Une page de bougies finissant vers `end` (UTC). Renvoie ({ts: ligne}, données brutes) ; ({}, None) sans réponse."""
    await client.ensure()
    index = next(INDEX)  # unique : deux demandes simultanées ne doivent jamais partager une réponse
    fut = client._wait_for(lambda ev, d: isinstance(d, dict) and str(d.get("index", "")) == str(index)
                           and str(d.get("asset", asset)) == asset)
    payload = {"asset": asset, "index": index, "time": int(end) + client.offset_s, "offset": offset, "period": TF}
    try:
        await client._send('42["loadHistoryPeriod",' + json.dumps(payload) + "]")
        _, data = await asyncio.wait_for(fut, 12)
    except asyncio.TimeoutError:
        fut.cancel()
        return {}, None
    rows = {}
    for ts, o, h, l, c in client._rows_from(data, TF):
        k = int((ts - client.offset_s) // TF * TF)
        rows[k] = (k, o, h, l, c)
    return rows, data


async def probe(client, asset: str) -> None:
    now = int(time.time() // TF * TF)
    for days, offset in ((0, 9000), (0, 60000), (1, 9000), (1, 60000), (3, 9000), (7, 9000), (14, 9000), (30, 9000),
                         (45, 9000), (90, 9000), (180, 9000)):
        rows, data = await page(client, asset, now - days * 86400, offset)
        if data is None:
            print(f"J-{days} offset {offset} : pas de réponse")
        else:
            items = data.get("data") or data.get("candles") or []
            shape = type(items[0]).__name__ + (f" {sorted(items[0])}" if isinstance(items[0], dict) else f" x{len(items[0])}") if items else "vide"
            span = f"{utc(min(rows))} -> {utc(max(rows))} UTC" if rows else "-"
            print(f"J-{days} offset {offset} : {len(items)} éléments ({shape}), {len(rows)} bougies, {span}, champs {sorted(data)}")
        await asyncio.sleep(1)


async def download(client, asset: str, start: int, end: int) -> dict:
    """Toutes les bougies clôturées de `start` à `end`, page par page en remontant le temps."""
    got, cur, empty, fails, retry = {}, end, 0, 0, 0
    while cur > start and empty < 10 and fails < 5:
        rows, data = await page(client, asset, cur, 9000)
        await asyncio.sleep(0.2)
        if data is None:
            fails += 1
            await asyncio.sleep(3 * fails)
            continue
        fails = 0
        new = {k: v for k, v in rows.items() if k not in got and k <= cur}
        if not new and retry < 3:  # page vide : on redemande avant de conclure à un trou
            retry += 1
            await asyncio.sleep(2)
            continue
        retry = 0
        if new:
            got.update(new)
            cur, empty = min(new), 0
        else:
            cur, empty = cur - 9000, empty + 1
    return {k: v for k, v in got.items() if start <= k < end}


async def download_all(client, assets, days: int, out: str, until: str | None = None) -> None:
    os.makedirs(out, exist_ok=True)
    end = int(time.time() // TF * TF) - TF
    if until:
        end = int(datetime.fromisoformat(until).replace(tzinfo=timezone.utc).timestamp())
    start = end - days * 86400
    slots = asyncio.Semaphore(3)  # trois paires à la fois, une demande en cours par paire

    async def one(asset: str) -> None:
        async with slots:
            t0 = time.time()
            got = await download(client, asset, start, end)
            save_csv(os.path.join(out, f"{asset}_60s.csv"), [Candle(*got[k]) for k in sorted(got)])
            ks = sorted(got)
            for x, y in zip(ks, ks[1:]):
                if y - x > 60:
                    print(f"  trou {asset} : {utc(x)} -> {utc(y)} UTC ({(y - x) // 60 - 1} min)")
                if abs(got[y][1] / got[x][4] - 1) > 0.01:
                    print(f"  saut de prix suspect {asset} : {utc(y)} UTC")
            span = f"{utc(min(got))} -> {utc(max(got))} UTC" if got else "-"
            print(f"{asset} : {len(got)}/{days * 1440} bougies, {span}, {time.time() - t0:.0f} s")

    await asyncio.gather(*(one(a) for a in assets))


def list_assets(client):
    """Liste des actifs envoyée par le serveur à la connexion (updateAssets) : [(symbole, nom, type, payout, ligne brute)]."""
    fut = client._wait_for(lambda ev, d: isinstance(d, list) and len(d) > 50 and isinstance(d[0], list) and len(d[0]) > 5)
    return fut


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sonde", action="store_true")
    ap.add_argument("--liste", action="store_true", help="Affiche les actifs proposés et si leur historique 1 min répond")
    ap.add_argument("--payouts", action="store_true", help="Affiche les payouts du moment, forex réel d'abord")
    ap.add_argument("--tous", metavar="ACTIFS.json", help="Télécharge tous les actifs proposés et écrit leur liste dans ce fichier")
    ap.add_argument("--sauf", nargs="*", default=[], help="Avec --tous : actifs à ne pas télécharger")
    ap.add_argument("--assets", nargs="+", default=DEFAULT_ASSETS)
    ap.add_argument("--jours", type=int, default=30)
    ap.add_argument("--fin", help="Date de fin UTC (AAAA-MM-JJTHH:MM), maintenant par défaut")
    ap.add_argument("--out", default="historique")
    args = ap.parse_args()
    feed = PocketOptionFeed(demo=True)
    actifs = list_assets(feed.client) if args.liste or args.tous or args.payouts else None
    await feed.connect()
    try:
        await feed.candles(args.assets[0], TF, count=50)  # apprend le décalage horaire du serveur
        if args.payouts:
            _, rows = await asyncio.wait_for(actifs, 20)
            print("PAYOUTS", datetime.now(timezone.utc).strftime("%d/%m/%Y %H:%M UTC"))
            for title, keep in (("forex réel", lambda a: a[3] == "currency" and not str(a[1]).endswith("_otc")),
                                ("autres", lambda a: a[3] != "currency" or str(a[1]).endswith("_otc"))):
                print(title, ":", ", ".join(f"{a[1]} {a[5]}" for a in sorted(filter(keep, rows), key=lambda a: -a[5])))
        elif args.liste:
            _, rows = await asyncio.wait_for(actifs, 20)
            print("ACTIFS", len(rows), "exemple", json.dumps(rows[0], ensure_ascii=False)[:600])
            now = int(time.time() // TF * TF)
            for a in rows:
                out = []
                for days in (5, 30):  # 5 jours = mardi, donc marché ouvert aussi pour les actifs réels
                    got, data = await page(feed.client, str(a[1]), now - days * 86400 - 6 * 3600, 9000)
                    out.append("pas de réponse" if data is None else f"{len(got)}/{sum(v[2] == v[3] for v in got.values())}")
                    await asyncio.sleep(0.15)
                print("ACTIF", json.dumps([str(x)[:40] for x in a[:7]] + [str(a[14])[:10] if len(a) > 14 else ""], ensure_ascii=False), *out)
        elif args.sonde:
            await probe(feed.client, args.assets[0])
        else:
            if args.tous:
                _, rows = await asyncio.wait_for(actifs, 20)
                with open(args.tous, "w", encoding="utf-8") as f:
                    json.dump({str(a[1]): {"nom": a[2], "type": a[3], "payout": a[5]} for a in rows}, f, ensure_ascii=False)
                args.assets = [str(a[1]) for a in rows if str(a[1]) not in args.sauf]
            await download_all(feed.client, args.assets, args.jours, args.out, args.fin)
    finally:
        await feed.close()


if __name__ == "__main__":
    asyncio.run(main())
