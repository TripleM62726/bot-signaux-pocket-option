"""Détecteurs des setups décrits dans Ultimate_Guide.pdf (UG) et Roodensly 3.pdf (R).

Chaque détecteur regarde les dernières bougies CLÔTURÉES (cs[-1] = bougie signal) et renvoie
"CALL", "PUT" ou None. Le trade s'ouvre à la clôture de cs[-1] et expire 1 bougie plus tard.

Les interprétations des passages ambigus des documents sont signalées par « Interprétation ».
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

from .candles import Candle, approx, engulfs_body, is_doji
from .context import Context

CALL, PUT = "CALL", "PUT"
Detector = Callable[[Sequence[Candle], Context], Optional[str]]


@dataclass(frozen=True)
class Setup:
    id: str
    source: str
    description: str
    detect: Detector
    lookback: int  # nombre de bougies qui forment le pattern
    allow_doji: bool = False


def colors(cs: Sequence[Candle]) -> str:
    return "".join(c.color for c in cs)


def touches(c: Candle, level: float, tol: float) -> bool:
    return c.low - tol <= level <= c.high + tol


# ---------------------------------------------------------------- Ultimate Guide
def ug2(cs, ctx):
    """1 rouge + 2 vertes ; ligne au plus haut de ces 3 bougies ; une verte casse la ligne -> CALL.
    Interprétation : la ligne est le plus haut des 3 bougies (la figure n'est pas cotée)."""
    a, b, c, d = cs[-4:]
    if colors([a, b, c]) == "RGG" and d.green and ctx.trend >= 0:
        line = max(a.high, b.high, c.high)
        if d.close > line and d.open <= line:
            return CALL
    return None


def ug3(cs, ctx):
    """>= 4 vertes, puis 1 rouge, puis une verte qui casse le haut de la rouge. Tendance seulement."""
    run, red, d = cs[-6:-2], cs[-2], cs[-1]
    if ctx.trend == 1 and all(c.green for c in run) and red.red and d.green and d.close > red.high:
        return CALL
    return None


def ug4(cs, ctx):
    """>= 4 rouges, puis 1 verte, puis une rouge qui casse le bas de la verte."""
    run, grn, d = cs[-6:-2], cs[-2], cs[-1]
    if ctx.trend == -1 and all(c.red for c in run) and grn.green and d.red and d.close < grn.low:
        return PUT
    return None


def ug5(cs, ctx):
    """3 vertes, 3 rouges, puis une verte qui englobe entièrement les 3 rouges."""
    g, r, d = cs[-7:-4], cs[-4:-1], cs[-1]
    if colors(g) == "GGG" and colors(r) == "RRR" and d.green:
        if d.close >= max(c.top for c in r) and d.open <= min(c.bottom for c in r):
            return CALL
    return None


def ug6(cs, ctx):
    """2 paires identiques R-V R-V, puis 2 rouges, puis une verte de confirmation."""
    return CALL if colors(cs[-7:]) == "RGRGRRG" else None


def ug7(cs, ctx):
    """2 paires V-R V-R, puis 2 vertes, puis une rouge de confirmation."""
    return PUT if colors(cs[-7:]) == "GRGRGGR" else None


def ug8(cs, ctx):
    """Fausse cassure du support : une rouge clôture sous le support, une bougie de retournement,
    puis une verte de confirmation qui clôture au-dessus du support."""
    brk, rev, conf = cs[-3:]
    lv = ctx.nearest_level(brk.close)
    if lv is None:
        return None
    if brk.red and brk.close < lv <= brk.open + ctx.touch_tol and rev.close >= rev.open and conf.green and conf.close > lv:
        return CALL
    return None


def ug9(cs, ctx):
    """Fausse cassure de la résistance : miroir de UG8."""
    brk, rev, conf = cs[-3:]
    lv = ctx.nearest_level(brk.close)
    if lv is None:
        return None
    if brk.green and brk.close > lv >= brk.open - ctx.touch_tol and rev.close <= rev.open and conf.red and conf.close < lv:
        return PUT
    return None


# ---------------------------------------------------------------- Roodensly 3
def r1(cs, ctx):
    """Marché haussier ; B1 rouge touche le SNR et clôture dessous ; B2 casse le SNR et clôture au-dessus."""
    b1, b2 = cs[-2:]
    lv = ctx.nearest_level(b1.close)
    if lv is not None and ctx.trend == 1 and b1.red and touches(b1, lv, ctx.touch_tol) and b1.close < lv and b2.close > lv:
        return CALL
    return None


def r2(cs, ctx):
    b1, b2 = cs[-2:]
    lv = ctx.nearest_level(b1.close)
    if lv is not None and ctx.trend == -1 and b1.green and touches(b1, lv, ctx.touch_tol) and b1.close > lv and b2.close < lv:
        return PUT
    return None


def _exhaustion(cs, color):
    four = cs[-4:]
    if colors(four) != color * 4:
        return False
    return approx(four[0].body + four[1].body + four[2].body, four[3].body, 0.25)


def r3(cs, ctx):
    """4 rouges ; taille(B1+B2+B3) = taille(B4)."""
    return CALL if _exhaustion(cs, "R") else None


def r4(cs, ctx):
    return PUT if _exhaustion(cs, "G") else None


def r5(cs, ctx):
    """Marché baissier ; B1 doji touche le SNR et clôture au-dessus."""
    d = cs[-1]
    lv = ctx.nearest_level(d.close)
    if lv is not None and ctx.trend_small == -1 and is_doji(d) and touches(d, lv, ctx.touch_tol) and d.close > lv:
        return CALL
    return None


def r6(cs, ctx):
    d = cs[-1]
    lv = ctx.nearest_level(d.close)
    if lv is not None and ctx.trend_small == 1 and is_doji(d) and touches(d, lv, ctx.touch_tol) and d.close < lv:
        return PUT
    return None


def r7(cs, ctx):
    """Marché haussier ; B1 casse le SNR ; B2 se forme ; une rouge englobe B2, touche le SNR et clôture au-dessus."""
    b1, b2, b3 = cs[-3:]
    lv = ctx.nearest_level(b1.open)
    if lv is None or ctx.trend != 1:
        return None
    if b1.open < lv < b1.close and b3.red and engulfs_body(b3, b2) and b3.low <= lv + ctx.touch_tol and b3.close > lv:
        return CALL
    return None


def r8(cs, ctx):
    b1, b2, b3 = cs[-3:]
    lv = ctx.nearest_level(b1.open)
    if lv is None or ctx.trend != -1:
        return None
    if b1.close < lv < b1.open and b3.green and engulfs_body(b3, b2) and b3.high >= lv - ctx.touch_tol and b3.close < lv:
        return PUT
    return None


def r9(cs, ctx):
    """2 vertes forment la boîte ; B2 les avale entièrement et clôture plus bas -> CALL (tel qu'écrit)."""
    a, b, c = cs[-3:]
    if a.green and b.green and c.red and c.top >= max(a.top, b.top) and c.bottom <= min(a.bottom, b.bottom):
        return CALL
    return None


def r10(cs, ctx):
    """2 rouges forment la boîte ; B2 les avale et clôture plus haut -> PUT.
    Interprétation : le texte du document recopie celui du 9, la figure montre ce miroir."""
    a, b, c = cs[-3:]
    if a.red and b.red and c.green and c.top >= max(a.top, b.top) and c.bottom <= min(a.bottom, b.bottom):
        return PUT
    return None


def _spinning(c: Candle, ref: Candle) -> bool:
    return c.body <= 0.5 * ref.body and c.upper_wick > 0 and c.lower_wick > 0


def r11(cs, ctx):
    """B1 normale, B2 petite à mèches, B3 clôture au-dessus de B1, B4 petite rouge touche le haut de B1 et clôture au-dessus."""
    b1, b2, b3, b4 = cs[-4:]
    if is_doji(b1) or not _spinning(b2, b1):
        return None
    if b3.close > b1.high and b4.red and b4.body < b3.body and b4.low <= b1.high + ctx.touch_tol and b4.close > b1.high:
        return CALL
    return None


def r12(cs, ctx):
    b1, b2, b3, b4 = cs[-4:]
    if is_doji(b1) or not _spinning(b2, b1):
        return None
    if b3.close < b1.low and b4.green and b4.body < b3.body and b4.high >= b1.low - ctx.touch_tol and b4.close < b1.low:
        return PUT
    return None


def r13(cs, ctx):
    """Marché haussier ; B1 casse le SNR et clôture au-dessus ; B2 clôture aussi au-dessus."""
    b1, b2 = cs[-2:]
    lv = ctx.nearest_level(b1.open)
    if lv is not None and ctx.trend == 1 and b1.open < lv < b1.close and b2.close > lv and b2.low > lv - ctx.touch_tol:
        return CALL
    return None


def r14(cs, ctx):
    b1, b2 = cs[-2:]
    lv = ctx.nearest_level(b1.open)
    if lv is not None and ctx.trend == -1 and b1.close < lv < b1.open and b2.close < lv and b2.high < lv + ctx.touch_tol:
        return PUT
    return None


def _box(cs, ctx):
    """Boîte de 2 ou 3 bougies serrées (hauteur <= 1,5 ATR) avant la bougie signal."""
    for n in (3, 2):
        box = cs[-1 - n:-1]
        hi, lo = max(c.high for c in box), min(c.low for c in box)
        if hi - lo <= 1.5 * ctx.atr:
            return hi, lo
    return None


def r15(cs, ctx):
    """Boîte de 2-3 bougies ; B2 casse le bas de la boîte et clôture dessous -> CALL (fausse cassure)."""
    box = _box(cs, ctx)
    if box and cs[-1].red and cs[-1].close < box[1]:
        return CALL
    return None


def r16(cs, ctx):
    box = _box(cs, ctx)
    if box and cs[-1].green and cs[-1].close > box[0]:
        return PUT
    return None


def _decreasing(three: Sequence[Candle]) -> bool:
    b1, b2, b3 = (c.body for c in three)
    return b1 > 0 and 0.4 <= b2 / b1 <= 0.8 and 0.2 <= b3 / b1 <= 0.6 and b3 < b2


def r17(cs, ctx):
    """Marché baissier ; 3 rouges de taille décroissante (100/60/40 %) ; une verte avale B3."""
    three, d = cs[-4:-1], cs[-1]
    if ctx.trend_small == -1 and colors(three) == "RRR" and _decreasing(three) and d.green and engulfs_body(d, three[-1]):
        return CALL
    return None


def r18(cs, ctx):
    three, d = cs[-4:-1], cs[-1]
    if ctx.trend_small == 1 and colors(three) == "GGG" and _decreasing(three) and d.red and engulfs_body(d, three[-1]):
        return PUT
    return None


def r19(cs, ctx):
    """Marché haussier ; après une verte, rouge B1, puis verte B2 qui ne casse pas B1 et clôture sous l'ouverture de B1."""
    g, b1, b2 = cs[-3:]
    if ctx.trend == 1 and g.green and b1.red and b2.green and b2.high <= b1.high and b2.close < b1.open:
        return CALL
    return None


def r20(cs, ctx):
    r, b1, b2 = cs[-3:]
    if ctx.trend == -1 and r.red and b1.green and b2.red and b2.low >= b1.low and b2.close > b1.open:
        return PUT
    return None


def r21(cs, ctx):
    """B1 verte normale ; B2 rouge casse la mèche basse de B1 et clôture à ~50 % dans le corps de B1."""
    b1, b2 = cs[-2:]
    if b1.green and not is_doji(b1) and b2.red and b2.low < b1.low and abs(b2.close - b1.mid) <= 0.2 * b1.body:
        return CALL
    return None


def r22(cs, ctx):
    b1, b2 = cs[-2:]
    if b1.red and not is_doji(b1) and b2.green and b2.high > b1.high and abs(b2.close - b1.mid) <= 0.2 * b1.body:
        return PUT
    return None


def r23(cs, ctx):
    """Marché haussier ; 3 vertes ; une rouge B4 englobe les 3 (B4 = B1+B2+B3) -> CALL (tel qu'écrit)."""
    three, d = cs[-4:-1], cs[-1]
    if ctx.trend_small == 1 and colors(three) == "GGG" and d.red:
        if d.top >= three[-1].top and d.bottom <= three[0].bottom and approx(sum(c.body for c in three), d.body, 0.3):
            return CALL
    return None


def r24(cs, ctx):
    three, d = cs[-4:-1], cs[-1]
    if ctx.trend_small == -1 and colors(three) == "RRR" and d.green:
        if d.top >= three[0].top and d.bottom <= three[-1].bottom and approx(sum(c.body for c in three), d.body, 0.3):
            return PUT
    return None


def r25(cs, ctx):
    """B2 verte englobe totalement B1 rouge ; ligne à l'ouverture de B1 ; B3 rouge ne casse pas la ligne."""
    b1, b2, b3 = cs[-3:]
    if b1.red and b2.green and b2.high >= b1.high and b2.low <= b1.low and engulfs_body(b2, b1) and b3.red and b3.close > b1.open:
        return CALL
    return None


def r26(cs, ctx):
    b1, b2, b3 = cs[-3:]
    if b1.green and b2.red and b2.high >= b1.high and b2.low <= b1.low and engulfs_body(b2, b1) and b3.green and b3.close < b1.open:
        return PUT
    return None


def r27(cs, ctx):
    """B1 verte saine ; 3 rouges restent dans la boîte de B1 sans casser son bas ; la suivante englobe tout et clôture au-dessus de B1."""
    b1, inside, d = cs[-5], cs[-4:-1], cs[-1]
    if b1.green and not is_doji(b1) and colors(inside) == "RRR" and all(c.low >= b1.open - ctx.touch_tol and c.high <= b1.high for c in inside):
        if d.green and d.close > b1.high and d.open <= min(c.bottom for c in inside):
            return CALL
    return None


def r28(cs, ctx):
    b1, inside, d = cs[-5], cs[-4:-1], cs[-1]
    if b1.red and not is_doji(b1) and colors(inside) == "GGG" and all(c.high <= b1.open + ctx.touch_tol and c.low >= b1.low for c in inside):
        if d.red and d.close < b1.low and d.open >= max(c.top for c in inside):
            return PUT
    return None


def r29(cs, ctx):
    """B1 et B3 rouges, B2 verte ; la clôture de B3 = l'ouverture de B1."""
    b1, b2, b3 = cs[-3:]
    if colors(cs[-3:]) == "RGR" and abs(b3.close - b1.open) <= ctx.touch_tol:
        return CALL
    return None


def r30(cs, ctx):
    b1, b2, b3 = cs[-3:]
    if colors(cs[-3:]) == "GRG" and abs(b3.close - b1.open) <= ctx.touch_tol:
        return PUT
    return None


BULL_SEQ = ("GGGRG", "GRRG", "RGRG", "GGRG")
BEAR_SEQ = ("RRRGR", "RGGR", "GRGR", "RRGR")


def seq_bull(cs, ctx):
    """Séquences haussières de la dernière page : GRRG / RGRG / GGRG / GGGRG."""
    tail = colors(cs[-5:])
    return CALL if any(tail.endswith(s) for s in BULL_SEQ) else None


def seq_bear(cs, ctx):
    """Séquences baissières : RGGR / GRGR / RRGR / RRRGR."""
    tail = colors(cs[-5:])
    return PUT if any(tail.endswith(s) for s in BEAR_SEQ) else None


SETUPS: List[Setup] = [
    Setup("UG2", "Ultimate Guide", "Cassure haussière après 1 rouge + 2 vertes", ug2, 4),
    Setup("UG3", "Ultimate Guide", "4 vertes, 1 rouge, cassure haussière", ug3, 6),
    Setup("UG4", "Ultimate Guide", "4 rouges, 1 verte, cassure baissière", ug4, 6),
    Setup("UG5", "Ultimate Guide", "Verte qui englobe 3 rouges", ug5, 7),
    Setup("UG6", "Ultimate Guide", "RGRG + RR + verte de confirmation", ug6, 7),
    Setup("UG7", "Ultimate Guide", "GRGR + GG + rouge de confirmation", ug7, 7),
    Setup("UG8", "Ultimate Guide", "Fausse cassure du support", ug8, 3),
    Setup("UG9", "Ultimate Guide", "Fausse cassure de la résistance", ug9, 3),
    Setup("R1", "Roodensly", "Cassure SNR haussière", r1, 2),
    Setup("R2", "Roodensly", "Cassure SNR baissière", r2, 2),
    Setup("R3", "Roodensly", "4 rouges, B1+B2+B3 = B4", r3, 4),
    Setup("R4", "Roodensly", "4 vertes, B1+B2+B3 = B4", r4, 4),
    Setup("R5", "Roodensly", "Doji sur SNR, clôture au-dessus", r5, 1, allow_doji=True),
    Setup("R6", "Roodensly", "Doji sur SNR, clôture dessous", r6, 1, allow_doji=True),
    Setup("R7", "Roodensly", "Retest haussier du SNR", r7, 3),
    Setup("R8", "Roodensly", "Retest baissier du SNR", r8, 3),
    Setup("R9", "Roodensly", "Boîte de 2 vertes avalée", r9, 3),
    Setup("R10", "Roodensly", "Boîte de 2 rouges avalée", r10, 3),
    Setup("R11", "Roodensly", "Toupie puis retest du haut de B1", r11, 4),
    Setup("R12", "Roodensly", "Toupie puis retest du bas de B1", r12, 4),
    Setup("R13", "Roodensly", "Cassure SNR + clôture au-dessus", r13, 2),
    Setup("R14", "Roodensly", "Cassure SNR + clôture dessous", r14, 2),
    Setup("R15", "Roodensly", "Fausse cassure du bas de boîte", r15, 4),
    Setup("R16", "Roodensly", "Fausse cassure du haut de boîte", r16, 4),
    Setup("R17", "Roodensly", "3 rouges décroissantes avalées", r17, 4),
    Setup("R18", "Roodensly", "3 vertes décroissantes avalées", r18, 4),
    Setup("R19", "Roodensly", "Continuation haussière", r19, 3),
    Setup("R20", "Roodensly", "Continuation baissière", r20, 3),
    Setup("R21", "Roodensly", "Rejet à 50 % d'une verte", r21, 2),
    Setup("R22", "Roodensly", "Rejet à 50 % d'une rouge", r22, 2),
    Setup("R23", "Roodensly", "Rouge qui englobe 3 vertes", r23, 4),
    Setup("R24", "Roodensly", "Verte qui englobe 3 rouges", r24, 4),
    Setup("R25", "Roodensly", "Englobante haussière + pullback", r25, 3),
    Setup("R26", "Roodensly", "Englobante baissière + pullback", r26, 3),
    Setup("R27", "Roodensly", "Boîte haussière avalée", r27, 5),
    Setup("R28", "Roodensly", "Boîte baissière avalée", r28, 5),
    Setup("R29", "Roodensly", "R-G-R, clôture = ouverture de B1", r29, 3),
    Setup("R30", "Roodensly", "G-R-G, clôture = ouverture de B1", r30, 3),
    Setup("SEQ_BULL", "Roodensly", "Séquence GRRG / RGRG / GGRG / GGGRG", seq_bull, 5),
    Setup("SEQ_BEAR", "Roodensly", "Séquence RGGR / GRGR / RRGR / RRRGR", seq_bear, 5),
]

SETUPS_BY_ID: Dict[str, Setup] = {s.id: s for s in SETUPS}
