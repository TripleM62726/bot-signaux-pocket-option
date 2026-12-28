import random

from pobot.analyse_confluence import MA_PAIRS, breakout, indicators, rsi
from pobot.candles import Candle
from pobot.context import Context


def walk(n, seed=1, drift=0.0):
    rnd, p, out = random.Random(seed), 100.0, []
    for i in range(n):
        o, p = p, p + rnd.gauss(drift, 1)
        out.append(Candle(i * 60, o, max(o, p) + 0.2, min(o, p) - 0.2, p))
    return out


def test_pas_de_regard_vers_le_futur():
    cs = walk(400)
    full = indicators(cs)
    for i in (150, 233, 320):
        part = indicators(cs[:i + 1])
        assert all(part[k][i] == full[k][i] for k in full)


def test_votes_en_tendance():
    up, down = (indicators(walk(300, drift=d)) for d in (2.0, -2.0))
    for k in ["mom", "alli"] + [f"ma{f}/{s}" for f, s in MA_PAIRS]:
        assert sum(up[k][100:]) > 180 and sum(down[k][100:]) < -180


def test_rsi_bornes():
    assert rsi([1, 2, 3, 4])[-1] == 100 and rsi([4, 3, 2, 1])[-1] == 0


def test_cassure():
    base = []
    for i in range(60):  # deux visites distinctes de la résistance 110
        h = 110.0 if i in (20, 40) else 105.0
        base.append(Candle(i * 60, 103, h, 101, 104))
    ctx = Context(atr=1, trend_small=0, trend_big=0, levels=[110.0], touch_tol=0.15)
    assert breakout(base + [Candle(3600, 109, 111.2, 108.9, 111)], ctx) == 1
    assert breakout(base + [Candle(3600, 109, 109.8, 108.9, 109.5)], ctx) == 0
