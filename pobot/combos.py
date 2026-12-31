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


# ---------------------------------------------------------------- R3 sur le forex réel (bouton 📈 Mode R3)
# Seule piste « tous marchés » qui tient dans le temps : 53,5 % (30/06-26/09/2026, 5 925 trades) et 53,6 %
# (26/09-26/11, 4 184 trades), égalités exclues. Il faut au moins 52,6 % avec un gain de 90 % : marge d'environ 1 point.
# R3 ne donne que des CALL. Jugé seul (scan avec enabled=["R3"]), sur ces 21 paires réelles, gain >= 90 %.
R3_ASSETS = ["AUDCAD", "AUDCHF", "AUDJPY", "AUDUSD", "CADCHF", "CADJPY", "CHFJPY", "EURAUD", "EURCAD", "EURCHF",
             "EURGBP", "EURJPY", "EURUSD", "GBPAUD", "GBPCAD", "GBPCHF", "GBPJPY", "GBPUSD", "USDCAD", "USDCHF",
             "USDJPY"]
R3_MIN_PAYOUT = 90


def market_alive(cs, tf: int = 60) -> bool:
    """Comme dans le test : écarte un marché fermé ou figé (bougie signal plate, plus de 3 bougies plates sur 30,
    ou une bougie manquante dans les 10 dernières)."""
    if len(cs) < 30 or cs[-1].high == cs[-1].low:
        return False
    if sum(1 for c in cs[-30:] if c.high == c.low) > 3:
        return False
    last10 = cs[-10:]
    return all(b.ts - a.ts == tf for a, b in zip(last10, last10[1:]))


def r3_real(asset: str, setups, direction: str, cs, tf: int = 60) -> bool:
    return asset in R3_ASSETS and "R3" in setups and direction == "CALL" and market_alive(cs, tf)


MIN_CLARITY = 0.55  # netteté minimale d'une figure pour qu'un signal parte (demande de Mike, 30/12)

# Setups dont la bougie signal doit être PETITE (doji, toupie, petite bougie de pause) ou à LONGUE MÈCHE :
# pour eux, une figure nette = peu de corps, et la taille de la bougie ne compte pas.
SMALL_LAST = {"R5", "R6", "R11", "R12", "Q22", "Q23", "Q26"}
WICK_LAST = {"UG10", "Q3", "Q9", "Q10H", "Q10B", "SR1", "SR2", "R21", "R22"}


def _setup_clarity(sid: str, body: float, size: float) -> float:
    if sid in SMALL_LAST or sid in WICK_LAST:
        return 0.8 * (1 - body)  # figure nette = corps petit devant la bougie (doji, toupie ou longue mèche)
    return 0.5 * body + 0.3 * size  # figure nette = corps franc et bougie au moins aussi grande que la moyenne


def clarity(cs, setups, tf: int = 60) -> float:
    """Netteté de la figure sur la bougie signal (0 à 1), selon ce que CHAQUE setup demande (corps franc pour
    une cassure ou une englobante, petit corps pour un doji ou une longue mèche), + 0,2 si plusieurs setups sont
    d'accord ; 0 si le marché est figé. Sert à choisir, parmi les marchés qui montrent un setup à la même bougie,
    celui qui le représente le mieux."""
    if len(cs) < 16 or not market_alive(cs, tf):
        return 0.0
    last = cs[-1]
    rng = last.high - last.low
    if rng <= 0:
        return 0.0
    body = abs(last.close - last.open) / rng
    avg = sum(c.high - c.low for c in cs[-15:-1]) / 14
    size = min(1.0, rng / avg) if avg > 0 else 0.0
    agree = min(1.0, len(setups) / 2)
    best = max((_setup_clarity(sid, body, size) for sid in setups), default=0.0)
    return round(best + 0.2 * agree, 3)


def r26_filter(cs) -> bool:
    """Filtre de Mike sur R26 (31/12), même règle que pobot/analyse_filtre_r26.py (« PRINCIPAL ») :
    la bougie qui suit la grande rouge (B2) clôture au plus au milieu du corps de B2, et ses deux mèches
    réunies font au plus la moitié de la bougie. Testé : ~54 % sur juillet-décembre 2026, mais 49,7 à 50,4 %
    sur l'année d'avant : NON validé."""
    if len(cs) < 2:
        return False
    b2, b3 = cs[-2], cs[-1]
    body2 = abs(b2.close - b2.open)
    rng3 = b3.high - b3.low
    if body2 <= 0 or rng3 <= 0:
        return False
    sign = 1 if b2.close < b2.open else -1
    back = sign * (b3.close - b2.close) / body2
    wick = 1 - abs(b3.close - b3.open) / rng3
    return back <= 0.5 and wick <= 0.5
