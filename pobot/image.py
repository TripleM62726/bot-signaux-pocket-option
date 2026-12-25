"""Image du signal : bandeau BUY (vert) ou SELL (rouge), graphique des dernières bougies,
niveau SNR, flèche sur la bougie d'entrée."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional, Sequence

from PIL import Image, ImageDraw, ImageFont

from .candles import Candle

W, H = 1000, 620
BG = (17, 20, 28)
GRID = (40, 45, 58)
TEXT = (230, 233, 240)
MUTED = (150, 156, 170)
GREEN = (22, 199, 132)
RED = (234, 57, 67)
LEVEL = (240, 185, 11)


def _font(size: int, bold: bool = False):
    names = ["DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf"] if bold else ["DejaVuSans.ttf", "arial.ttf", "Arial.ttf"]
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render_signal(candles: Sequence[Candle], direction: str, asset: str, timeframe_s: int,
                  setups: Sequence[str], level: Optional[float] = None, n_show: int = 40,
                  winrate: Optional[float] = None, trades: Optional[int] = None,
                  timing: Optional[tuple] = None,
                  path: str = "signal.png") -> str:
    buy = direction == "CALL"
    accent = GREEN if buy else RED
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # Bandeau : sens + actif à gauche, pastille de réussite à droite
    d.rectangle([0, 0, W, 100], fill=accent)
    arrow = "▲" if buy else "▼"
    d.text((28, 8), f"{arrow}  {'BUY / CALL' if buy else 'SELL / PUT'}", font=_font(44, True), fill=(255, 255, 255))
    tf = f"{timeframe_s // 60} min" if timeframe_s >= 60 else f"{timeframe_s} s"
    d.text((32, 66), f"{asset.replace('_otc', ' OTC')}   ·   Bougies {tf}   ·   Expiration {tf}",
           font=_font(21, True), fill=(255, 255, 255))
    bx0, bx1 = W - 250, W - 24
    d.rounded_rectangle([bx0, 14, bx1, 86], radius=14, fill=(255, 255, 255))
    d.text((bx0 + 18, 50), f"{winrate:.0%}" if winrate is not None else "–", font=_font(40, True), fill=accent, anchor="lm")
    d.text((bx0 + 122, 38), "Réussite", font=_font(17, True), fill=BG, anchor="lm")
    d.text((bx0 + 122, 62), f"{trades} trades" if trades else "pas de stats", font=_font(15), fill=BG, anchor="lm")

    # Graphique
    cs = list(candles[-n_show:])
    left, right, top, bottom = 60, W - 150, 125, H - 90
    hi = max(c.high for c in cs)
    lo = min(c.low for c in cs)
    if level is not None:
        hi, lo = max(hi, level), min(lo, level)
    pad = (hi - lo) * 0.08 or 1e-6
    hi, lo = hi + pad, lo - pad

    def y(p: float) -> float:
        return top + (hi - p) / (hi - lo) * (bottom - top)

    for k in range(5):
        yy = top + k * (bottom - top) / 4
        d.line([left, yy, right + 120, yy], fill=GRID, width=1)
        d.text((W - 10, yy), f"{hi - k * (hi - lo) / 4:.5f}", font=_font(14), fill=MUTED, anchor="rm")

    step = (right - left) / len(cs)
    bw = max(3, step * 0.6)
    for i, c in enumerate(cs):
        x = left + step * (i + 0.5)
        col = GREEN if c.close >= c.open else RED
        d.line([x, y(c.high), x, y(c.low)], fill=col, width=2)
        y1, y2 = sorted((y(c.open), y(c.close)))
        d.rectangle([x - bw / 2, y1, x + bw / 2, max(y2, y1 + 1)], fill=col)
    # Repère de la bougie signal
    xs = left + step * (len(cs) - 0.5)
    d.rectangle([xs - step / 2, top, xs + step / 2, bottom], outline=MUTED, width=1)

    if level is not None:
        yl = y(level)
        x = left
        while x < right + 40:
            d.line([x, yl, min(x + 10, right + 40), yl], fill=LEVEL, width=2)
            x += 18
        d.text((left + 4, yl - 20), "SNR", font=_font(15, True), fill=LEVEL)

    # Flèche d'entrée sur la prochaine bougie
    xa = right + 60
    last = cs[-1].close
    ya = y(last)
    size = 38
    if buy:
        pts = [(xa, ya - size), (xa - size * 0.8, ya + size * 0.3), (xa + size * 0.8, ya + size * 0.3)]
    else:
        pts = [(xa, ya + size), (xa - size * 0.8, ya - size * 0.3), (xa + size * 0.8, ya - size * 0.3)]
    d.polygon(pts, fill=accent)
    d.line([xs + step / 2, ya, xa - size, ya], fill=accent, width=2)

    # Pied
    start, deadline, expiry = timing or (cs[-1].ts + timeframe_s, cs[-1].ts + timeframe_s + 10, cs[-1].ts + 2 * timeframe_s)
    def loc(t, f="%H:%M"):
        try:
            return datetime.fromtimestamp(t).astimezone().strftime(f)
        except (OSError, OverflowError, ValueError):  # Windows : dates très anciennes
            return datetime.utcfromtimestamp(t).strftime(f)
    d.text((28, H - 70), f"ENTRÉE : bougie de {loc(start)}  ·  entrer avant {loc(deadline, '%H:%M:%S')}  ·  fin {loc(expiry)}"
           f"   ·   {', '.join(setups[:3])}{f' +{len(setups) - 3}' if len(setups) > 3 else ''}", font=_font(19, True), fill=TEXT)
    d.text((28, H - 38), "Mise conseillée : 1–2 % du capital  ·  Stop du jour à −10 %  ·  Pas de trade pendant les news",
           font=_font(16), fill=MUTED)
    img.save(path)
    return path
