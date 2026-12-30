"""Client WebSocket minimal pour Pocket Option, en lecture seule (aucun ordre n'est jamais envoyé).

Remplace pocketoptionapi-async, dont le mode persistant est cassé et dont la connexion tombait
(« keepalive ping timeout ») : Pocket Option ne répond pas aux pings WebSocket, il utilise ceux de
Socket.IO (le serveur envoie « 2 », on répond « 3 »). Ici :
- pings WebSocket désactivés, réponse aux pings Socket.IO, et 42["ps"] toutes les 20 s ;
- reconnexion automatique avec attente croissante si la connexion tombe ;
- bougies par changeSymbol (≈ 100 dernières) et, si le serveur l'accepte, loadHistoryPeriod
  pour remonter plus loin ; tout est cumulé en mémoire, donc l'historique s'allonge avec le temps ;
- horodatage corrigé automatiquement si le serveur est décalé (heure de Pocket Option = UTC+2).
Le SSID n'est jamais affiché.
"""
from __future__ import annotations

import asyncio
import json
import random
import ssl
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import websockets

from .candles import Candle

DEMO_URLS = [
    "wss://demo-api-eu.po.market/socket.io/?EIO=4&transport=websocket",
    "wss://try-demo-eu.po.market/socket.io/?EIO=4&transport=websocket",
]
REAL_URLS = [
    "wss://api-eu.po.market/socket.io/?EIO=4&transport=websocket",
    "wss://api-fr.po.market/socket.io/?EIO=4&transport=websocket",
    "wss://api-l.po.market/socket.io/?EIO=4&transport=websocket",
]
HEADERS = {
    "Origin": "https://pocketoption.com",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Cache-Control": "no-cache",
}
HISTORY_EVENTS = ("updateHistoryNewFast", "updateHistoryNew", "updateHistory")


class AuthRefused(Exception):
    """Le serveur a refusé la session (SSID expiré, mal copié, autre compte...)."""


def _as_float(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_candle(item: Any) -> Optional[Tuple[float, float, float, float, float]]:
    """(ts, open, high, low, close) depuis [ts, open, close, high, low] ou {time, open, close, high, low}."""
    if isinstance(item, dict):
        ts = _as_float(item.get("time") or item.get("timestamp") or item.get("t"))
        o, c = _as_float(item.get("open")), _as_float(item.get("close"))
        h, l = _as_float(item.get("high")), _as_float(item.get("low"))
        if None in (ts, o, c):
            return None
        h = h if h is not None else max(o, c)
        l = l if l is not None else min(o, c)
    elif isinstance(item, (list, tuple)) and len(item) >= 5:
        vals = [_as_float(x) for x in item[:5]]
        if None in vals:
            return None
        ts, o, c = vals[0], vals[1], vals[2]
        h, l = max(vals[1:5]), min(vals[1:5])  # l'ordre high/low varie selon les sources
    else:
        return None
    if ts > 1e11:  # millisecondes
        ts /= 1000.0
    return ts, o, h, l, c


def ticks_to_candles(ticks: List[Any], tf: int) -> List[Tuple[float, float, float, float, float]]:
    """Construit des bougies à partir de ticks [ts, prix] ou {time, price}."""
    out: Dict[int, List[float]] = {}
    for t in ticks:
        if isinstance(t, dict):
            ts, p = _as_float(t.get("time")), _as_float(t.get("price"))
        elif isinstance(t, (list, tuple)) and len(t) >= 2:
            ts, p = _as_float(t[0]), _as_float(t[1])
        else:
            continue
        if ts is None or p is None:
            continue
        if ts > 1e11:
            ts /= 1000.0
        k = int(ts // tf * tf)
        c = out.get(k)
        if c is None:
            out[k] = [k, p, p, p, p]
        else:
            c[2], c[3], c[4] = max(c[2], p), min(c[3], p), p
    return [tuple(v) for _, v in sorted(out.items())]


class PocketOptionClient:
    def __init__(self, auth_message: str, demo: bool = True, log: Callable[[str], None] = print,
                 urls: Optional[List[str]] = None) -> None:
        self.auth = auth_message
        self.urls = urls or (DEMO_URLS if demo else REAL_URLS)
        self.log = log
        self.ws = None
        self.connected = False
        self.authed = False
        self.last_error = ""
        self._reader: Optional[asyncio.Task] = None
        self._pinger: Optional[asyncio.Task] = None
        self._pending_binary: List[str] = []
        self._waiters: List[Tuple[Callable[[str, Any], bool], asyncio.Future]] = []
        self._lock = asyncio.Lock()
        self._fails = 0
        self.offset_s = 0  # décalage horaire du serveur, appris sur les bougies reçues
        self.store: Dict[Tuple[str, int], Dict[int, Tuple[float, float, float, float, float]]] = {}
        self.payouts: Dict[str, int] = {}  # payout % par actif, mis à jour quand Pocket Option envoie la liste
        self.payouts_at = 0.0
        self._history_ok = True  # loadHistoryPeriod répond-il ?
        self.last_rx = 0.0

    # ---------- connexion ----------
    async def connect(self) -> None:
        errors = []
        for url in self.urls:
            try:
                await self._connect_one(url)
                self._fails = 0
                return
            except AuthRefused as e:
                errors.append(f"{url.split('/')[2]} : {e}")
            except Exception as e:
                errors.append(f"{url.split('/')[2]} : {type(e).__name__}: {str(e)[:150]}")
            await self._drop()
        self.last_error = " | ".join(errors)
        if any("refusé" in e for e in errors):
            raise AuthRefused(self.last_error)
        raise ConnectionError(self.last_error)

    async def _connect_one(self, url: str) -> None:
        ctx = ssl.create_default_context()
        self.ws = await asyncio.wait_for(
            websockets.connect(url, ssl=ctx, extra_headers=HEADERS, ping_interval=None, ping_timeout=None,
                               close_timeout=5, max_size=2 ** 24), 15)
        first = str(await asyncio.wait_for(self.ws.recv(), 10))
        if not first.startswith("0"):
            raise ConnectionError("réponse inattendue du serveur")
        await self.ws.send("40")
        second = str(await asyncio.wait_for(self.ws.recv(), 10))
        if not second.startswith("40"):
            raise ConnectionError("réponse inattendue du serveur (40)")
        self.connected = True
        self._reader = asyncio.create_task(self._read_loop())
        fut = self._wait_for(lambda ev, data: ev in ("successauth", "NotAuthorized"))
        await self.ws.send(self.auth)
        try:
            ev, _ = await asyncio.wait_for(fut, 15)
        except asyncio.TimeoutError:
            raise AuthRefused("authentification refusée (pas de réponse du serveur)")
        except ConnectionError:
            raise AuthRefused("authentification refusée (le serveur a fermé la session)")
        if ev != "successauth":
            raise AuthRefused("authentification refusée (NotAuthorized)")
        self.authed = True
        self._pinger = asyncio.create_task(self._ping_loop())

    async def _drop(self) -> None:
        self.connected = False
        self.authed = False
        for t in (self._pinger, self._reader):
            if t and not t.done() and t is not asyncio.current_task():
                t.cancel()
        self._pinger = self._reader = None
        if self.ws is not None:
            try:
                await asyncio.wait_for(self.ws.close(), 5)
            except Exception:
                pass
        self.ws = None
        for _, fut in self._waiters:
            if not fut.done():
                fut.set_exception(ConnectionError("connexion perdue"))
        self._waiters.clear()
        self._pending_binary.clear()

    async def close(self) -> None:
        await self._drop()

    async def reconnect(self) -> None:
        self.log("Aucune paire ne répond : reconnexion...")
        await self._drop()
        await self.ensure()

    async def ensure(self) -> None:
        """Reconnecte si besoin, avec une attente croissante (5 s, 10 s, 20 s... 2 min max)."""
        if self.connected:
            return
        async with self._lock:
            while not self.connected:
                try:
                    await self.connect()
                    self.log("Reconnecté à Pocket Option.")
                    return
                except AuthRefused:
                    raise
                except Exception as e:
                    self._fails += 1
                    wait = min(120, 5 * 2 ** min(self._fails - 1, 5))
                    self.log(f"Reconnexion impossible ({str(e)[:120]}), nouvel essai dans {wait} s")
                    await asyncio.sleep(wait)

    # ---------- réception ----------
    def _wait_for(self, pred: Callable[[str, Any], bool]) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self._waiters.append((pred, fut))
        return fut

    def _on_stream(self, data: Any) -> None:
        """updateStream : [[actif, ts, prix], ...] → met à jour la bougie en cours de chaque actif suivi."""
        if not isinstance(data, list):
            return
        for t in data:
            if not (isinstance(t, (list, tuple)) and len(t) >= 3):
                continue
            asset, ts, price = str(t[0]), _as_float(t[1]), _as_float(t[2])
            if ts is None or price is None:
                continue
            if ts > 1e11:
                ts /= 1000.0
            for (a, tf), book in self.store.items():
                if a != asset or not book:
                    continue
                k = int((ts - self.offset_s) // tf * tf)
                if k < max(book):
                    continue
                c = book.get(k)
                book[k] = (k, price, price, price, price) if c is None else \
                    (k, c[1], max(c[2], price), min(c[3], price), price)

    def _on_assets(self, data: Any) -> None:
        """Liste des actifs (updateAssets) : [id, nom, libellé, type, précision, payout %, ...]. Garde les payouts."""
        n = 0
        for a in data:
            if isinstance(a, list) and len(a) > 5 and isinstance(a[1], str) and isinstance(a[5], (int, float)):
                self.payouts[a[1]] = int(a[5])
                n += 1
        if n:
            if time.time() - self.payouts_at > 1800:
                self.log(f"Payouts lus pour {n} actifs")
            self.payouts_at = time.time()

    def _dispatch(self, event: str, data: Any) -> None:
        if event == "updateStream":
            self._on_stream(data)
        elif isinstance(data, list) and data and isinstance(data[0], list) and len(data[0]) > 5:
            self._on_assets(data)
        for item in list(self._waiters):
            pred, fut = item
            if fut.done():
                self._waiters.remove(item)
                continue
            try:
                ok = pred(event, data)
            except Exception:
                ok = False
            if ok:
                fut.set_result((event, data))
                self._waiters.remove(item)

    async def _read_loop(self) -> None:
        try:
            async for msg in self.ws:
                self.last_rx = time.time()
                if isinstance(msg, (bytes, bytearray)):
                    event = self._pending_binary.pop(0) if self._pending_binary else "binary"
                    try:
                        data = json.loads(bytes(msg).decode("utf-8"))
                    except Exception:
                        data = None
                    self._dispatch(event, data)
                    continue
                if msg == "2":
                    await self.ws.send("3")
                elif msg.startswith("45") and "-" in msg[:8]:
                    # Événement Socket.IO binaire « 45N-[nom, ...] » suivi de N pièces jointes binaires
                    try:
                        n = int(msg[2:msg.index("-")] or 1)
                        arr = json.loads(msg[msg.index("["):])
                        self._pending_binary.extend([str(arr[0])] * max(1, n))
                    except Exception:
                        self._pending_binary.append("binary")
                elif msg.startswith("42"):
                    try:
                        arr = json.loads(msg[2:])
                        self._dispatch(str(arr[0]), arr[1] if len(arr) > 1 else None)
                    except Exception:
                        pass
                elif msg.startswith("41"):  # le serveur ferme la session Socket.IO
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {str(e)[:150]}"
        if self.connected and self.authed:
            self.log(f"Connexion perdue ({self.last_error or 'fermée par le serveur'}), reconnexion...")
        await self._drop()

    async def _ping_loop(self) -> None:
        try:
            while self.connected:
                await asyncio.sleep(20)
                if self.last_rx and time.time() - self.last_rx > 75:
                    # Plus rien reçu depuis 75 s (le serveur pingue toutes les ~25 s) : connexion morte
                    self.last_error = "plus de données du serveur depuis 75 s"
                    transport = getattr(self.ws, "transport", None)
                    if transport is not None:
                        transport.abort()  # fait sortir la boucle de lecture, qui déclenche la reconnexion
                    return
                if self.ws is not None:
                    await self.ws.send('42["ps"]')
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def _send(self, text: str) -> None:
        if not self.connected or self.ws is None:
            raise ConnectionError("non connecté")
        await self.ws.send(text)

    # ---------- bougies ----------
    def _learn_offset(self, newest_ts: float, tf: int) -> None:
        """Pocket Option horodate parfois à l'heure du serveur (UTC+2). La bougie la plus récente
        doit commencer dans les dernières minutes : sinon on mesure le décalage en heures entières."""
        diff = newest_ts - time.time()
        hours = round(diff / 3600)
        if abs(diff) > 600 and hours != 0:
            new = hours * 3600
            if new != self.offset_s:
                self.offset_s = new
                self.log(f"Horloge du serveur décalée de {hours:+d} h : horodatage corrigé.")
        elif abs(diff) <= 600 and self.offset_s:
            self.offset_s = 0

    def _merge(self, asset: str, tf: int, rows: List[Tuple[float, float, float, float, float]],
               learn: bool = True) -> int:
        """learn=True seulement pour les bougies les plus récentes (changeSymbol), pas pour l'historique."""
        if not rows:
            return 0
        if learn:
            self._learn_offset(max(r[0] for r in rows), tf)
        book = self.store.setdefault((asset, tf), {})
        before = len(book)
        for ts, o, h, l, c in rows:
            k = int((ts - self.offset_s) // tf * tf)
            book[k] = (k, o, h, l, c)
        if len(book) > 5000:
            for k in sorted(book)[:-5000]:
                del book[k]
        return len(book) - before

    def _merge_ticks(self, asset: str, tf: int, data: Any) -> None:
        """Les ticks récents (« history ») donnent les dernières bougies, même si la liste « candles »
        a une minute de retard. La première minute des ticks est incomplète : on ne l'utilise pas."""
        if not isinstance(data, dict) or not isinstance(data.get("history"), list):
            return
        rows = ticks_to_candles(data["history"], tf)[1:]
        book = self.store.setdefault((asset, tf), {})
        for ts, o, h, l, c in rows:
            k = int((ts - self.offset_s) // tf * tf)
            old = book.get(k)
            # garde l'ouverture de la bougie officielle si elle existe, prend les extrêmes et la clôture des ticks
            book[k] = (k, old[1] if old else o, max(h, old[2]) if old else h, min(l, old[3]) if old else l, c)

    def _rows_from(self, data: Any, tf: int) -> List[Tuple[float, float, float, float, float]]:
        if not isinstance(data, dict):
            return []
        rows = [r for r in (parse_candle(x) for x in (data.get("candles") or [])) if r]
        if not rows:
            items = data.get("data") or []
            rows = [r for r in (parse_candle(x) for x in items) if r]
            if not rows and items:
                rows = ticks_to_candles(items, tf)
        return rows

    async def candles(self, asset: str, tf: int, count: int = 300) -> List[Candle]:
        await self.ensure()
        fut = self._wait_for(lambda ev, d: isinstance(d, dict) and str(d.get("asset", "")) == asset
                             and (ev in HISTORY_EVENTS or isinstance(d.get("candles"), list)) and "index" not in d)
        try:
            await self._send('42["changeSymbol",' + json.dumps({"asset": asset, "period": tf}) + "]")
            _, data = await asyncio.wait_for(fut, 6)
        except asyncio.TimeoutError:
            fut.cancel()
            raise TimeoutError(f"pas de réponse pour {asset}")
        except ConnectionError:
            await self.ensure()
            raise
        self._merge(asset, tf, self._rows_from(data, tf))
        self._merge_ticks(asset, tf, data)
        book = self.store.get((asset, tf), {})
        if len(book) < count and self._history_ok:
            await self._load_history(asset, tf, count)
            book = self.store.get((asset, tf), {})
        return [Candle(*v) for _, v in sorted(book.items())][-count:]

    async def _load_history(self, asset: str, tf: int, count: int) -> None:
        """Remonte l'historique par pages avec loadHistoryPeriod (s'arrête si le serveur ne répond pas)."""
        for _ in range(6):
            book = self.store.get((asset, tf), {})
            if len(book) >= count:
                return
            oldest = min(book) if book else int(time.time())
            index = int(time.time() * 100) + random.randint(0, 99)
            fut = self._wait_for(lambda ev, d, i=index: isinstance(d, dict) and str(d.get("index", "")) == str(i))
            payload = {"asset": asset, "index": index, "time": oldest + self.offset_s,
                       "offset": 150 * tf, "period": tf}
            try:
                await self._send('42["loadHistoryPeriod",' + json.dumps(payload) + "]")
                _, data = await asyncio.wait_for(fut, 8)
            except asyncio.TimeoutError:
                fut.cancel()
                self._history_ok = False
                self.log("Historique long non disponible : il se complétera au fil des minutes.")
                return
            except ConnectionError:
                return
            if self._merge(asset, tf, self._rows_from(data, tf), learn=False) == 0:
                return
            await asyncio.sleep(0.25)  # le serveur limite la fréquence des demandes
