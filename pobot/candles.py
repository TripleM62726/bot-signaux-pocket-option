"""Bougie OHLC et mesures de base (corps, mèches, couleur, doji, marteau)."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, List


@dataclass(frozen=True)
class Candle:
    ts: int  # début de la bougie, en secondes Unix (UTC)
    open: float
    high: float
    low: float
    close: float

    @property
    def body(self) -> float:
        return abs(self.close - self.open)

    @property
    def range(self) -> float:
        return self.high - self.low

    @property
    def top(self) -> float:
        return max(self.open, self.close)

    @property
    def bottom(self) -> float:
        return min(self.open, self.close)

    @property
    def upper_wick(self) -> float:
        return self.high - self.top

    @property
    def lower_wick(self) -> float:
        return self.bottom - self.low

    @property
    def mid(self) -> float:
        return (self.open + self.close) / 2

    @property
    def green(self) -> bool:
        return self.close > self.open

    @property
    def red(self) -> bool:
        return self.close < self.open

    @property
    def color(self) -> str:
        return "G" if self.green else "R" if self.red else "D"


DOJI_BODY_RATIO = 0.10  # corps <= 10 % de la plage


def is_doji(c: Candle) -> bool:
    return c.range == 0 or c.body <= DOJI_BODY_RATIO * c.range


def is_hammer(c: Candle) -> bool:
    """Marteau ou marteau inversé : une mèche >= 2x le corps, l'autre petite."""
    if c.range == 0 or is_doji(c):
        return False
    long_low = c.lower_wick >= 2 * c.body and c.upper_wick <= c.body
    long_up = c.upper_wick >= 2 * c.body and c.lower_wick <= c.body
    return long_low or long_up


def engulfs_body(big: Candle, small: Candle) -> bool:
    """Le corps de `big` couvre entièrement le corps de `small`."""
    return big.top >= small.top and big.bottom <= small.bottom and big.body > small.body


def approx(a: float, b: float, tol: float = 0.25) -> bool:
    m = max(abs(a), abs(b))
    return m == 0 or abs(a - b) <= tol * m


def load_csv(path: str) -> List[Candle]:
    """CSV avec colonnes timestamp,open,high,low,close (timestamp en secondes Unix ou ISO 8601)."""
    out: List[Candle] = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            raw = row.get("timestamp") or row.get("time") or row.get("ts")
            try:
                ts = int(float(raw))
            except ValueError:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                ts = int(dt.timestamp())
            out.append(Candle(ts, float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])))
    out.sort(key=lambda c: c.ts)
    return out


def save_csv(path: str, candles: Iterable[Candle]) -> None:
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "open", "high", "low", "close"])
        for c in candles:
            w.writerow([c.ts, c.open, c.high, c.low, c.close])
