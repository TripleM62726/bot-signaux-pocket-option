"""Contexte de marché : ATR, tendances (EMA), niveaux SNR, filtres de régime."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Sequence

from .candles import Candle


def ema(values: Sequence[float], period: int) -> List[float]:
    k = 2 / (period + 1)
    out: List[float] = []
    for i, v in enumerate(values):
        out.append(v if i == 0 else v * k + out[-1] * (1 - k))
    return out


def atr(candles: Sequence[Candle], period: int) -> float:
    if len(candles) < 2:
        return candles[-1].range if candles else 0.0
    trs = []
    for prev, c in zip(candles[-period - 1:-1], candles[-period:]):
        trs.append(max(c.high - c.low, abs(c.high - prev.close), abs(c.low - prev.close)))
    return sum(trs) / len(trs) if trs else 0.0


def trend_of(closes: Sequence[float], period: int, slope_bars: int = 5) -> int:
    """+1 haussier, -1 baissier, 0 neutre : prix et pente de l'EMA dans le même sens."""
    if len(closes) < period + slope_bars:
        return 0
    e = ema(closes, period)
    slope = e[-1] - e[-1 - slope_bars]
    if closes[-1] > e[-1] and slope > 0:
        return 1
    if closes[-1] < e[-1] and slope < 0:
        return -1
    return 0


def snr_levels(candles: Sequence[Candle], lookback: int, pivot: int, merge_dist: float) -> List[float]:
    """Niveaux support/résistance = plus hauts et plus bas pivots récents, fusionnés s'ils sont proches."""
    window = candles[-lookback:]
    raw: List[float] = []
    for i in range(pivot, len(window) - pivot):
        hi = window[i].high
        lo = window[i].low
        neigh = window[i - pivot:i] + window[i + 1:i + 1 + pivot]
        if all(hi >= n.high for n in neigh):
            raw.append(hi)
        if all(lo <= n.low for n in neigh):
            raw.append(lo)
    raw.sort()
    levels: List[List[float]] = []
    for lv in raw:
        if levels and lv - levels[-1][-1] <= merge_dist:
            levels[-1].append(lv)
        else:
            levels.append([lv])
    return [sum(g) / len(g) for g in levels]


@dataclass
class Settings:
    ema_small: int = 50  # « petite tendance »
    ema_big: int = 200  # « grande tendance »
    atr_period: int = 14
    atr_long_period: int = 100
    snr_lookback: int = 120
    snr_pivot: int = 3
    snr_merge_atr: float = 0.5  # fusion des niveaux à moins de 0,5 ATR
    touch_atr: float = 0.15  # « toucher » un niveau = à moins de 0,15 ATR
    flat_ratio: float = 0.6  # ATR court < 0,6 x ATR long => marché plat
    wild_range_atr: float = 3.0  # bougie > 3 ATR => marché qui fluctue trop
    min_history: int = 220

    @classmethod
    def profile(cls, name: str = "rapide") -> "Settings":
        """« complet » : réglages d'origine (EMA 200, 220 bougies, environ 2 h d'attente au départ).
        « rapide » : démarre avec les ~95 bougies que Pocket Option envoie tout de suite.
        La grande tendance (EMA 80) réagit plus vite, donc elle est un peu moins fiable."""
        if name == "complet":
            return cls()
        if name == "rapide":
            return cls(ema_small=50, ema_big=80, atr_long_period=60, snr_lookback=80, min_history=90)
        raise ValueError(f"profil inconnu : {name} (rapide ou complet)")


@dataclass
class Context:
    atr: float
    trend_small: int
    trend_big: int
    levels: List[float] = field(default_factory=list)
    flat: bool = False
    wild: bool = False
    touch_tol: float = 0.0

    @property
    def trend(self) -> int:
        """Tendance confirmée : grande et petite dans le même sens, sinon 0."""
        return self.trend_small if self.trend_small == self.trend_big else 0

    def nearest_level(self, price: float) -> float | None:
        if not self.levels:
            return None
        return min(self.levels, key=lambda lv: abs(lv - price))


def build_context(candles: Sequence[Candle], s: Settings) -> Context:
    a = atr(candles, s.atr_period)
    a_long = atr(candles, s.atr_long_period)
    closes = [c.close for c in candles]
    # Les niveaux sont calculés sans les 4 dernières bougies (celles du pattern).
    levels = snr_levels(candles[:-4], s.snr_lookback, s.snr_pivot, s.snr_merge_atr * a)
    return Context(
        atr=a,
        trend_small=trend_of(closes, s.ema_small),
        trend_big=trend_of(closes, s.ema_big),
        levels=levels,
        flat=a_long > 0 and a < s.flat_ratio * a_long,
        wild=a > 0 and candles[-1].range > s.wild_range_atr * a,
        touch_tol=s.touch_atr * a,
    )
