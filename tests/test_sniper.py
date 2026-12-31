import random

from pobot.candles import Candle
from pobot.sniper import calls, mirror, prepare, sniper_signal


def test_signal_sur_la_derniere_bougie_comme_le_test():
    """sniper_signal sur chaque préfixe donne exactement les signaux du backtest sur la série entière."""
    random.seed(7)
    cs, p = [], 1.0
    for i in range(1200):
        o = p
        c = o + random.gauss(0, 1) * 4e-4
        cs.append(Candle(i * 60, o, max(o, c) + abs(random.gauss(0, 1)) * 3e-4, min(o, c) - abs(random.gauss(0, 1)) * 3e-4, c))
        p = c
    d = prepare(cs)
    full = {(i, "CALL") for i, _ in calls(d)} | {(i, "PUT") for i, _ in calls(mirror(d))}
    got = set()
    for i in range(150, len(cs)):
        s = sniper_signal(cs[:i + 1])
        if s:
            assert s.setups[0] in ("SNIPER_A", "SNIPER_B")
            got.add((i, s.direction))
    assert got == {x for x in full if x[0] >= 150}
