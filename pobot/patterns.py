"""Détecteurs des setups décrits dans Ultimate_Guide.pdf (UG), Roodensly 3.pdf (R) et QUOTEX.pdf (Q).
Opsyon_Bine_30.pdf est la version lisible de Roodensly : il a servi à préciser les setups R.
S'y ajoutent deux stratégies demandées sans document : support-résistance (SR) et EMA 3/10 + stochastique (EMA).

Chaque détecteur regarde les dernières bougies CLÔTURÉES (cs[-1] = bougie signal) et renvoie
"CALL", "PUT" ou None. Le trade s'ouvre à la clôture de cs[-1] et expire 1 bougie plus tard.

Les interprétations des passages ambigus des documents sont signalées par « Interprétation ».
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence

from .candles import Candle, approx, engulfs_body, is_doji
from .context import Context, ema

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
    allow_hammer: bool = True  # False : le document dit d'éviter les marteaux (Roodensly, sauf familles 3, 4, 10 et 11)
    market: tuple = ()  # marché demandé par le document : "range", "snr", "trend" (voir engine.market_ok)
    weak: bool = False  # simple suite de couleurs : ne peut pas annuler un setup plus précis


def colors(cs: Sequence[Candle]) -> str:
    return "".join(c.color for c in cs)


def touches(c: Candle, level: float, tol: float) -> bool:
    return c.low - tol <= level <= c.high + tol


# ---------------------------------------------------------------- Ultimate Guide
MAX_SWING = 15  # nombre maximum de bougies entre la ligne tracée et sa cassure


def _pair_line_break(cs, ctx, first: str) -> bool:
    """1 bougie contraire puis 2 bougies `first` : ligne à la limite entre ces 2 bougies.
    Le prix s'éloigne dans leur sens, puis la bougie signal (couleur opposée) revient casser la ligne."""
    other = "R" if first == "G" else "G"
    up = first == "G"
    sig = cs[-1]
    if sig.color != other:
        return False
    for gap in range(0, MAX_SWING):  # bougies entre la 2e bougie de la paire et la bougie signal
        i = len(cs) - 2 - gap  # indice de la 2e bougie de la paire
        if i < 2:
            return False
        if colors(cs[i - 2:i + 1]) != other + first * 2:
            continue
        line = (cs[i - 1].close + cs[i].open) / 2
        if up:
            intact = all(c.close > line for c in cs[i:-1])
            broken = sig.open > line > sig.close
        else:
            intact = all(c.close < line for c in cs[i:-1])
            broken = sig.open < line < sig.close
        if intact and broken:
            return True
    return False


def ug1(cs, ctx):
    """1 rouge + 2 vertes ; ligne entre les 2 vertes ; une rouge la casse vers le bas -> PUT.
    Même figure que QUOTEX 14."""
    return PUT if _pair_line_break(cs, ctx, "G") else None


def ug2(cs, ctx):
    """Miroir : 1 verte + 2 rouges ; ligne entre les 2 rouges ; une verte la casse vers le haut -> CALL.
    Interprétation : le texte du guide recopie celui du modèle 1, la figure montre ce miroir."""
    return CALL if _pair_line_break(cs, ctx, "R") else None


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


def ug10(cs, ctx):
    """La bougie laisse une grande mèche ; la suivante vient la remplir. Figure : rouge à longue mèche basse -> PUT.
    Interprétation : grande mèche = au moins 2 fois le corps ; le miroir (verte à longue mèche haute) donne CALL."""
    c = cs[-1]
    if c.red and c.lower_wick >= 2 * c.body and c.lower_wick > c.upper_wick:
        return PUT
    if c.green and c.upper_wick >= 2 * c.body and c.upper_wick > c.lower_wick:
        return CALL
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
    """Marché haussier ; B1 casse le SNR et clôture au-dessus ; B2 rouge touche le SNR et clôture au-dessus."""
    b1, b2 = cs[-2:]
    lv = ctx.nearest_level(b1.open)
    if lv is not None and ctx.trend == 1 and b1.open < lv < b1.close and b2.red and b2.low <= lv + ctx.touch_tol and b2.close > lv:
        return CALL
    return None


def r14(cs, ctx):
    b1, b2 = cs[-2:]
    lv = ctx.nearest_level(b1.open)
    if lv is not None and ctx.trend == -1 and b1.close < lv < b1.open and b2.green and b2.high >= lv - ctx.touch_tol and b2.close < lv:
        return PUT
    return None


def _box_return(cs, ctx, color: str) -> bool:
    """Boîte de 2 ou 3 bougies `color`, le marché s'en éloigne en sens inverse (au moins 2 bougies et
    0,5 ATR), puis la bougie signal, de la couleur de la boîte, casse sa ligne et clôture au-delà."""
    sig = cs[-1]
    if sig.color != color:
        return False
    for gap in range(2, MAX_SWING):
        end = len(cs) - 1 - gap  # indice juste après la boîte
        n = 0
        while n < 4 and end - 1 - n >= 0 and cs[end - 1 - n].color == color:
            n += 1
        if n not in (2, 3) or cs[end].color == color:
            continue
        box, away = cs[end - n:end], cs[end:-1]
        if any(is_doji(c) for c in box):
            continue
        if color == "R":
            line = min(c.bottom for c in box)
            ok = (all(c.close >= line for c in away) and max(c.top for c in away) >= line + 0.5 * ctx.atr
                  and sig.open > line > sig.close)
        else:
            line = max(c.top for c in box)
            ok = (all(c.close <= line for c in away) and min(c.bottom for c in away) <= line - 0.5 * ctx.atr
                  and sig.open < line < sig.close)
        if ok:
            return True
    return False


def r15(cs, ctx):
    """Boîte de 2-3 rouges, le marché monte, puis une rouge casse le bas de la boîte -> CALL (fausse cassure)."""
    return CALL if _box_return(cs, ctx, "R") else None


def r16(cs, ctx):
    return PUT if _box_return(cs, ctx, "G") else None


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
    if ctx.trend == 1 and g.green and b1.red and b2.green and b2.high <= b1.high + ctx.touch_tol and b2.close < b1.open:
        return CALL
    return None


def r20(cs, ctx):
    r, b1, b2 = cs[-3:]
    if ctx.trend == -1 and r.red and b1.green and b2.red and b2.low >= b1.low - ctx.touch_tol and b2.close > b1.open:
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
    """Le corps de B2 verte englobe celui de B1 rouge ; ligne à l'ouverture de B1 ; B3 rouge ne casse pas la ligne."""
    b1, b2, b3 = cs[-3:]
    if b1.red and b2.green and engulfs_body(b2, b1) and b3.red and b3.close > b1.open:
        return CALL
    return None


def r26(cs, ctx):
    b1, b2, b3 = cs[-3:]
    if b1.green and b2.red and engulfs_body(b2, b1) and b3.green and b3.close < b1.open:
        return PUT
    return None


def r27(cs, ctx):
    """B1 verte saine ; le corps des 3 rouges reste dans la boîte de B1 (les mèches peuvent dépasser, comme sur la
    figure) ; la suivante englobe tout et clôture au-dessus de B1."""
    b1, inside, d = cs[-5], cs[-4:-1], cs[-1]
    if b1.green and not is_doji(b1) and colors(inside) == "RRR" and all(
            c.bottom >= b1.open - ctx.touch_tol and c.top <= b1.close + ctx.touch_tol for c in inside):
        if d.green and d.close > b1.high and d.open <= min(c.bottom for c in inside):
            return CALL
    return None


def r28(cs, ctx):
    b1, inside, d = cs[-5], cs[-4:-1], cs[-1]
    if b1.red and not is_doji(b1) and colors(inside) == "GGG" and all(
            c.top <= b1.open + ctx.touch_tol and c.bottom >= b1.close - ctx.touch_tol for c in inside):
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


# La dernière lettre de GRRG, RGGR... est la bougie à prendre : les figures ne montrent que les premières,
# suivies de la flèche. GGGRG et RRRGR sont déjà compris dans GGRG et RRGR.
BULL_SEQ = ("GRR", "RGR", "GGR")
BEAR_SEQ = ("RGG", "GRG", "RRG")


def seq_bull(cs, ctx):
    """Séquences haussières de la dernière page, GRRG / RGRG / GGRG / GGGRG : achat avant la dernière bougie."""
    return CALL if colors(cs[-3:]) in BULL_SEQ else None


def seq_bear(cs, ctx):
    """Séquences baissières, RGGR / GRGR / RRGR / RRRGR : vente avant la dernière bougie."""
    return PUT if colors(cs[-3:]) in BEAR_SEQ else None


# ---------------------------------------------------------------- QUOTEX
# Écartés : 11 (bougies de 30 s), 24 (marché réel), 12 (page absente du PDF).
# Déjà couverts : 14 = UG1, 20 = R20, 21 = R19.
LONG_WICK = 0.5  # « longue mèche » : au moins la moitié du corps


def _avg_body(cs, n: int, ctx) -> float:
    """Corps moyen des 14 bougies qui précèdent les n bougies du pattern."""
    before = cs[-n - 14:-n]
    return sum(c.body for c in before) / len(before) if len(before) >= 5 else 0.6 * ctx.atr


def _normal(c: Candle, avg: float) -> bool:
    return 0.5 * avg <= c.body <= 1.5 * avg


def _run_before(cs, color: str) -> int:
    """Nombre de bougies `color` d'affilée juste avant la bougie signal."""
    n = 0
    while n < len(cs) - 1 and cs[-2 - n].color == color:
        n += 1
    return n


def q1(cs, ctx):
    """8 bougies de même couleur dans le sens de la tendance : la 9e suit."""
    if len(cs) < 9:
        return None
    last8 = colors(cs[-8:])
    if last8 == "G" * 8 and not cs[-9].green and ctx.trend_small == 1:
        return CALL
    if last8 == "R" * 8 and not cs[-9].red and ctx.trend_small == -1:
        return PUT
    return None


def q2(cs, ctx):
    """2 vertes, 1 rouge ; la résistance est touchée mais pas cassée."""
    three = cs[-3:]
    peak = max(c.high for c in three)
    lv = ctx.nearest_level(peak)
    if colors(three) == "GGR" and lv is not None and peak >= lv - ctx.touch_tol and all(c.top <= lv for c in three):
        return PUT
    return None


def q3(cs, ctx):
    """Range ; V R V, la 3e a une longue mèche qui descend sous les deux autres."""
    a, b, c = cs[-3:]
    if ctx.trend == 0 and colors([a, b, c]) == "GRG" and c.low < min(a.low, b.low) and c.lower_wick >= LONG_WICK * c.body:
        return PUT
    return None


def q4(cs, ctx):
    """Rouge à longue mèche basse (plus longue que la mèche haute de la verte), puis verte."""
    r, g = cs[-2:]
    if r.red and g.green and r.lower_wick >= LONG_WICK * r.body and r.lower_wick > g.upper_wick:
        return CALL
    return None


def q5(cs, ctx):
    """Range ; 2 rouges à longue mèche basse, la 2e ne dépasse pas le haut de la 1re, puis 1 verte.
    Mèche d'au moins 40 % du corps : celle de la 1re rouge fait 42 % sur la figure."""
    a, b, c = cs[-3:]
    if ctx.trend == 0 and colors([a, b, c]) == "RRG" and b.high <= a.high and all(x.lower_wick >= 0.4 * x.body for x in (a, b)):
        return PUT
    return None


def q6(cs, ctx):
    """R V R -> PUT."""
    return PUT if colors(cs[-3:]) == "RGR" else None


def q7(cs, ctx):
    """1 rouge puis 2 vertes, corps normaux -> PUT."""
    avg = _avg_body(cs, 3, ctx)
    return PUT if colors(cs[-3:]) == "RGG" and all(_normal(c, avg) for c in cs[-3:]) else None


def q8(cs, ctx):
    """1 verte puis 2 rouges, corps normaux -> CALL."""
    avg = _avg_body(cs, 3, ctx)
    return CALL if colors(cs[-3:]) == "GRR" and all(_normal(c, avg) for c in cs[-3:]) else None


def q9(cs, ctx):
    """3 vertes puis 1 rouge à longue mèche basse -> CALL."""
    d = cs[-1]
    return CALL if colors(cs[-4:]) == "GGGR" and d.lower_wick >= LONG_WICK * d.body else None


def q10h(cs, ctx):
    """3 rouges puis 1 verte à longue mèche HAUTE (texte du document) -> PUT."""
    d = cs[-1]
    return PUT if colors(cs[-4:]) == "RRRG" and d.upper_wick >= LONG_WICK * d.body else None


def q10b(cs, ctx):
    """3 rouges puis 1 verte à longue mèche BASSE (figure du document) -> PUT."""
    d = cs[-1]
    return PUT if colors(cs[-4:]) == "RRRG" and d.lower_wick >= LONG_WICK * d.body else None


def q15(cs, ctx):
    """Mouvement en V (3 bougies ou plus de chaque côté) qui revient casser la ligne de départ : sens opposé.
    Couvre aussi QUOTEX 13 (niveau testé puis cassé), dont la figure est la même."""
    sig = cs[-1]
    if sig.color not in ("G", "R"):
        return None
    back, away = sig.color, "R" if sig.green else "G"
    i = len(cs) - 1
    n_back = n_away = 0
    while i >= 0 and cs[i].color == back:
        i, n_back = i - 1, n_back + 1
    while i >= 0 and cs[i].color == away:
        i, n_away = i - 1, n_away + 1
    if i < 0 or n_back < 3 or n_away < 3 or cs[i].color != back:
        return None
    start, legs = cs[i], cs[i + 1:-1]
    line = start.close
    if sig.green:
        deep = line - min(c.bottom for c in legs) >= 1.5 * ctx.atr
        return PUT if deep and all(c.close <= line for c in legs) and sig.open <= line < sig.close else None
    deep = max(c.top for c in legs) - line >= 1.5 * ctx.atr
    return CALL if deep and all(c.close >= line for c in legs) and sig.open >= line > sig.close else None


def _pause(cs, ctx, color: str, small: bool) -> bool:
    """Tendance ; série de bougies `color`, puis 1 bougie contraire.
    small=False : 3-4 bougies, corps normaux (16/17). small=True : 3-5 bougies, la contraire est plus
    petite que la précédente et ne casse pas son corps (22/23)."""
    d, prev = cs[-1], cs[-2]
    n = _run_before(cs, color)
    if d.color != ("R" if color == "G" else "G") or ctx.trend_small != (1 if color == "G" else -1):
        return False
    if small:
        inside = d.close >= prev.open if color == "G" else d.close <= prev.open
        return 3 <= n <= 5 and d.body < prev.body and inside
    avg = _avg_body(cs, n + 1, ctx)
    return 3 <= n <= 4 and all(_normal(c, avg) for c in cs[-n - 1:])


def q16(cs, ctx):
    """Tendance haussière ; 3 à 4 vertes puis 1 rouge, corps normaux."""
    return CALL if _pause(cs, ctx, "G", False) else None


def q17(cs, ctx):
    return PUT if _pause(cs, ctx, "R", False) else None


def q22(cs, ctx):
    """Tendance haussière ; 3 à 5 vertes puis 1 rouge plus petite que la verte d'avant."""
    return CALL if _pause(cs, ctx, "G", True) else None


def q23(cs, ctx):
    return PUT if _pause(cs, ctx, "R", True) else None


def _big_candle_pause(cs, ctx, first: str) -> bool:
    """Range ; 1 grande bougie pleine, 3 bougies contraires normales, 1 bougie de la couleur de la grande,
    sans dépasser l'ouverture de la grande bougie."""
    big, mid, last = cs[-5], cs[-4:-1], cs[-1]
    other = "G" if first == "R" else "R"
    avg = _avg_body(cs, 5, ctx)
    if ctx.trend != 0 or colors(cs[-5:]) != first + other * 3 + first:
        return False
    if big.body <= 1.5 * avg or big.body < 0.7 * big.range or not all(_normal(c, avg) for c in mid):
        return False
    if first == "R":
        return all(c.high <= big.open + ctx.touch_tol for c in cs[-4:])
    return all(c.low >= big.open - ctx.touch_tol for c in cs[-4:])


def q18(cs, ctx):
    """1 grande rouge, 3 vertes, 1 rouge, sous le haut de la grande."""
    return PUT if _big_candle_pause(cs, ctx, "R") else None


def q19(cs, ctx):
    return CALL if _big_candle_pause(cs, ctx, "G") else None


def q25(cs, ctx):
    """Petite rouge ou doji, rouge normale, puis grande verte qui casse le haut du corps de la 1re."""
    a, b, c = cs[-3:]
    avg = _avg_body(cs, 3, ctx)
    if a.close <= a.open and b.red and c.green and a.body <= 0.5 * avg and _normal(b, avg) and a.body < b.body:
        if c.body > max(b.body, 1.5 * avg) and c.close > a.top:
            return CALL
    return None


def q26(cs, ctx):
    """3 vertes de plus en plus petites, puis 2 rouges (la 2e très petite ou doji) qui ne cassent pas les 2 dernières vertes."""
    g1, g2, g3, r1, r2 = cs[-5:]
    avg = _avg_body(cs, 5, ctx)
    if colors([g1, g2, g3, r1]) != "GGGR" or r2.close > r2.open or not g1.body > g2.body > g3.body:
        return None
    if r1.body <= g3.body and r2.body <= min(0.5 * avg, r1.body) and min(r1.low, r2.low) >= g2.low:
        return CALL
    return None


# ---------------------------------------------------------------- Support-résistance (demande de Mike, 27/12/2026)
# Seul le rebond avec mèche de rejet est nouveau. Déjà couverts : cassure = R1/R2, cassure puis retour = R7/R8
# et R13/R14, fausse cassure = UG8/UG9, doji sur le niveau = R5/R6.
SR_MIN_TOUCHES = 2  # le niveau doit avoir déjà été touché au moins 2 fois
SR_LOOKBACK = 80


def _touches_before(cs, level: float, tol: float, support: bool) -> int:
    """Nombre de visites distinctes du niveau (bas pour un support, haut pour une résistance) avant la bougie signal."""
    count, inside = 0, False
    for c in cs[-SR_LOOKBACK - 1:-1]:
        near = abs((c.low if support else c.high) - level) <= tol
        if near and not inside:
            count += 1
        inside = near
    return count


def sr1(cs, ctx):
    """Rebond sur un support déjà touché 2 fois : le prix vient d'au-dessus, la bougie touche le niveau,
    laisse une mèche basse d'au moins la moitié du corps et clôture verte au-dessus."""
    prev, c = cs[-2:]
    lv = ctx.nearest_level(c.low)
    if lv is None or not c.green or prev.close <= lv or c.close <= lv or c.open <= lv:
        return None
    if abs(c.low - lv) <= 2 * ctx.touch_tol and c.lower_wick >= LONG_WICK * c.body:
        if _touches_before(cs, lv, 2 * ctx.touch_tol, True) >= SR_MIN_TOUCHES:
            return CALL
    return None


def sr2(cs, ctx):
    """Rejet d'une résistance déjà touchée 2 fois : miroir de SR1."""
    prev, c = cs[-2:]
    lv = ctx.nearest_level(c.high)
    if lv is None or not c.red or prev.close >= lv or c.close >= lv or c.open >= lv:
        return None
    if abs(c.high - lv) <= 2 * ctx.touch_tol and c.upper_wick >= LONG_WICK * c.body:
        if _touches_before(cs, lv, 2 * ctx.touch_tol, False) >= SR_MIN_TOUCHES:
            return PUT
    return None


# ---------------------------------------------------------------- EMA 3 / EMA 10 + stochastique (même demande)
STOCH_K, STOCH_SMOOTH, STOCH_D = 14, 3, 3
STOCH_HIGH, STOCH_LOW = 80, 20


def stochastic(cs: Sequence[Candle]):
    """Stochastique lent (14, 3, 3) : (les 3 derniers %K, le dernier %D). None si l'historique est trop court."""
    need = STOCH_K + STOCH_SMOOTH + STOCH_D - 1
    if len(cs) < need:
        return None
    raw = []
    for end in range(len(cs) - (STOCH_SMOOTH + STOCH_D - 1), len(cs)):
        w = cs[end - STOCH_K + 1:end + 1]
        hi, lo = max(c.high for c in w), min(c.low for c in w)
        raw.append(50.0 if hi == lo else 100 * (cs[end].close - lo) / (hi - lo))
    k = [sum(raw[i:i + STOCH_SMOOTH]) / STOCH_SMOOTH for i in range(len(raw) - STOCH_SMOOTH + 1)]
    return k, sum(k[-STOCH_D:]) / STOCH_D


def _ema_cross(cs) -> int:
    """+1 si l'EMA 3 vient de passer au-dessus de l'EMA 10 sur la dernière bougie, -1 en dessous, 0 sinon."""
    if len(cs) < 30:
        return 0
    closes = [c.close for c in cs[-80:]]
    fast, slow = ema(closes, 3), ema(closes, 10)
    before, now = fast[-2] - slow[-2], fast[-1] - slow[-1]
    return 1 if before <= 0 < now else -1 if before >= 0 > now else 0


def ema_buy(cs, ctx):
    """L'EMA 3 croise l'EMA 10 vers le haut ; stochastique qui monte, %K au-dessus de %D et sous 80."""
    if _ema_cross(cs) != 1:
        return None
    k, d = stochastic(cs)
    return CALL if k[-1] > k[-2] and k[-1] > d and k[-1] < STOCH_HIGH else None


def ema_sell(cs, ctx):
    """L'EMA 3 croise l'EMA 10 vers le bas ; stochastique qui baisse, %K sous %D et au-dessus de 20."""
    if _ema_cross(cs) != -1:
        return None
    k, d = stochastic(cs)
    return PUT if k[-1] < k[-2] and k[-1] < d and k[-1] > STOCH_LOW else None


SETUPS: List[Setup] = [
    Setup("UG1", "Ultimate Guide", "Ligne entre 2 vertes cassée vers le bas", ug1, 1),
    Setup("UG2", "Ultimate Guide", "Ligne entre 2 rouges cassée vers le haut", ug2, 1),
    Setup("UG3", "Ultimate Guide", "4 vertes, 1 rouge, cassure haussière", ug3, 6),
    Setup("UG4", "Ultimate Guide", "4 rouges, 1 verte, cassure baissière", ug4, 6),
    Setup("UG5", "Ultimate Guide", "Verte qui englobe 3 rouges", ug5, 7),
    Setup("UG6", "Ultimate Guide", "RGRG + RR + verte de confirmation", ug6, 7),
    Setup("UG7", "Ultimate Guide", "GRGR + GG + rouge de confirmation", ug7, 7),
    Setup("UG8", "Ultimate Guide", "Fausse cassure du support", ug8, 3),
    Setup("UG9", "Ultimate Guide", "Fausse cassure de la résistance", ug9, 3),
    Setup("UG10", "Ultimate Guide", "Grande mèche à remplir", ug10, 1),
    Setup("R1", "Roodensly", "Cassure SNR haussière", r1, 2, allow_hammer=False),
    Setup("R2", "Roodensly", "Cassure SNR baissière", r2, 2, allow_hammer=False),
    Setup("R3", "Roodensly", "4 rouges, B1+B2+B3 = B4", r3, 4, allow_hammer=False, market=("snr",)),
    Setup("R4", "Roodensly", "4 vertes, B1+B2+B3 = B4", r4, 4, allow_hammer=False, market=("snr",)),
    Setup("R5", "Roodensly", "Doji sur SNR, clôture au-dessus", r5, 1, allow_doji=True, market=("range",)),
    Setup("R6", "Roodensly", "Doji sur SNR, clôture dessous", r6, 1, allow_doji=True, market=("range",)),
    Setup("R7", "Roodensly", "Retest haussier du SNR", r7, 3),
    Setup("R8", "Roodensly", "Retest baissier du SNR", r8, 3),
    Setup("R9", "Roodensly", "Boîte de 2 vertes avalée", r9, 3, allow_hammer=False, market=("range",)),
    Setup("R10", "Roodensly", "Boîte de 2 rouges avalée", r10, 3, allow_hammer=False, market=("range",)),
    Setup("R11", "Roodensly", "Toupie puis retest du haut de B1", r11, 4, allow_hammer=False, market=("snr", "trend")),
    Setup("R12", "Roodensly", "Toupie puis retest du bas de B1", r12, 4, allow_hammer=False, market=("snr", "trend")),
    Setup("R13", "Roodensly", "Cassure SNR haussière puis retour au niveau", r13, 2, allow_hammer=False),
    Setup("R14", "Roodensly", "Cassure SNR baissière puis retour au niveau", r14, 2, allow_hammer=False),
    Setup("R15", "Roodensly", "Fausse cassure du bas de boîte", r15, 1, allow_hammer=False, market=("range",)),
    Setup("R16", "Roodensly", "Fausse cassure du haut de boîte", r16, 1, allow_hammer=False, market=("range",)),
    Setup("R17", "Roodensly", "3 rouges décroissantes avalées", r17, 4, allow_hammer=False, market=("snr", "range")),
    Setup("R18", "Roodensly", "3 vertes décroissantes avalées", r18, 4, allow_hammer=False, market=("snr", "range")),
    Setup("R19", "Roodensly", "Continuation haussière", r19, 3),
    Setup("R20", "Roodensly", "Continuation baissière", r20, 3),
    Setup("R21", "Roodensly", "Rejet à 50 % d'une verte", r21, 2, market=("snr", "range")),
    Setup("R22", "Roodensly", "Rejet à 50 % d'une rouge", r22, 2, market=("snr", "range")),
    Setup("R23", "Roodensly", "Rouge qui englobe 3 vertes", r23, 4, allow_hammer=False, market=("range",)),
    Setup("R24", "Roodensly", "Verte qui englobe 3 rouges", r24, 4, allow_hammer=False, market=("range",)),
    Setup("R25", "Roodensly", "Englobante haussière + pullback", r25, 3, allow_hammer=False, market=("snr", "range")),
    Setup("R26", "Roodensly", "Englobante baissière + pullback", r26, 3, allow_hammer=False, market=("snr", "range")),
    Setup("R27", "Roodensly", "Boîte haussière avalée", r27, 5, allow_hammer=False, market=("range",)),
    Setup("R28", "Roodensly", "Boîte baissière avalée", r28, 5, allow_hammer=False, market=("range",)),
    Setup("R29", "Roodensly", "R-G-R, clôture = ouverture de B1", r29, 3, allow_hammer=False, market=("range",)),
    Setup("R30", "Roodensly", "G-R-G, clôture = ouverture de B1", r30, 3, allow_hammer=False, market=("range",)),
    Setup("SEQ_BULL", "Roodensly", "Séquence GRRG / RGRG / GGRG / GGGRG", seq_bull, 3, weak=True),
    Setup("SEQ_BEAR", "Roodensly", "Séquence RGGR / GRGR / RRGR / RRRGR", seq_bear, 3, weak=True),
    Setup("Q1", "QUOTEX", "8 bougies de même couleur dans la tendance", q1, 8),
    Setup("Q2", "QUOTEX", "Rejet de la résistance (V V R)", q2, 3),
    Setup("Q3", "QUOTEX", "V R V à longue mèche basse, en range", q3, 3),
    Setup("Q4", "QUOTEX", "Rouge à longue mèche basse puis verte", q4, 2),
    Setup("Q5", "QUOTEX", "2 rouges à longues mèches puis verte, en range", q5, 3),
    Setup("Q6", "QUOTEX", "Rouge, verte, rouge", q6, 3),
    Setup("Q7", "QUOTEX", "1 rouge puis 2 vertes normales", q7, 3),
    Setup("Q8", "QUOTEX", "1 verte puis 2 rouges normales", q8, 3),
    Setup("Q9", "QUOTEX", "3 vertes puis rouge à longue mèche basse", q9, 4),
    Setup("Q10H", "QUOTEX", "3 rouges puis verte à longue mèche haute", q10h, 4),
    Setup("Q10B", "QUOTEX", "3 rouges puis verte à longue mèche basse", q10b, 4),
    Setup("Q15", "QUOTEX", "Retour en V qui casse la ligne de départ", q15, 1),
    Setup("Q16", "QUOTEX", "Tendance haussière, 3-4 vertes puis 1 rouge", q16, 4),
    Setup("Q17", "QUOTEX", "Tendance baissière, 3-4 rouges puis 1 verte", q17, 4),
    Setup("Q18", "QUOTEX", "Grande rouge, 3 vertes, 1 rouge", q18, 5),
    Setup("Q19", "QUOTEX", "Grande verte, 3 rouges, 1 verte", q19, 5),
    Setup("Q22", "QUOTEX", "Tendance haussière, 3-5 vertes puis petite rouge", q22, 4),
    Setup("Q23", "QUOTEX", "Tendance baissière, 3-5 rouges puis petite verte", q23, 4),
    Setup("Q25", "QUOTEX", "Doji ou petite rouge, rouge, grande verte", q25, 3, allow_doji=True),
    Setup("Q26", "QUOTEX", "3 vertes qui rétrécissent puis 2 petites rouges", q26, 5, allow_doji=True),
    Setup("SR1", "Support-résistance", "Rebond sur un support déjà testé", sr1, 1),
    Setup("SR2", "Support-résistance", "Rejet d'une résistance déjà testée", sr2, 1),
    # allow_doji : la règle « pas de doji » vient des PDF, pas de cette stratégie
    Setup("EMA_BUY", "EMA 3/10 + stochastique", "EMA 3 passe au-dessus de l'EMA 10", ema_buy, 1, allow_doji=True),
    Setup("EMA_SELL", "EMA 3/10 + stochastique", "EMA 3 passe sous l'EMA 10", ema_sell, 1, allow_doji=True),
]

SETUPS_BY_ID: Dict[str, Setup] = {s.id: s for s in SETUPS}
