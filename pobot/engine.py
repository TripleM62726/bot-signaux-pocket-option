"""Moteur : applique filtres + détecteurs à la dernière bougie clôturée."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

from .candles import Candle, is_doji, is_hammer
from .context import Context, Settings, build_context
from .patterns import SETUPS, Setup, touches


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
    """Règle des documents : pas de doji dans le pattern (sauf setups qui les prévoient) ; pas de marteau en bougie
    signal quand la famille du setup le demande."""
    if not setup.allow_doji and any(is_doji(c) for c in cs[-setup.lookback:]):
        return False
    return setup.allow_hammer or not is_hammer(cs[-1])


def market_ok(cs: Sequence[Candle], ctx: Context, setup: Setup, direction: str) -> bool:
    """Marché demandé par le document. Interprétations : range = pas de tendance confirmée ; zone SNR = une bougie
    du pattern touche un niveau ; tendance = grande et petite dans le sens du trade."""
    if "range" in setup.market and ctx.trend != 0:
        return False
    if "trend" in setup.market and ctx.trend != (1 if direction == "CALL" else -1):
        return False
    return "snr" not in setup.market or any(touches(c, lv, ctx.touch_tol) for c in cs[-setup.lookback:] for lv in ctx.levels)


def detect(cs: Sequence[Candle], ctx: Context, setup: Setup, market: bool = True) -> Optional[str]:
    """Sens du setup sur la dernière bougie, tous filtres compris (market=False : sans le marché demandé)."""
    if not pattern_ok(cs, setup):
        return None
    d = setup.detect(cs, ctx)
    return d if d and (not market or market_ok(cs, ctx, setup, d)) else None


def combine(ts: int, found: Iterable[Tuple[Setup, str]]) -> Optional[Signal]:
    """Un signal si les setups déclenchés vont dans le même sens. Une simple suite de couleurs s'efface devant
    un setup plus précis de sens opposé."""
    found = list(found)
    if len({d for _, d in found}) > 1:
        found = [(s, d) for s, d in found if not s.weak]
    if len({d for _, d in found}) != 1:
        return None  # rien, ou setups contradictoires : pas de trade
    return Signal(ts, found[0][1], [s.id for s, _ in found])


def scan(cs: Sequence[Candle], settings: Settings, enabled: Optional[Iterable[str]] = None,
         ctx: Optional[Context] = None, market: bool = True) -> Optional[Signal]:
    """Renvoie un signal si au moins un setup déclenche et qu'aucun ne contredit."""
    if len(cs) < settings.min_history:
        return None
    ctx = ctx or build_context(cs, settings)
    if blocked_reason(cs, ctx):
        return None
    allowed = set(enabled) if enabled is not None else None
    found = [(s, detect(cs, ctx, s, market)) for s in SETUPS if allowed is None or s.id in allowed]
    return combine(cs[-1].ts, [(s, d) for s, d in found if d])
