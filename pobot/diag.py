"""Diagnostic de connexion à Pocket Option, sans jamais afficher le SSID.

Usage : python -m pobot.diag
Affiche seulement : le format du SSID (oui/non), puis pour chaque serveur démo,
si la connexion s'ouvre et quels événements le serveur renvoie après l'authentification.
"""
from __future__ import annotations

import asyncio
import json
import os
import ssl

import websockets

from .feed import build_auth

URLS = [
    "wss://demo-api-eu.po.market/socket.io/?EIO=4&transport=websocket",
    "wss://try-demo-eu.po.market/socket.io/?EIO=4&transport=websocket",
]
HEADERS = {
    "Origin": "https://pocketoption.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
}


def check_format(ssid: str) -> bool:
    print(f"SSID fourni : {len(ssid.strip())} caractères")
    if not ssid.strip().startswith('42["auth",'):
        print("  → valeur de session seule : le robot fabrique le message 42[\"auth\",...] "
              f"(PO_UID {'fourni' if os.environ.get('PO_UID') else 'absent, uid=0'})")
    ssid = build_auth(ssid)
    try:
        data = json.loads(ssid[2:])[1]
    except Exception:
        print("  ✗ JSON illisible (message coupé ou guillemets modifiés ?)")
        return False
    session = str(data.get("session", ""))
    print(f"  ✓ format 42[\"auth\",...] · session : {len(session)} caractères · "
          f"isDemo={data.get('isDemo')} · uid présent={'oui' if data.get('uid') else 'non'} · "
          f"platform={data.get('platform')}")
    if data.get("isDemo") != 1:
        print("  ⚠ isDemo n'est pas 1 : ce SSID vient du compte RÉEL, le robot se connecte au démo")
    return True


def event_name(msg: str) -> str:
    if msg.startswith("42") or msg.startswith("451-"):
        try:
            body = msg[msg.index("["):]
            return "événement " + str(json.loads(body)[0])
        except Exception:
            return "événement (illisible)"
    return "paquet " + msg[:2]


async def probe(url: str, ssid: str, headers: dict = HEADERS, label: str = "") -> None:
    print(f"\nServeur {url.split('/')[2]} {label}")
    ctx = ssl.create_default_context()
    try:
        ws = await asyncio.wait_for(websockets.connect(url, ssl=ctx, extra_headers=headers), 15)
    except Exception as e:
        print(f"  ✗ connexion refusée : {type(e).__name__}: {str(e)[:200]}")
        return
    print("  ✓ connexion WebSocket ouverte")
    try:
        first = await asyncio.wait_for(ws.recv(), 10)
        print(f"  reçu : {event_name(str(first))}")
        await ws.send("40")
        second = await asyncio.wait_for(ws.recv(), 10)
        print(f"  reçu : {event_name(str(second))}")
        await ws.send(ssid)
        print("  authentification envoyée, réponses pendant 10 s :")
        end = asyncio.get_event_loop().time() + 10
        seen = []
        asked = False
        while asyncio.get_event_loop().time() < end:
            try:
                m = await asyncio.wait_for(ws.recv(), max(0.1, end - asyncio.get_event_loop().time()))
            except asyncio.TimeoutError:
                break
            if isinstance(m, (bytes, bytearray)):
                try:
                    obj = json.loads(bytes(m).decode("utf-8"))
                    keys = sorted(obj.keys())[:8] if isinstance(obj, dict) else f"liste de {len(obj)}"
                    if isinstance(obj, list) and len(obj) > 50 and os.environ.get("DIAG_ACTIFS"):
                        # Liste des actifs (updateAssets) : paires OTC de devises, avec leurs champs bruts
                        for a in obj:
                            if isinstance(a, list) and len(a) > 3 and str(a[1]).endswith("_otc") and "currency" in str(a[3]):
                                print("      ACTIF", json.dumps(a[:20], ensure_ascii=False)[:300])
                    if isinstance(obj, dict):
                        for k in ("candles", "history", "data"):
                            if isinstance(obj.get(k), list):
                                keys = f"{keys} {k}={len(obj[k])}"
                except Exception:
                    keys = "?"
                m = "<binaire>"
                binkeys = f"données binaires {keys}"
            else:
                binkeys = None
            name = event_name(str(m)) if m != "<binaire>" else "données binaires"
            if m == "2":
                await ws.send("3")
            if binkeys:
                name = binkeys
            if name not in seen:
                seen.append(name)
                print(f"    - {name}")
            if "successauth" in name and not asked:
                asked = True
                await ws.send('42["changeSymbol",{"asset":"EURUSD_otc","period":60}]')
                print("    (demande de bougies EURUSD_otc envoyée)")
                end = asyncio.get_event_loop().time() + 8
        if not seen:
            print("    (aucune réponse)")
        if "événement successauth" in seen:
            print("  ✓ AUTHENTIFICATION RÉUSSIE")
        else:
            print("  ✗ authentification refusée (session expirée, mauvaise valeur, ou uid manquant : ajoute le secret PO_UID)")
    except Exception as e:
        print(f"  ✗ erreur : {type(e).__name__}: {str(e)[:200]}")
    finally:
        await ws.close()


async def main() -> None:
    ssid = os.environ.get("PO_SSID", "")
    if not ssid:
        raise SystemExit("PO_SSID manquant")
    if not check_format(ssid):
        return
    auth = build_auth(ssid)
    for url in URLS:
        await probe(url, auth)
    # Variante : même navigateur que celui enregistré dans le cookie ci_session (compte démo).
    from urllib.parse import unquote
    import re
    raw = unquote(ssid.strip())
    m = re.search(r'user_agent";s:\d+:"([^"]+)"', raw)
    if raw.startswith("a:") and m:
        await probe(URLS[0], auth, dict(HEADERS, **{"User-Agent": m.group(1)}), "(démo, user-agent du cookie)")
    print("\nTest final avec la bibliothèque du robot (connexion + historique EURUSD_otc) :")
    from .feed import PocketOptionFeed
    feed = PocketOptionFeed()
    try:
        await asyncio.wait_for(feed.connect(), 60)
        cs = await asyncio.wait_for(feed.candles("EURUSD_otc", 60, count=300), 90)
        print(f"  ✓ ROBOT CONNECTÉ : {len(cs)} bougies reçues" + (f", dernier cours {cs[-1].close}" if cs else ""))
    except BaseException as e:
        print(f"  ✗ échec : {type(e).__name__}: {str(e)[:200]}")
    finally:
        try:
            await asyncio.wait_for(feed.close(), 10)
        except BaseException:
            pass


if __name__ == "__main__":
    asyncio.run(main())
