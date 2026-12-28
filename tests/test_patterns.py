import random

from pobot.candles import Candle
from pobot.context import Context, Settings
from pobot.engine import scan
from pobot.patterns import SETUPS_BY_ID, colors


def C(o, c, hi=None, lo=None, ts=0):
    return Candle(ts, o, hi if hi is not None else max(o, c) + 0.1, lo if lo is not None else min(o, c) - 0.1, c)


def seq(*pairs):
    return [C(o, c, ts=i * 60) for i, (o, c) in enumerate(pairs)]


UP = Context(atr=1.0, trend_small=1, trend_big=1, touch_tol=0.15)
DOWN = Context(atr=1.0, trend_small=-1, trend_big=-1, touch_tol=0.15)


def det(sid, cs, ctx=UP):
    return SETUPS_BY_ID[sid].detect(cs, ctx)


def test_colors():
    assert colors(seq((1, 2), (2, 1))) == "GR"


def test_r3_exhaustion():
    cs = seq((10, 9), (9, 8.5), (8.5, 8), (8, 6))  # 1 + 0.5 + 0.5 = 2 = B4
    assert det("R3", cs) == "CALL"
    assert det("R3", seq((10, 9), (9, 8.5), (8.5, 8), (8, 7.5))) is None


def test_ug5_engulf():
    cs = seq((1, 2), (2, 3), (3, 4), (4, 3.5), (3.5, 3), (3, 2.5), (2.4, 4.2))
    assert det("UG5", cs) == "CALL"


def test_ug6_ug7():
    assert det("UG6", seq((2, 1), (1, 2), (2, 1), (1, 2), (2, 1), (1, 0.5), (0.5, 1))) == "CALL"
    assert det("UG7", seq((1, 2), (2, 1), (1, 2), (2, 1), (1, 2), (2, 3), (3, 2))) == "PUT"


def test_r1_breakout_on_level():
    ctx = Context(atr=1.0, trend_small=1, trend_big=1, levels=[10.0], touch_tol=0.15)
    cs = seq((10.2, 9.8), (9.8, 10.5))
    assert det("R1", cs, ctx) == "CALL"
    assert det("R1", cs, Context(atr=1.0, trend_small=-1, trend_big=-1, levels=[10.0])) is None


def test_r21_half_rejection():
    cs = [C(10, 12, 12.2, 9.8), C(12, 11, 12.1, 9.5)]  # nouveau plus bas, clôture au milieu de B1
    assert det("R21", cs) == "CALL"


def test_sequences_enter_on_the_last_letter():
    for tail in ("GRR", "RGR", "GGR"):  # GRRG, RGRG, GGRG : achat avant la dernière bougie
        assert det("SEQ_BULL", colored(tail)) == "CALL" and det("SEQ_BEAR", colored(tail)) is None
    for tail in ("RGG", "GRG", "RRG"):
        assert det("SEQ_BEAR", colored(tail)) == "PUT" and det("SEQ_BULL", colored(tail)) is None
    assert det("SEQ_BULL", colored("RRR")) is None and det("SEQ_BEAR", colored("GGG")) is None


def colored(text):
    return seq(*((1, 2) if x == "G" else (2, 1) for x in text))


def _random_walk(n, seed=1):
    rnd = random.Random(seed)
    p, out = 1.1, []
    for i in range(n):
        o = p
        c = o + rnd.gauss(0, 0.0005)
        out.append(Candle(i * 60, o, max(o, c) + abs(rnd.gauss(0, 0.0002)), min(o, c) - abs(rnd.gauss(0, 0.0002)), c))
        p = c
    return out


def test_scan_runs_and_contradictions_are_dropped():
    cs = _random_walk(400)
    s = Settings()
    found = [scan(cs[: i + 1], s) for i in range(s.min_history, len(cs))]
    sigs = [f for f in found if f]
    assert sigs, "le moteur devrait produire des signaux sur 180 bougies"
    for f in sigs:
        assert f.direction in ("CALL", "PUT") and f.setups


def test_image(tmp_path):
    from pobot.image import render_signal
    cs = _random_walk(60)
    for d in ("CALL", "PUT"):
        p = render_signal(cs, d, "EURUSD_otc", 60, ["R3", "SEQ_BULL"], level=cs[-1].close, path=str(tmp_path / f"{d}.png"))
        assert (tmp_path / f"{d}.png").stat().st_size > 5000


def test_timer_and_countdown():
    import asyncio, time
    from pobot.engine import Signal
    from pobot import ui
    from pobot.live import Timing, countdown
    from pobot.ui import timer_line

    now = int(time.time())
    sig = Signal(now - 60, "CALL", ["R3"])  # la bougie signal vient de se fermer
    t = Timing.of(sig, 60, 3)
    assert t.entry_start == now and t.deadline == now + 3 and t.expiry == now + 60
    assert "ENTRE MAINTENANT" in timer_line(t, now)
    assert "TROP TARD" in timer_line(t, now + 5)
    text = ui.signal("EURUSD_otc", sig, 60, 1, [None], t, now, payout=92)
    assert text.startswith("🟢 <b>BUY") and "EUR/USD OTC" in text and "⏱" in text and "92 %" in text
    assert "non validée" in text and "<b>" not in ui.plain(text)
    from pobot.stats import SetupScore
    known = lambda w: ui.signal("EURUSD_otc", sig, 60, 1, [SetupScore("R3", w, 900, "marché", True)], t, now, payout=92)
    assert "R3 50,3 %" in known(.503) and "plus de 52,1 %" in known(.503) and "démo" not in known(.56)

    few = ui.signal("EURUSD_otc", sig, 60, 1, [SetupScore("R18", .564, 234, "global", False)], t, now, payout=92)
    assert "Trop peu de trades" in few

    class FakeNotifier:
        def __init__(self):
            self.edits = []

        def edit_text(self, mid, text):
            self.edits.append(text)

    n = FakeNotifier()
    asyncio.run(countdown(n, 1, lambda ts: timer_line(t, ts), t, step=1))
    assert n.edits and "TROP TARD" in n.edits[-1]


def test_recorder(tmp_path):
    import zipfile
    from pobot.candles import Candle, load_csv
    from pobot.recorder import Recorder
    rec = Recorder(str(tmp_path / "rec"), 60)
    cs = [Candle(1_700_000_000 + 60 * i, 1.0, 1.1, 0.9, 1.05) for i in range(5)]
    assert rec.add_candles("EURUSD_otc", cs[:3]) == 3
    assert rec.add_candles("EURUSD_otc", cs) == 2  # pas de doublon
    assert Recorder(str(tmp_path / "rec"), 60).add_candles("EURUSD_otc", cs) == 0  # reprise après redémarrage
    assert [c.ts for c in load_csv(str(tmp_path / "rec" / "EURUSD_otc_60s.csv"))] == [c.ts for c in cs]
    rec.add_result("EURUSD_otc", "CALL", ["R3"], cs[0].ts, 1.0, 1.1, 1)
    z = rec.archive(str(tmp_path / "a.zip"))
    assert sorted(zipfile.ZipFile(z).namelist()) == ["EURUSD_otc_60s.csv", "journal_signaux.csv"]


def test_poclient_parsing():
    from pobot.poclient import parse_candle, ticks_to_candles
    assert parse_candle([1700000000, 1.0, 1.2, 1.3, 0.9]) == (1700000000, 1.0, 1.3, 0.9, 1.2)
    assert parse_candle({"time": 1700000000000, "open": 1, "close": 2, "high": 3, "low": 0.5}) == (1700000000, 1, 3, 0.5, 2)
    cs = ticks_to_candles([[60, 1.0], [70, 1.5], [119, 0.8], [120, 1.1]], 60)
    assert cs == [(60, 1.0, 1.5, 0.8, 0.8), (120, 1.1, 1.1, 1.1, 1.1)]


def test_fast_profile_starts_with_95_candles():
    from pobot.context import Settings, build_context
    from pobot.engine import scan
    s = Settings.profile("rapide")
    cs = _random_walk(95)
    assert s.min_history <= 95 and s.ema_big + 5 <= 95
    ctx = build_context(cs, s)
    scan(cs, s, ctx=ctx)  # ne plante pas avec 95 bougies
    assert Settings.profile("complet").min_history == 220


def test_prealert_text_and_journal(tmp_path):
    from pobot.ui import prealert as prealert_text
    from pobot.recorder import Recorder
    assert "PRÉPARE-TOI" in prealert_text("EURUSD_otc", "CALL", 1700000040)
    assert "CONFIRMÉ" in prealert_text("EURUSD_otc", "CALL", 1700000040, "ok")
    assert "ANNULÉ" in prealert_text("EURUSD_otc", "PUT", 1700000040, "ko")
    rec = Recorder(str(tmp_path / "r"), 60)
    rec.add_prealert("EURUSD_otc", "CALL", 1700000000, False)
    assert "non" in open(tmp_path / "r" / "journal_prealertes.csv").read()


# --- Figures des documents : (ouverture, plus haut, plus bas, clôture) ; « y » = lu en pixels vers le bas

def fig(*ohlc):
    return [Candle(i * 60, -o, -h, -l, -c) for i, (o, h, l, c) in enumerate(ohlc)]


def ctx_fig(atr, trend=0, level=None):
    return Context(atr=atr, trend_small=trend, trend_big=trend, levels=[] if level is None else [-level], touch_tol=0.15 * atr)


R13_RUN = [(1686, 1646, 1686, 1646), (1645, 1606, 1645, 1606), (1605, 1566, 1605, 1566), (1573, 1521, 1573, 1521)]


def test_r13_needs_red_retest():
    ctx = ctx_fig(45, 1, 1555)
    assert det("R13", fig(*R13_RUN, (1520, 1502, 1560, 1548)), ctx) == "CALL"
    assert det("R13", fig(*R13_RUN, (1521, 1480, 1521, 1481)), ctx) is None  # verte, sans retour au niveau


def test_r15_r16_box_then_return():
    r15 = fig((1554, 1554, 1588, 1588), (1589, 1589, 1625, 1625), (1625, 1586, 1625, 1586), (1593, 1571, 1593, 1571), (1585, 1585, 1644, 1644))
    r16 = fig((344, 304, 344, 304), (304, 264, 304, 264), (262, 222, 262, 222), (222, 222, 266, 266), (267, 267, 311, 311),
              (311, 261, 311, 261), (261, 192, 261, 192))
    assert det("R15", r15, ctx_fig(45)) == "CALL"
    assert det("R16", r16, ctx_fig(45)) == "PUT"
    assert det("R15", r15[2:], ctx_fig(45)) is None  # sans la boîte de départ


def test_r25_r26_body_engulfing_only():
    assert det("R25", fig((229, 207, 310, 292), (293, 193, 293, 193), (197, 175, 241, 223)), ctx_fig(80)) == "CALL"
    assert det("R26", fig((300, 235, 319, 250), (249, 249, 329, 329), (326, 289, 342, 305)), ctx_fig(70)) == "PUT"


def test_ug1_ug2_line_between_pair():
    ug1 = fig((182, 160, 256, 237), (237, 180, 256, 200), (199, 113, 218, 129), (118, 106, 160, 149), (149, 130, 220, 204))
    ug2 = fig((229, 162, 243, 174), (174, 154, 208, 201), (201, 180, 248, 241), (240, 226, 293, 280), (280, 222, 289, 228),
              (228, 180, 234, 208), (208, 154, 221, 165))
    assert det("UG1", ug1, ctx_fig(60)) == "PUT"
    assert det("UG2", ug2, ctx_fig(60)) == "CALL"
    assert det("UG2", ug2[:-1], ctx_fig(60)) is None


def test_quotex_sequences():
    up8 = seq((1, 0), *[(i, i + 1) for i in range(8)])
    down8 = seq((8, 9), *[(9 - i, 8 - i) for i in range(8)])
    assert det("Q1", up8) == "CALL" and det("Q1", down8, DOWN) == "PUT"
    assert det("Q1", up8 + [C(8, 9)]) is None  # seulement à la 8e bougie
    assert det("Q6", seq((2, 1), (1, 2), (2, 1.2))) == "PUT"
    assert det("Q7", seq((2, 1), (1, 2), (2, 3)), Context(atr=1.6, trend_small=0, trend_big=0)) == "PUT"
    assert det("Q8", seq((1, 2), (2, 1), (1, 0)), Context(atr=1.6, trend_small=0, trend_big=0)) == "CALL"


def test_quotex_levels_and_wicks():
    flat = Context(atr=1.0, trend_small=0, trend_big=0, levels=[12.05], touch_tol=0.15)
    assert det("Q2", seq((10, 11), (11, 12), (12, 11.2)), flat) == "PUT"
    assert det("Q3", [C(10, 12), C(12, 10.5), C(10.5, 12, lo=9.5)], flat) == "PUT"
    assert det("Q4", [C(11, 10, lo=9), C(10, 11)], flat) == "CALL"
    assert det("Q4", seq((11, 10), (10, 11)), flat) is None
    assert det("Q5", [C(14, 12, lo=11), C(12, 11, hi=12.6, lo=10.4), C(11, 12.3)], flat) == "PUT"
    ggg, rrr = seq((1, 2), (2, 3), (3, 4)), seq((4, 3), (3, 2), (2, 1))
    assert det("Q9", ggg + [C(4, 3, lo=2.4)]) == "CALL"
    assert det("Q10H", rrr + [C(1, 2, hi=2.6)], DOWN) == "PUT" and det("Q10B", rrr + [C(1, 2, hi=2.6)], DOWN) is None
    assert det("Q10B", rrr + [C(1, 2, lo=0.4)], DOWN) == "PUT"


def test_quotex_v_reversal():
    v = seq((9, 10), (10, 9), (9, 8), (8, 7), (7, 6), (6, 7), (7, 8), (8, 9), (9, 10.4))
    assert det("Q15", v) == "PUT"
    assert det("Q15", v[:-1]) is None
    inv = [C(20 - c.open, 20 - c.close) for c in v]
    assert det("Q15", inv) == "CALL"


def test_quotex_continuation():
    base = Context(atr=1.6, trend_small=1, trend_big=1)
    down = Context(atr=1.6, trend_small=-1, trend_big=-1)
    up3 = seq((3, 2), (2, 3), (3, 4), (4, 5))
    assert det("Q16", up3 + [C(5, 4)], base) == "CALL" and det("Q16", up3 + [C(5, 4)], down) is None
    assert det("Q22", up3 + [C(5, 4.6)], base) == "CALL" and det("Q22", up3 + [C(5, 3.5)], base) is None
    dn3 = seq((4, 5), (5, 4), (4, 3), (3, 2))
    assert det("Q17", dn3 + [C(2, 3)], down) == "PUT" and det("Q23", dn3 + [C(2, 2.4)], down) == "PUT"


def test_quotex_big_candle_doji_and_shrinking():
    r = Context(atr=1.6, trend_small=0, trend_big=0, touch_tol=0.1)
    q18 = seq((10, 6), (6, 7), (7, 8), (8, 9), (9, 8))
    assert det("Q18", q18, r) == "PUT"
    assert det("Q19", [C(20 - c.open, 20 - c.close) for c in q18], r) == "CALL"
    assert det("Q25", seq((10, 9.8), (9.8, 8.8), (8.8, 11)), r) == "CALL"
    assert det("Q26", seq((1, 3), (3, 4.5), (4.5, 5.5), (5.5, 4.7), (4.7, 4.6)), r) == "CALL"


def test_hammer_refused_only_where_the_document_says_so():
    from pobot.engine import pattern_ok
    cs = seq((1, 2), (2, 3), (3, 4)) + [C(4, 3.7, lo=2.9)]
    for sid in ("Q9", "Q16", "UG6", "UG7", "R7", "R19", "R21", "R22"):
        assert pattern_ok(cs, SETUPS_BY_ID[sid]), sid
    for sid in ("R1", "R3", "R9", "R25", "R27"):
        assert not pattern_ok(cs, SETUPS_BY_ID[sid]), sid


def test_figures_with_wicks_outside():
    """Figures 19, 27 et 28 de Roodensly : les mèches peuvent dépasser un peu, pas les corps."""
    assert det("R19", [C(8, 10), C(10, 9, hi=10.1), C(9, 9.5, hi=10.2)]) == "CALL"
    assert det("R19", [C(8, 10), C(10, 9, hi=10.1), C(9, 9.5, hi=10.5)]) is None
    box = [C(10, 14), C(13.8, 13, hi=14.6), C(13, 12), C(12, 10.5, lo=9.5), C(10.4, 15)]
    assert det("R27", box) == "CALL"
    assert det("R28", [Candle(c.ts, 20 - c.open, 20 - c.low, 20 - c.high, 20 - c.close) for c in box]) == "PUT"
    assert det("R27", box[:3] + [C(12, 9.5), C(9.4, 15)]) is None  # le corps sort de la boîte


def test_ug10_wick_to_fill():
    assert det("UG10", [C(10, 9.5, lo=8)]) == "PUT" and det("UG10", [C(9.5, 10, hi=11.5)]) == "CALL"
    assert det("UG10", [C(10, 9, lo=8.5)]) is None


def test_market_required_by_document():
    from pobot.engine import detect
    ctx = lambda trend, *lv: Context(atr=1.0, trend_small=trend, trend_big=trend, levels=list(lv), touch_tol=0.15)
    r9, r3 = seq((1, 2), (2, 3), (3.1, 0.5)), seq((10, 9), (9, 8.5), (8.5, 8), (8, 6))
    assert detect(r9, ctx(0), SETUPS_BY_ID["R9"]) == "CALL" and detect(r9, ctx(1), SETUPS_BY_ID["R9"]) is None
    assert detect(r3, ctx(0, 6.5), SETUPS_BY_ID["R3"]) == "CALL" and detect(r3, ctx(0, 20), SETUPS_BY_ID["R3"]) is None
    assert detect(r3, ctx(0, 20), SETUPS_BY_ID["R3"], market=False) == "CALL"  # mode R3 réel : règles du test
    r11 = [C(12, 10), C(10, 9.5, lo=9), C(9.5, 14), C(13.9, 13, lo=12.1)]
    assert detect(r11, ctx(1, 12.1), SETUPS_BY_ID["R11"]) == "CALL" and detect(r11, ctx(-1, 12.1), SETUPS_BY_ID["R11"]) is None


def test_color_sequence_does_not_cancel_a_precise_setup():
    s = Settings.profile("rapide")
    ctx = Context(atr=1.6, trend_small=-1, trend_big=-1, touch_tol=0.15)
    cs = _random_walk(90) + seq((6, 5), (5, 4), (4, 3), (3, 2), (2, 3), (3, 1.8))  # UG4 : vente ; ..RGR : séquence d'achat
    only = lambda *ids: scan(cs, s, ids, ctx=ctx)
    assert only("SEQ_BULL").direction == "CALL" and only("SEQ_BULL", "UG4").setups == ["UG4"]


def test_support_resistance_bounce():
    ctx = Context(atr=1.0, trend_small=0, trend_big=0, levels=[10.0], touch_tol=0.15)
    hist = [C(12, 11, lo=10.1), C(11, 13), C(13, 11, lo=10.05), C(11, 12), C(12, 11)]
    bounce = C(11, 11.6, lo=10.1)
    assert det("SR1", hist + [bounce], ctx) == "CALL"
    assert det("SR1", hist[2:] + [bounce], ctx) is None  # niveau touché une seule fois
    assert det("SR1", hist + [C(11, 11.6, lo=10.9)], ctx) is None  # pas de contact
    mirror = [Candle(c.ts, 20 - c.open, 20 - c.low, 20 - c.high, 20 - c.close) for c in hist + [bounce]]
    assert det("SR2", mirror, ctx) == "PUT"


def test_stochastic_values():
    from pobot.patterns import stochastic
    cs = [Candle(i * 60, i, i + 1, i, i + 1) for i in range(30)]  # clôture toujours au plus haut
    k, d = stochastic(cs)
    assert k == [100.0] * 3 and d == 100.0
    assert stochastic(cs[:10]) is None


def test_ema_cross_with_stochastic(monkeypatch):
    from pobot.patterns import _ema_cross
    down = [(100 - i * 0.2, 99.8 - i * 0.2) for i in range(40)]
    cs = seq(*down, (92, 92.3), (92.3, 92.6), (92.6, 92.9), (92.9, 93.2))
    n = next(i for i in range(41, len(cs) + 1) if _ema_cross(cs[:i]) == 1)
    assert det("EMA_BUY", cs[:n]) == "CALL"
    up = [Candle(c.ts, 200 - c.open, 200 - c.low, 200 - c.high, 200 - c.close) for c in cs[:n]]
    assert det("EMA_SELL", up) == "PUT"
    assert det("EMA_BUY", cs[:n - 1]) is None
    monkeypatch.setattr("pobot.patterns.stochastic", lambda c: ([70, 80, 90], 80))  # déjà en surachat
    assert det("EMA_BUY", cs[:n]) is None


def test_telegram_ui():
    from types import SimpleNamespace as NS
    from pobot import ui
    assert [ui.action(t) for t in ("▶️ Start", "⏸ Stop", "📊 Bilan", "📡 État", "❓ Aide", "/start", "/etat", "bonjour", None)] == \
        ["start", "stop", "bilan", "etat", "aide", "start", "etat", None, None]
    risk = NS(wins=3, losses=2, pnl_pct=0.55)
    hour = {"key": "2026-12-28 23", "n": 5, "w": 3, "l": 2, "assets": {"GBPUSD_otc": [3, 4]}, "setups": {"R12": [3, 5]}}
    text = ui.hourly(hour, risk)
    assert "23 h à 0 h : 60,0 %" in text and "GBP/USD 3/4" in text and text.count("🟩") == 6
    tally = ui.new_tally(1700000000)
    assert "Aucun signal" in ui.report(tally, risk, False)
    for x in (1, 1, -1, 0):
        ui.tally_add(tally, x)
    assert "2 ✅ · 1 ❌ · 1 égalité" in ui.results([("GBPUSD_otc", "PUT", 1)], tally)
    st = ui.status(True, ["R12"], [("GBPUSD_otc", 92), ("AUDCAD_otc", None)], ["0=R11,R1", "22-23=R2"], 5, "1")
    assert "GBP/USD OTC : 92 %" in st and "0 h à 1 h : R11, R1" in st and "22 h à 0 h : R2" in st
    # Balises toujours fermées, sinon Telegram refuse le message
    for t in (text, st, ui.help_text(10), ui.started(True, ["R1"], "1"), ui.switched(False), ui.prealert("X<Y", "PUT", 0)):
        assert isinstance(t, ui.Html) and len(t) < 4096
        for tag in ("b", "i"):
            assert t.count(f"<{tag}>") == t.count(f"</{tag}>")
    assert "X&lt;Y" in ui.prealert("X<Y", "PUT", 0)


def test_notifier_formatting(monkeypatch):
    import json
    from pobot import ui
    from pobot.notify import Notifier
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    calls = []
    n = Notifier()
    monkeypatch.setattr(n, "_http", lambda m, b, c: calls.append((m, json.loads(b))) or {"result": {"message_id": 7}})
    assert n.send("erreur <brute>") == 7 and "parse_mode" not in calls[-1][1]
    n.send(ui.switched(True))
    assert calls[-1][1]["parse_mode"] == "HTML"
    n.send_keyboard(ui.switched(True), silent=True)
    assert calls[-1][1]["disable_notification"] and calls[-1][1]["reply_markup"] == ui.KEYBOARD
    n.delete(7)
    assert calls[-1] == ("deleteMessage", {"chat_id": "1", "message_id": 7})
    n._sent.extend([__import__("time").time()] * 12)
    n.delete(7)  # peu de marge : on ne prend pas la place d'un signal
    assert len(calls) == 4
