"""Moteur : applique filtres + détecteurs à la dernière bougie clôturée."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

from .candles import Candle, is_doji, is_hammer
from .context import Context, Settings, build_context
from .patterns import SETUPS, Setup


@dataclass
class Signal:
    ts: int  # début de la bougie signal
    direction: str  # CALL / PUT
    setups: List[str]
    zone: Optional[Tuple[float, float]] = None  # zone de correction (bas, haut), stratégie ICT-SMC seulement
    notes: Tuple[str, ...] = ()  # lignes d'explication à montrer dans le message


def blocked_reason(cs: Sequence[Candle], ctx: Context) -> Optional[str]:
    if ctx.flat:
        return "marché plat"
    if ctx.wild:
        return "marché trop agité"
    return None


def pattern_ok(cs: Sequence[Candle], setup: Setup) -> bool:
    """Règle des documents : pas de doji ni de marteau dans le pattern (sauf setups qui les prévoient)."""
    if setup.allow_doji:
        return True
    window = cs[-setup.lookback:]
    if any(is_doji(c) for c in window):
        return False
    return setup.allow_hammer or not is_hammer(cs[-1])


def scan(cs: Sequence[Candle], settings: Settings, enabled: Optional[Iterable[str]] = None,
         ctx: Optional[Context] = None) -> Optional[Signal]:
    """Renvoie un signal si au moins un setup déclenche et qu'aucun ne contredit."""
    if len(cs) < settings.min_history:
        return None
    ctx = ctx or build_context(cs, settings)
    if blocked_reason(cs, ctx):
        return None
    allowed = set(enabled) if enabled is not None else None
    hits = {"CALL": [], "PUT": []}
    for s in SETUPS:
        if allowed is not None and s.id not in allowed:
            continue
        if not pattern_ok(cs, s):
            continue
        d = s.detect(cs, ctx)
        if d:
            hits[d].append(s.id)
    if hits["CALL"] and hits["PUT"]:
        return None  # setups contradictoires : pas de trade
    for d in ("CALL", "PUT"):
        if hits[d]:
            return Signal(cs[-1].ts, d, hits[d])
    return None
