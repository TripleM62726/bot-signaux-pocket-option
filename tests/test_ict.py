"""Stratégie ICT-SMC : une configuration d'école est détectée, et chaque condition retirée l'annule."""
from pobot import ict
from pobot.candles import Candle


def base():
    """Achat d'école : creux à 98, balayage à 97,5, impulsion au-dessus du sommet, retour dans la zone, rejet."""
    bars = [(100, 100.3, 99.7, 100.1) if i % 2 else (100.1, 100.4, 99.8, 100) for i in range(128)]
    bars += [(100, 100.1, 99.2, 99.3), (99.3, 99.4, 98, 98.6), (98.6, 99.2, 98.5, 99.1), (99.1, 99.9, 99, 99.6),  # creux à 98
             (99.6, 100.0, 99.5, 99.8), (99.8, 99.9, 99.2, 99.3), (99.3, 99.4, 98.8, 98.9),  # sommet à 100
             (98.9, 99, 98.4, 98.5), (98.5, 98.6, 97.5, 98.3),  # balayage du creux
             (98.3, 100.7, 98.2, 100.6),  # impulsion : casse le sommet
             (100.6, 101.0, 99.6, 100.8),  # laisse le vide 98,6 - 99,6
             (100.8, 100.9, 100.2, 100.3), (100.3, 100.4, 99.8, 100.0),  # correction qui faiblit
             (100.0, 100.3, 99.0, 100.25)]  # entre dans la zone, rejet
    pad = [(100, 100.3, 99.7, 100.1) if i % 2 else (100.1, 100.4, 99.8, 100) for i in range(ict.WINDOW - len(bars))]
    return pad + bars


def candles(bars, mirror=False):
    if mirror:
        bars = [(200 - o, 200 - l, 200 - h, 200 - c) for o, h, l, c in bars]
    return [Candle(i * 60, *b) for i, b in enumerate(bars)]


def test_achat_et_vente():
    sig = ict.ict_signal(candles(base()))
    assert (sig.direction, sig.setups) == ("CALL", ["ICT"]) and sig.ts == (ict.WINDOW - 1) * 60
    assert ict.ict_signal(candles(base(), mirror=True)).direction == "PUT"


def test_zone_dans_le_bon_sens():
    for mirror in (False, True):
        f = ict.pick(ict.find(candles(base(), mirror)))
        assert f.low < f.high and 90 < f.low and f.high < 110


def without(i, bar):
    bars = base()
    bars[i] = bar
    return ict.ict_signal(candles(bars))


def test_chaque_condition_compte():
    assert without(-6, (98.5, 98.6, 98.2, 98.3)) is None  # pas de balayage : le creux à 98 tient
    assert without(-4, (100.6, 101.0, 98.5, 100.8)) is None  # pas de vide, zone déjà revisitée
    assert without(-1, (100.0, 100.3, 99.9, 100.25)) is None  # le prix n'est pas revenu dans la zone
    assert without(-1, (100.0, 100.1, 98.0, 98.1)) is None  # clôture faible, sous la zone


def test_sans_cassure_de_structure():
    bars = base()
    bars[-5:-1] = [(98.3, 99.8, 98.2, 99.7), (99.7, 99.95, 99.4, 99.9), (99.9, 99.95, 99.5, 99.6), (99.6, 99.7, 99.45, 99.5)]
    bars[-1] = (99.5, 99.7, 98.5, 99.65)  # retour dans la zone et rejet, mais le sommet à 100 n'a jamais cassé
    assert ict.ict_signal(candles(bars)) is None
    bars[-4] = (99.7, 100.2, 99.4, 100.1)  # même scénario avec la cassure
    assert ict.ict_signal(candles(bars)).direction == "CALL"


def test_historique_court_ou_troue():
    cs = candles(base())
    assert ict.find(cs[1:]) == []
    assert ict.find([Candle(c.ts - 60 * (i < 50), c.open, c.high, c.low, c.close) for i, c in enumerate(cs)]) == []


def test_contradiction_ignoree():
    f = ict.pick(ict.find(candles(base())))
    g = ict.Found("PUT", f.zone, f.low, f.high, f.strength, f.depth, f.signs, f.age)
    assert ict.pick([f, g]) is None


def test_message_image_et_menu(tmp_path):
    from pobot import ui
    from pobot.image import render_signal
    from pobot.live import Timing
    cs = candles(base())
    sig = ict.ict_signal(cs)
    text = ui.signal("EURUSD_otc", sig, 60, 1, [None], Timing.of(sig, 60, 10), sig.ts + 61, payout=92)
    assert "order block" in text or "FVG" in text
    assert "Faiblesse des bougies : rejet, reprise, faux passage" in text
    assert render_signal(cs, "CALL", "EURUSD_otc", 60, sig.setups, zone=sig.zone, path=str(tmp_path / "s.png"))
    assert set(ui.MODE_BUTTONS) == set(ui.MODE_INFO) and "ict" in ui.MODE_BUTTONS
    assert "Reaction Sniper" in ui.mode_switched("ict") and "51,9 %" not in ui.mode_switched("ict")
