"""Combinaison « R10 + RSI 21 + Momentum 20 + DI+/DI- 14 » (bouton 🧪 Mode R10 dans Telegram).

Reprise telle quelle du script de recherche (analyse_combinaisons.py, fil « Analyser les premiers résultats OTC »).
Résultat : 60,0 % sur 330 trades sur la période du choix (26/09-27/12/2026), mais 45,3 % sur 298 trades sur la
période de contrôle (30/06-26/09/2026). NON VALIDÉE : à garder sur le démo.
R10 ne donne que des PUT. PUT si, sur la bougie signal clôturée : RSI 21 < 50, Momentum 20 > 0, DI+ 14 > DI- 14.
"""
from __future__ import annotations

from typing import List, Sequence


def smma(values: Sequence[float], n: int) -> List[float]:
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + (v - out[-1]) / n)
    return out


def rsi(closes: Sequence[float], n: int = 21) -> List[float]:
    out, up, down = [50.0], 0.0, 0.0
    for a, b in zip(closes, closes[1:]):
        up += (max(b - a, 0.0) - up) / n
        down += (max(a - b, 0.0) - down) / n
        out.append(50.0 if up + down == 0 else 100 * up / (up + down))
    return out


def combo_ok(cs, direction: str, min_candles: int = 90) -> bool:
    if len(cs) < min_candles:
        return False
    d = 1 if direction == "CALL" else -1
    closes = [c.close for c in cs]
    r = rsi(closes, 21)[-1]
    momentum = closes[-1] - closes[-21]
    pdm, mdm = [0.0], [0.0]
    for p, c in zip(cs, cs[1:]):
        up, dn = c.high - p.high, p.low - c.low
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    di = smma(pdm, 14)[-1] - smma(mdm, 14)[-1]  # signe de DI+ moins DI- (le TR se simplifie)
    return (r - 50) * d > 0 and momentum * d < 0 and di * d < 0


def r10_combo(setups, direction: str, cs) -> bool:
    return "R10" in setups and direction == "PUT" and combo_ok(cs, "PUT")
