"""Schémas gagnants de tous les setups (demande de Mike, 01/01/2027), pour le mode Normal.

Source : pobot/analyse_schemas_tous.py (branche claude/project-thread-aba8ig), bougies 1 min, expiration 1 min,
appris sur le mois du 24/11 au 24/12/2026 : un schéma est retenu s'il a été vu au moins 30 fois avec au moins 55 %.
Schéma = setup + sens + couleurs des 5 dernières bougies (la plus ancienne d'abord, la dernière = bougie du signal) :
V verte, R rouge, D doji (corps <= 10 % de la bougie), même définition que dans le test.
Non validé : 52,2 % sur la semaine de test, 50,2 % sur les mois anciens (seuil 52,1 % pour un gain de 92 %).
"""
from __future__ import annotations

from typing import Dict, Optional, Sequence, Tuple

N = 5

# (setup, sens, couleurs, gagnés, perdus sur le mois d'apprentissage)
_ROWS = (
    ("UG1", "PUT", "RDRVR", 63, 51),
    ("UG1", "PUT", "DRRVR", 61, 45),
    ("UG2", "CALL", "DVRDV", 99, 75),
    ("UG2", "CALL", "DVDVV", 27, 20),
    ("UG2", "CALL", "DRDVV", 58, 40),
    ("UG2", "CALL", "DRDRV", 42, 28),
    ("UG2", "CALL", "RDVRV", 115, 80),
    ("UG10", "CALL", "RVDDV", 27, 18),
    ("UG10", "CALL", "RVVDV", 119, 93),
    ("UG10", "CALL", "RVRDV", 133, 103),
    ("UG10", "CALL", "DDVVV", 30, 22),
    ("UG10", "CALL", "RDVRV", 126, 84),
    ("UG10", "CALL", "DDRRV", 21, 16),
    ("UG10", "PUT", "RVDDR", 27, 19),
    ("UG10", "PUT", "RDRDR", 28, 15),
    ("UG10", "PUT", "RVRDR", 127, 95),
    ("UG10", "PUT", "VDDRR", 24, 19),
    ("R1", "CALL", "DVDRV", 37, 27),
    ("R1", "CALL", "DDRRV", 24, 18),
    ("R5", "CALL", "RVRRD", 26, 19),
    ("R5", "CALL", "VRRRD", 22, 16),
    ("R6", "PUT", "VVRVD", 30, 23),
    ("R7", "CALL", "VVVVR", 110, 88),
    ("R7", "CALL", "DRVVR", 22, 14),
    ("R10", "PUT", "DVRRV", 34, 16),
    ("R10", "PUT", "RRRRV", 116, 87),
    ("R11", "CALL", "VVVVR", 119, 89),
    ("R11", "CALL", "VRVVR", 32, 25),
    ("R12", "PUT", "DRVRV", 19, 15),
    ("R13", "CALL", "VDRVR", 34, 25),
    ("R13", "CALL", "RDRVR", 28, 20),
    ("R14", "PUT", "VVDRV", 24, 17),
    ("R14", "PUT", "VVVRV", 83, 67),
    ("R15", "CALL", "RVVDR", 22, 8),
    ("R15", "CALL", "RRVDR", 40, 23),
    ("R15", "CALL", "VVRDR", 27, 22),
    ("R15", "CALL", "VRRVR", 65, 52),
    ("R15", "CALL", "RRRVR", 36, 25),
    ("R15", "CALL", "VDVRR", 23, 13),
    ("R15", "CALL", "RDRRR", 18, 14),
    ("R16", "PUT", "VRDVV", 42, 20),
    ("R16", "PUT", "VDVVV", 19, 13),
    ("R16", "PUT", "DVVVV", 20, 16),
    ("R16", "PUT", "VDRVV", 27, 13),
    ("R16", "PUT", "DVRVV", 27, 19),
    ("R16", "PUT", "RVVRV", 65, 50),
    ("R16", "PUT", "RRVRV", 56, 30),
    ("R16", "PUT", "RVRRV", 19, 15),
    ("R22", "PUT", "VRVRV", 21, 16),
    ("R29", "CALL", "RDRVR", 25, 16),
    ("Q3", "PUT", "DRVRV", 29, 22),
    ("Q3", "PUT", "RRVRV", 147, 110),
    ("Q4", "CALL", "VDDRV", 91, 67),
    ("Q5", "PUT", "DRRRV", 28, 22),
    ("Q5", "PUT", "RRRRV", 140, 108),
    ("Q15", "PUT", "VVDVV", 21, 12),
    ("Q15", "PUT", "RVDVV", 17, 13),
    ("Q15", "PUT", "RDVVV", 46, 34),
    ("Q15", "PUT", "DVVVV", 38, 27),
    ("Q15", "CALL", "VRRDR", 18, 14),
    ("Q15", "CALL", "DVRRR", 25, 20),
    ("Q15", "CALL", "DRRRR", 33, 27),
    ("Q17", "PUT", "RRRRV", 64, 50),
    ("Q25", "CALL", "VDDRV", 19, 14),
    ("Q26", "CALL", "VVVRR", 40, 23),
    ("SR1", "CALL", "VVDDV", 26, 20),
    ("SR1", "CALL", "VDVDV", 26, 16),
    ("SR1", "CALL", "RDVDV", 39, 29),
    ("SR1", "CALL", "VRVDV", 162, 131),
    ("SR1", "CALL", "RVRDV", 176, 140),
    ("SR1", "CALL", "DDVVV", 25, 20),
    ("SR1", "CALL", "DRDRV", 22, 18),
    ("SR1", "CALL", "VDRRV", 165, 125),
    ("SR2", "PUT", "RRDDR", 29, 17),
    ("SR2", "PUT", "VDRDR", 39, 18),
    ("SR2", "PUT", "RVRDR", 159, 125),
    ("SR2", "PUT", "RDDVR", 48, 32),
    ("SR2", "PUT", "DRDVR", 24, 18),
    ("SR2", "PUT", "RRDVR", 180, 139),
    ("SR2", "PUT", "VDVVR", 149, 116),
    ("EMA_BUY", "CALL", "RVRVD", 64, 49),
    ("EMA_BUY", "CALL", "VRRVD", 36, 29),
    ("EMA_BUY", "CALL", "VVDDV", 25, 19),
    ("EMA_BUY", "CALL", "VDVDV", 18, 14),
    ("EMA_BUY", "CALL", "VVRDV", 99, 79),
    ("EMA_BUY", "CALL", "RVRDV", 154, 124),
    ("EMA_BUY", "CALL", "RDDRV", 23, 18),
    ("EMA_BUY", "CALL", "DVDRV", 25, 19),
    ("EMA_BUY", "CALL", "RDVRV", 174, 142),
    ("EMA_BUY", "CALL", "RVDVR", 18, 13),
    ("EMA_BUY", "CALL", "RDVVR", 27, 21),
    ("EMA_BUY", "CALL", "DRVVR", 19, 15),
    ("EMA_BUY", "CALL", "VRVVR", 61, 44),
    ("EMA_BUY", "CALL", "VRRVR", 33, 24),
    ("EMA_SELL", "PUT", "RRVRD", 30, 24),
    ("EMA_SELL", "PUT", "DVRRD", 21, 15),
    ("EMA_SELL", "PUT", "RVRRD", 73, 57),
    ("EMA_SELL", "PUT", "RRRRD", 30, 24),
    ("EMA_SELL", "PUT", "RDVDR", 27, 19),
    ("EMA_SELL", "PUT", "RDDVR", 19, 15),
    ("EMA_SELL", "PUT", "VDVVR", 32, 26),
    ("EMA_SELL", "PUT", "VVVVR", 57, 44),
    ("EMA_SELL", "PUT", "DDRRR", 35, 22),
)
SCHEMAS: Dict[Tuple[str, str, str], Tuple[int, int]] = {(s, d, c): (w, l) for s, d, c, w, l in _ROWS}


def colors(cs: Sequence) -> Optional[str]:
    """Couleurs des 5 dernières bougies, comme pobot.analyse_schemas.encode."""
    if len(cs) < N:
        return None
    out = []
    for c in cs[-N:]:
        body, rng = c.close - c.open, c.high - c.low
        out.append("D" if abs(body) <= 0.1 * rng + 1e-12 else ("V" if body > 0 else "R"))
    return "".join(out)


def best_match(setups: Sequence[str], direction: str, cs: Sequence) -> Optional[Tuple[str, str, float]]:
    """Meilleur schéma retenu reconnu sur la bougie : (setup, couleurs, réussite sur le mois), sinon None."""
    col = colors(cs)
    if col is None:
        return None
    hits = [(w / (w + l), s) for s in setups for w, l in [SCHEMAS.get((s, direction, col), (0, 0))] if w + l]
    if not hits:
        return None
    rate, s = max(hits)
    return s, col, rate
