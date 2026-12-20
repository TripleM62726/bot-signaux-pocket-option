"""Lecture des statistiques du backtest (setup_stats.json) pour annoter les signaux."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass
class SetupScore:
    setup: str
    winrate: float
    trades: int
    scope: str  # "marché" (cet actif) ou "global" (tous les marchés)
    kept: bool


class StatsBook:
    def __init__(self, path: str = "setup_stats.json") -> None:
        self.loaded = os.path.exists(path)
        data = json.load(open(path)) if self.loaded else {}
        self.assets: Dict[str, Dict[str, dict]] = data.get("assets", {})
        self.all: Dict[str, dict] = data.get("all", {})
        self.min_trades: int = data.get("min_trades", 200)
        self.min_oos: int = data.get("min_oos", 50)

    def score(self, asset: str, setup: str) -> Optional[SetupScore]:
        """Score du setup sur CE marché s'il y a assez de trades, sinon sur l'ensemble des marchés.
        Le taux affiché est celui des périodes jamais vues par la sélection (walk-forward)."""
        min_oos = self.min_oos
        r = self.assets.get(asset, {}).get(setup)
        if r and r.get("trades_oos", 0) >= min_oos:
            return SetupScore(setup, r["winrate_oos"], r["trades_oos"], "marché", r["kept"])
        g = self.all.get(setup)
        if g and g.get("trades_oos", 0) > 0:
            return SetupScore(setup, g["winrate_oos"], g["trades_oos"], "global", g["kept"])
        return None

    def enabled(self, asset: str) -> Optional[List[str]]:
        """Setups autorisés pour cet actif. None = pas de backtest, tout est autorisé."""
        if not self.loaded:
            return None
        if asset in self.assets:
            return [k for k, r in self.assets[asset].items() if r["kept"]]
        return [k for k, r in self.all.items() if r["kept"]]
