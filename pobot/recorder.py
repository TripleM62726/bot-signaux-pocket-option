"""Enregistrement local pour le backtest : bougies Pocket Option et résultat de chaque signal.

- enregistrements/ACTIF_60s.csv : bougies clôturées (même format que fetch_history, lisible par le backtest)
- enregistrements/journal_signaux.csv : un signal par ligne avec son résultat (Gagné/Perdu/Égalité)
Une archive .zip de ce dossier peut être envoyée sur Telegram (chaque jour, voir live.py).
"""
from __future__ import annotations

import csv
import os
import zipfile
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional

from .candles import Candle

JOURNAL_COLS = ["date_utc", "actif", "direction", "setups", "bougie_signal_utc", "prix_entree",
                "prix_sortie", "resultat"]


class Recorder:
    def __init__(self, folder: str = "enregistrements", timeframe: int = 60) -> None:
        self.folder = folder
        self.tf = timeframe
        self.last_ts: Dict[str, int] = {}
        os.makedirs(folder, exist_ok=True)

    def _candles_path(self, asset: str) -> str:
        return os.path.join(self.folder, f"{asset}_{self.tf}s.csv")

    def _last_saved(self, asset: str) -> int:
        if asset in self.last_ts:
            return self.last_ts[asset]
        last = 0
        path = self._candles_path(asset)
        if os.path.exists(path):
            with open(path, newline="") as f:
                for row in csv.reader(f):
                    if row and row[0].isdigit():
                        last = max(last, int(row[0]))
        self.last_ts[asset] = last
        return last

    def add_candles(self, asset: str, closed: Iterable[Candle]) -> int:
        """Ajoute les bougies clôturées pas encore enregistrées. Renvoie le nombre ajouté."""
        last = self._last_saved(asset)
        new = [c for c in closed if c.ts > last]
        if not new:
            return 0
        path = self._candles_path(asset)
        header = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if header:
                w.writerow(["timestamp", "open", "high", "low", "close"])
            for c in sorted(new, key=lambda c: c.ts):
                w.writerow([c.ts, c.open, c.high, c.low, c.close])
        self.last_ts[asset] = max(c.ts for c in new)
        return len(new)

    def add_result(self, asset: str, direction: str, setups, signal_ts: int, entry: float,
                   exit_price: float, result: int) -> None:
        path = os.path.join(self.folder, "journal_signaux.csv")
        header = not os.path.exists(path)
        utc = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M")
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if header:
                w.writerow(JOURNAL_COLS)
            w.writerow([datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), asset, direction,
                        "+".join(setups), utc(signal_ts), entry, exit_price,
                        "gagne" if result > 0 else "perdu" if result < 0 else "egalite"])

    def add_prealert(self, asset: str, direction: str, candle_ts: int, confirmed: bool) -> None:
        """Pré-alertes (20 s avant la clôture) et si elles ont été confirmées : pour mesurer leur fiabilité.
        Le journal des signaux et le backtest ne comptent, eux, que les signaux confirmés."""
        path = os.path.join(self.folder, "journal_prealertes.csv")
        header = not os.path.exists(path)
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if header:
                w.writerow(["date_utc", "actif", "direction", "bougie_utc", "confirmee"])
            w.writerow([datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), asset, direction,
                        datetime.fromtimestamp(candle_ts, timezone.utc).strftime("%Y-%m-%d %H:%M"),
                        "oui" if confirmed else "non"])

    def add_state(self, on: bool) -> None:
        """Boutons Start / Stop de Telegram : gardé pour que l'état survive aux relances (fusionné comme les journaux)."""
        path = os.path.join(self.folder, "journal_envoi.csv")
        header = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if header:
                w.writerow(["date_utc", "envoi"])
            w.writerow([datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), "start" if on else "stop"])

    def add_pairs(self, assets) -> None:
        """Paires choisies dans Telegram (bouton Paires), gardées entre les relances."""
        path = os.path.join(self.folder, "journal_paires.csv")
        header = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if header:
                w.writerow(["date_utc", "paires"])
            w.writerow([datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), " ".join(sorted(assets))])

    def last_pairs(self) -> Optional[List[str]]:
        path = os.path.join(self.folder, "journal_paires.csv")
        try:
            with open(path, newline="", encoding="utf-8") as f:
                rows = [r for r in csv.reader(f) if len(r) == 2 and r[0][:2] == "20"]
        except OSError:
            return None
        return sorted(rows, key=lambda r: r[0])[-1][1].split() if rows else None

    def results_of_day(self, day: str) -> List[dict]:
        """Résultats des signaux dont la bougie signal tombe ce jour-là (heure locale), pour le bilan du soir."""
        path = os.path.join(self.folder, "journal_signaux.csv")
        out, seen = [], set()
        try:
            with open(path, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    try:
                        t = datetime.strptime(r["bougie_signal_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).astimezone()
                    except (KeyError, ValueError):
                        continue
                    key = (r.get("actif"), r.get("bougie_signal_utc"), r.get("direction"))
                    if t.strftime("%Y-%m-%d") != day or key in seen or r.get("resultat") == "egalite":
                        continue
                    seen.add(key)
                    out.append({"asset": r["actif"], "setups": (r.get("setups") or "").split("+"),
                                "hour": t.hour, "win": r.get("resultat") == "gagne"})
        except OSError:
            pass
        return out

    def add_mode(self, mode) -> None:
        """Mode(s) de stratégie choisi(s) (normal, r26, r10, r3... ; 2 au plus, « r26+r10 »), gardés entre les relances."""
        if not isinstance(mode, str):
            mode = "+".join(mode)
        path = os.path.join(self.folder, "journal_mode.csv")
        header = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if header:
                w.writerow(["date_utc", "mode"])
            w.writerow([datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), mode])

    def last_mode(self) -> list:
        path = os.path.join(self.folder, "journal_mode.csv")
        try:
            with open(path, newline="", encoding="utf-8") as f:
                rows = [r for r in csv.reader(f) if len(r) == 2 and r[0][:2] == "20" and r[1] != "mode"]
        except OSError:
            return ["normal"]
        last = sorted(rows, key=lambda r: r[0])[-1][1] if rows else "normal"
        return ["normal"] if last in ("heures", "") else last.split("+")

    def add_period(self, tf: int) -> None:
        """Durée choisie (bougies et expiration, en secondes), gardée entre les relances."""
        path = os.path.join(self.folder, "journal_periode.csv")
        header = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if header:
                w.writerow(["date_utc", "secondes"])
            w.writerow([datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), int(tf)])

    def last_period(self, default: int = 60) -> int:
        path = os.path.join(self.folder, "journal_periode.csv")
        try:
            with open(path, newline="", encoding="utf-8") as f:
                rows = [r for r in csv.reader(f) if len(r) == 2 and r[0][:2] == "20" and r[1].isdigit()]
        except OSError:
            return default
        return int(sorted(rows, key=lambda r: r[0])[-1][1]) if rows else default

    def last_state(self, default: bool = True) -> bool:
        path = os.path.join(self.folder, "journal_envoi.csv")
        try:
            with open(path, newline="", encoding="utf-8") as f:
                rows = [r for r in csv.reader(f) if len(r) == 2 and r[1] in ("start", "stop")]
        except OSError:
            return default
        return sorted(rows, key=lambda r: r[0])[-1][1] == "start" if rows else default

    def archive(self, path: Optional[str] = None) -> Optional[str]:
        """Crée une archive .zip du dossier d'enregistrements. None s'il est vide."""
        files = [n for n in sorted(os.listdir(self.folder)) if n.endswith(".csv")]
        if not files:
            return None
        path = path or f"enregistrements_{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for n in files:
                z.write(os.path.join(self.folder, n), n)
        return path
