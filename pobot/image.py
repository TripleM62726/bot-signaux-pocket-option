"""Image du signal, pensée pour un écran de téléphone : sens et paire en grand, dernières bougies avec la
zone d'entrée, puis les seuls chiffres utiles (limite d'entrée, fin du trade, gain, réussite)."""
from __future__ import annotations

import os
from datetime import datetime
from functools import lru_cache
from typing import Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

from .candles import Candle

W, H = 1080, 1080
SS = 2  # dessin en double taille puis réduction : bords lisses
BG = (18, 20, 29)
CARD = (30, 33, 46)
GRID = (38, 42, 57)
TEXT = (240, 242, 248)
MUTED = (148, 154, 174)
GREEN = (38, 208, 142)
RED = (236, 64, 84)
LEVEL = (245, 193, 66)
HEAD_H = 270


@lru_cache(maxsize=None)
def _font(size: int, bold: bool = False):
    size *= SS
    own = os.path.join(os.path.dirname(__file__), "fonts", f"Manrope-{800 if bold else 600}.ttf")
    names = [own] + (["DejaVuSans-Bold.ttf", "arialbd.ttf"] if bold else ["DejaVuSans.ttf", "arial.ttf"])
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


class _Pen:
    """Petites aides de dessin en coordonnées de l'image finale."""

    def __init__(self, img: Image.Image) -> None:
        self.d = ImageDraw.Draw(img)

    def box(self, x0, y0, x1, y1, fill, r=0):
        xy = [x0 * SS, y0 * SS, x1 * SS - 1, y1 * SS - 1]
        self.d.rounded_rectangle(xy, radius=r * SS, fill=fill) if r else self.d.rectangle(xy, fill=fill)

    def line(self, x0, y0, x1, y1, fill, w=2):
        self.d.line([x0 * SS, y0 * SS, x1 * SS, y1 * SS], fill=fill, width=round(w * SS))

    def dash(self, x0, x1, y, fill, w=3, on=14, off=10):
        while x0 < x1:
            self.line(x0, y, min(x0 + on, x1), y, fill, w)
            x0 += on + off

    def text(self, x, y, s, size, fill, bold=True, anchor="ls", max_w=None):
        while max_w and size > 20 and self.width(s, size, bold) > max_w:
            size -= 2
        self.d.text((x * SS, y * SS), s, font=_font(size, bold), fill=fill, anchor=anchor)

    def width(self, s, size, bold=True) -> float:
        return _font(size, bold).getlength(s) / SS

    def arrow(self, cx, cy, size, up, fill):
        """Flèche pleine (pointe + tige) centrée sur (cx, cy)."""
        k = -1 if up else 1
        pts = [(0, k * 0.5), (-0.46, 0), (-0.17, 0), (-0.17, -k * 0.5), (0.17, -k * 0.5), (0.17, 0), (0.46, 0)]
        self.d.polygon([((cx + px * size) * SS, (cy + py * size) * SS) for px, py in pts], fill=fill)


def pair_name(asset: str) -> str:
    """EURUSD_otc -> EUR/USD"""
    n = asset.replace("_otc", "")
    return f"{n[:3]}/{n[3:]}" if len(n) == 6 and n.isalpha() else n


def _mix(a, b, k):
    return tuple(round(x * k + y * (1 - k)) for x, y in zip(a, b))


def _clock(t: int, seconds: bool = False) -> str:
    f = "%H:%M:%S" if seconds else "%H:%M"
    try:
        return datetime.fromtimestamp(t).astimezone().strftime(f)
    except (OSError, OverflowError, ValueError):  # Windows : dates très anciennes
        return datetime.utcfromtimestamp(t).strftime(f)


def render_signal(candles: Sequence[Candle], direction: str, asset: str, timeframe_s: int,
                  setups: Sequence[str], level: Optional[float] = None, n_show: int = 30,
                  winrate: Optional[float] = None, trades: Optional[int] = None,
                  timing: Optional[tuple] = None, payout: Optional[int] = None,
                  path: str = "signal.png",
                  zone: Optional[Tuple[float, float]] = None) -> str:
    buy = direction == "CALL"
    accent = GREEN if buy else RED
    ink = (5, 40, 28) if buy else (255, 255, 255)
    img = Image.new("RGB", (W * SS, H * SS), BG)
    p = _Pen(img)

    # En-tête : le sens, puis la paire
    p.box(0, 0, W, HEAD_H, accent)
    p.box(48, 55, 208, 215, ink, r=80)
    p.arrow(128, 135, 96, buy, accent)
    p.text(244, 154, "BUY" if buy else "SELL", 124, ink)
    p.text(248, 212, "Le prix doit monter" if buy else "Le prix doit descendre", 32, ink, bold=False)
    tf = f"{timeframe_s // 60} min" if timeframe_s >= 60 else f"{timeframe_s} s"
    p.text(W - 48, 140, pair_name(asset), 66, ink, anchor="rs")
    p.text(W - 48, 212, f"{'OTC · ' if asset.endswith('_otc') else ''}{tf}", 32, ink, bold=False, anchor="rs")

    # Graphique
    cs = list(candles[-n_show:])
    left, right, top, bottom = 48, W - 270, HEAD_H + 50, H - 246
    slot = (right + 6, W - 144)  # bougie d'entrée, pas encore formée
    hi, lo = max(c.high for c in cs), min(c.low for c in cs)
    if level is not None:
        hi, lo = max(hi, level), min(lo, level)
    if zone is not None:
        hi, lo = max(hi, zone[1]), min(lo, zone[0])
    pad = (hi - lo) * 0.06 or 1e-6
    hi, lo = hi + pad, lo - pad

    def y(price: float) -> float:
        return top + (hi - price) / (hi - lo) * (bottom - top)

    digits = 3 if hi > 20 else 5
    for k in range(4):
        yy = top + k * (bottom - top) / 3
        p.line(left, yy, W - 144, yy, GRID, 2)
        p.text(W - 32, yy, f"{hi - k * (hi - lo) / 3:.{digits}f}", 24, MUTED, bold=False, anchor="rm")
    if zone is not None:  # zone de correction (ICT-SMC), derrière les bougies
        z1, z0 = y(zone[1]), y(zone[0])
        p.box(left, z1, right, max(z0, z1 + 4), _mix(LEVEL, BG, 0.3))
    p.box(slot[0], top, slot[1], bottom, _mix(accent, BG, 0.22), r=14)

    if level is not None:
        yl = y(level)
        p.dash(left, slot[1], yl, LEVEL)

    step = (right - left) / len(cs)
    bw = step * 0.64
    for i, c in enumerate(cs):
        x = left + step * (i + 0.5)
        col = GREEN if c.close >= c.open else RED
        if i < len(cs) - 5:  # les bougies récentes, celles qui font le signal, ressortent
            col = _mix(col, BG, 0.62)
        p.line(x, y(c.high), x, y(c.low), col, 3)
        y1, y2 = sorted((y(c.open), y(c.close)))
        p.box(x - bw / 2, y1, x + bw / 2, max(y2, y1 + 3), col, r=3 if y2 - y1 > 8 else 0)

    if level is not None:  # prix du niveau sur l'axe ; légende en bas de l'image
        p.box(W - 138, yl - 20, W - 20, yl + 20, LEVEL, r=8)
        p.text(W - 32, yl, f"{level:.{digits}f}", 24, (52, 38, 4), anchor="rm")
        lw = p.width("Support / résistance", 24, bold=False)
        p.text(W - 48, H - 28, "Support / résistance", 24, MUTED, bold=False, anchor="rs")
        p.dash(W - 48 - lw - 62, W - 48 - lw - 14, H - 36, LEVEL)

    elif zone is not None:
        lw = p.width("Zone de correction", 24, bold=False)
        p.text(W - 48, H - 28, "Zone de correction", 24, MUTED, bold=False, anchor="rs")
        p.box(W - 48 - lw - 50, H - 48, W - 48 - lw - 14, H - 26, _mix(LEVEL, BG, 0.3), r=4)

    # Flèche dans la zone d'entrée, au niveau du dernier prix
    ye = min(max(y(cs[-1].close), top + 60), bottom - 60)
    p.arrow((slot[0] + slot[1]) / 2, ye, 92, buy, accent)

    # Chiffres utiles
    _, deadline, expiry = timing or (0, cs[-1].ts + timeframe_s + 10, cs[-1].ts + 2 * timeframe_s)
    tiles = [("Entre avant", _clock(deadline, True), accent), ("Fin du trade", _clock(expiry), TEXT)]
    if payout:
        tiles.append(("Gain", f"{payout} %", TEXT))
    if winrate is not None:
        tiles.append(("Réussite", f"{100 * winrate:.1f}".replace(".", ",") + " %", TEXT))
    gap, x0, y0 = 16, 48, H - 206
    weights = [1.35] + [1.0] * (len(tiles) - 1)
    unit = (W - 96 - gap * (len(tiles) - 1)) / sum(weights)
    for (label, value, col), k in zip(tiles, weights):
        w = unit * k
        p.box(x0, y0, x0 + w, y0 + 130, CARD, r=20)
        p.text(x0 + 24, y0 + 46, label, 26, MUTED, bold=False, max_w=w - 40)
        p.text(x0 + 24, y0 + 102, value, 48, col, max_w=w - 40)
        x0 += w + gap
    p.text(48, H - 28, "Setup " + " · ".join(setups[:4]) + (f" +{len(setups) - 4}" if len(setups) > 4 else ""),
           24, MUTED, bold=False)
    img.reduce(SS).save(path, compress_level=6)
    return path
