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


def test_sequences():
    assert det("SEQ_BULL", seq((0, 1), (1, 2), (2, 1), (1, 0.5), (0.5, 1))) == "CALL"  # ..GRRG
    assert det("SEQ_BEAR", seq((0, 1), (1, 0), (0, 1), (1, 2), (2, 1))) == "PUT"  # ..RGGR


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
    from pobot.live import DayRisk, Timing, caption, countdown, timer_line

    now = int(time.time())
    sig = Signal(now - 60, "CALL", ["R3"])  # la bougie signal vient de se fermer
    t = Timing.of(sig, 60, 3)
    assert t.entry_start == now and t.deadline == now + 3 and t.expiry == now + 60
    assert "ENTRE MAINTENANT" in timer_line(t, now)
    assert "TROP TARD" in timer_line(t, now + 5)
    risk = DayRisk(1, 0.85, 10)
    risk.roll()
    assert "⏱" in caption("EURUSD_otc", sig, 60, risk, [None], t, now)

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
    from pobot.live import prealert_text
    from pobot.recorder import Recorder
    assert "PRÉPARE-TOI" in prealert_text("EURUSD_otc", "CALL", 1700000040)
    assert "CONFIRMÉ" in prealert_text("EURUSD_otc", "CALL", 1700000040, "ok")
    assert "ANNULÉ" in prealert_text("EURUSD_otc", "PUT", 1700000040, "ko")
    rec = Recorder(str(tmp_path / "r"), 60)
    rec.add_prealert("EURUSD_otc", "CALL", 1700000000, False)
    assert "non" in open(tmp_path / "r" / "journal_prealertes.csv").read()
