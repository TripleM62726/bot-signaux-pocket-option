"""Stratégie ICT-SMC (modèle « 2022 » : balayage de liquidité, cassure de structure, retour dans la zone de correction).

Aucun document fourni par Mike : ce sont les définitions courantes d'ICT / Smart Money Concepts. Pour un achat (CALL),
TOUT doit être vrai, dans cet ordre (vente = exactement l'inverse) :
  1. Balayage : le prix perce un creux précédent encore intact (stops des acheteurs), puis repasse au-dessus.
  2. Impulsion : une grande bougie verte (corps >= 60 % de la bougie, taille >= `strength` fois la moyenne des 14 d'avant)
     laisse un vide (FVG) : le bas de la bougie suivante reste au-dessus du haut de la précédente.
  3. Cassure de structure (MSS) : une clôture au-dessus du dernier sommet formé avant le balayage.
  4. Zone de correction : le FVG, ou l'order block (dernière bougie rouge avant l'impulsion). Le prix y revient pour la
     PREMIÈRE fois, assez bas dans le mouvement (`depth` : 0,5 = moitié basse, « discount »), sans clôturer sous la zone.
  5. Faiblesse des bougies de la correction : `weakness` signes au moins parmi les quatre de `_weakness`.
Entrée à l'ouverture de la bougie suivante, expiration 1 minute, comme le reste du robot.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .candles import Candle
from .engine import Signal

SETUP_ID = "ICT"
WINDOW = 150  # bougies lues : même fenêtre en direct et en backtest
PIVOT = 2  # un sommet ou un creux dépasse les 2 bougies de chaque côté
ATR_N = 14
MAX_AGE = 30  # l'impulsion date de 30 bougies au plus
SWEEP_BACK = 10  # le balayage a lieu au plus 10 bougies avant l'impulsion
LIQUIDITY_BACK = 60  # le creux balayé date de 60 bougies au plus
MSS_WITHIN = 3  # la structure casse au plus 3 bougies après l'impulsion
TOUCH_WITHIN = 2  # la zone a été touchée sur la bougie signal ou les 2 d'avant
MIN_STRENGTH = 1.0
MIN_BODY = 0.6


@dataclass(frozen=True)
class Rules:
    strength: float = 1.5
    depth: float = 0.5
    max_depth: float = 1.0
    weakness: int = 3
    zones: tuple = ("FVG", "OB")


# Réglages du bouton. Fixés avant le test avec 2 signes de faiblesse : 50,1 % sur 10 847 trades (30/06-27/12/2026,
# 15 paires OTC). Passés à 3 signes ensuite, pour être plus sélectif : 51,9 % sur 2 585 trades. NON RENTABLE (il faut
# 52,1 % avec un gain de 92 %) et choisi après coup : à garder sur le démo.
DEFAULT = Rules()

ZONE_NAMES = {"FVG": "vide de prix (FVG)", "OB": "order block"}


@dataclass(frozen=True)
class Found:
    """Une configuration complète et ses mesures (les règles choisissent ensuite)."""
    direction: str
    zone: str  # FVG ou OB
    low: float
    high: float
    strength: float  # taille de l'impulsion / moyenne des bougies d'avant
    depth: float  # 0 = sommet du mouvement, 1 = point du balayage
    signs: Tuple[str, ...]  # signes de faiblesse, 0 à 4
    age: int  # bougies depuis l'impulsion

    @property
    def weakness(self) -> int:
        return len(self.signs)


def _weakness(o, h, l, c, d: int, n: int) -> Tuple[str, ...]:
    """Signes que la correction (baisse, vue du côté achat) s'épuise, lus sur la bougie signal n et celles d'avant."""
    size = h[n] - l[n]
    if size <= 0:
        return ()
    signs = []
    # Rejet : la mèche basse fait au moins la moitié de la bougie
    if min(o[n], c[n]) - l[n] >= 0.5 * size:
        signs.append("rejet")
    # Reprise : bougie verte qui clôture au-dessus du milieu de la bougie d'avant
    if c[n] > o[n] and c[n] > (o[n - 1] + c[n - 1]) / 2:
        signs.append("reprise")
    # Faux passage : nouveau plus bas, mais clôture revenue au-dessus de l'ancien
    if l[n] < l[n - 1] < c[n]:
        signs.append("faux passage")
    # Perte d'élan : les deux dernières bougies rouges rétrécissent et restent petites face à l'impulsion
    reds = [o[i] - c[i] for i in range(n, d, -1) if c[i] < o[i]][:2]
    if len(reds) == 2 and reds[0] < reds[1] and max(reds) <= 0.5 * (c[d] - o[d]):
        signs.append("perte d'élan")
    return tuple(signs)


def _buy_side(o, h, l, c, direction: str) -> List[Found]:
    n = len(c) - 1
    if c[n] < o[n] and c[n] < (h[n] + l[n]) / 2:  # clôture faible : la correction continue
        return []
    weak = {}
    out: List[Found] = []
    lows = highs = None
    for d in range(n - 2, max(n - MAX_AGE, ATR_N + SWEEP_BACK) - 1, -1):
        size, body = h[d] - l[d], c[d] - o[d]
        if size <= 0 or body < MIN_BODY * size or l[d + 1] <= h[d - 1]:
            continue
        mean = sum(h[i] - l[i] for i in range(d - ATR_N, d)) / ATR_N
        if mean <= 0 or size < MIN_STRENGTH * mean:
            continue
        if lows is None:
            idx = range(PIVOT, n - PIVOT + 1)
            near = lambda i: [j for j in range(i - PIVOT, i + PIVOT + 1) if j != i]
            lows = [i for i in idx if all(l[i] < l[j] for j in near(i))]
            highs = [i for i in idx if all(h[i] > h[j] for j in near(i))]
        # 1. balayage : plus bas du départ du mouvement, sous un creux encore intact
        s = min(range(d - SWEEP_BACK, d + 1), key=lambda i: l[i])
        if not any(p >= s - LIQUIDITY_BACK and p + PIVOT < s and l[s] < l[p] < c[d]
                   and min(l[p + 1:s]) > l[p] for p in lows):
            continue
        # 3. cassure de structure
        tops = [p for p in highs if p + PIVOT < s]
        if not tops or max(c[d:min(d + MSS_WITHIN, n - 1) + 1]) <= h[tops[-1]]:
            continue
        top = max(h[d:n])
        leg = top - l[s]
        # 4. zones de correction
        zones = [("FVG", h[d - 1], l[d + 1])]
        ob = next((i for i in range(d - 1, d - 6, -1) if c[i] < o[i]), None)
        if ob is not None:
            zones.append(("OB", l[ob], h[ob]))
        for name, bottom, ceiling in zones:
            first = next((i for i in range(d + 2, n + 1) if l[i] <= ceiling), None)
            if first is None or n - first > TOUCH_WITHIN or min(c[first:n + 1]) < bottom or c[n] < l[s]:
                continue
            if d not in weak:
                weak[d] = _weakness(o, h, l, c, d, n)
            out.append(Found(direction, name, bottom, ceiling, size / mean,
                             (top - min(l[first:n + 1])) / leg, weak[d], n - d))
    return out


def find(cs: Sequence[Candle]) -> List[Found]:
    """Configurations complètes sur la dernière bougie clôturée, réglages les plus larges. Prix de vente en miroir."""
    cs = cs[-WINDOW:]
    if len(cs) < WINDOW or cs[-1].ts - cs[0].ts != (WINDOW - 1) * (cs[-1].ts - cs[-2].ts):
        return []  # pas assez de bougies, ou un trou
    o, h, l, c = ([getattr(x, k) for x in cs] for k in ("open", "high", "low", "close"))
    neg = lambda v: [-x for x in v]
    found = _buy_side(o, h, l, c, "CALL") + _buy_side(neg(o), neg(l), neg(h), neg(c), "PUT")
    return [_mirror(f) if f.direction == "PUT" else f for f in found]


def _mirror(f: Found) -> Found:
    return Found(f.direction, f.zone, -f.high, -f.low, f.strength, f.depth, f.signs, f.age)


def ok(f: Found, r: Rules) -> bool:
    return (f.strength >= r.strength and r.depth <= f.depth <= r.max_depth and f.weakness >= r.weakness
            and f.zone in r.zones)


def pick(found: Sequence[Found], rules: Rules = DEFAULT) -> Optional[Found]:
    """La configuration retenue (impulsion la plus récente) ; aucune si achat et vente se contredisent."""
    good = [f for f in found if ok(f, rules)]
    if not good or len({f.direction for f in good}) > 1:
        return None
    return min(good, key=lambda f: f.age)


def ict_signal(cs: Sequence[Candle], rules: Rules = DEFAULT) -> Optional[Signal]:
    f = pick(find(cs), rules)
    if f is None:
        return None
    return Signal(cs[-1].ts, f.direction, [SETUP_ID], zone=(f.low, f.high), notes=(
        f"Zone de correction : {ZONE_NAMES[f.zone]}", f"Faiblesse des bougies : {', '.join(f.signs)}"))
