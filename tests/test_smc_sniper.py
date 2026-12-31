"""La version rapide doit donner les mêmes signaux qu'une relecture naïve du code Pine, sans regarder le futur."""
import random

from pobot.analyse_smc_sniper import DEFAULT, m5_trend, prepare, rsi_wilder, signals
from pobot.candles import Candle


def walk(n, seed):
    rnd, p, out = random.Random(seed), 100.0, []
    for i in range(n):
        steps = [p]
        for _ in range(6):
            steps.append(round(steps[-1] + rnd.gauss(0, .02), 2))
        out.append(Candle(1_750_000_200 + 60 * i, steps[0], max(steps), min(steps), steps[-1]))
        p = steps[-1]
    return out


def naive(cs, min_score=85):
    """Chaque valeur recalculée depuis le début, dans l'ordre exact du script Pine."""
    n = len(cs)
    cl = [c.close for c in cs]
    trend, rsi = m5_trend([c.ts for c in cs], cl), rsi_wilder(cl)

    def pivots(i, high):
        """Dernier pivot connu AVANT la bougie i (confirmé au plus tard en i-1)."""
        for m in range(i - 3, 1, -1):
            v = [(c.high if high else -c.low) for c in cs[m - 2: m + 3]]
            if v[2] >= v[0] and v[2] >= v[1] and v[2] > v[3] and v[2] > v[4]:
                return v[2] if high else -v[2]
        return None
    H, L = [pivots(i, True) for i in range(n)], [pivots(i, False) for i in range(n)]
    up = [L[i] is not None and cs[i].low < L[i] and cs[i].close > L[i] for i in range(n)]
    dn = [H[i] is not None and cs[i].high > H[i] and cs[i].close < H[i] for i in range(n)]
    out, ob = [], {1: None, -1: None}
    for i, c in enumerate(cs):
        rec = {1: any(up[max(0, i - 8): i + 1]), -1: any(dn[max(0, i - 8): i + 1])}
        # la dernière prise doit être AVANT cette bougie : une prise sur la bougie même empêche la cassure
        bos = {1: rec[1] and not up[i] and H[i] is not None and c.close > H[i],
               -1: rec[-1] and not dn[i] and L[i] is not None and c.close < L[i]}
        for s in (1, -1):
            if bos[s]:
                opp = [x for x in cs[max(0, i - 8): i] if s * (x.close - x.open) < 0]
                if opp:
                    ob[s], ob[-s] = (opp[-1].high, opp[-1].low, i), None
        for s in (1, -1):
            b = ob[s]
            if b and ((c.close < b[1] if s == 1 else c.close > b[0]) or i - b[2] > 40):
                ob[s] = None
        if i < 14:
            continue
        ok = c.body <= sum(x.body for x in cs[i - 9: i + 1]) / 10 * 1.5
        for s in (1, -1):
            b = ob[s]
            if not b or bos[s] or not ok or trend[i] != s or s * (rsi[i] - 50) <= 0:
                continue
            if c.low <= b[0] and c.high >= b[1] and s * (c.close - c.open) > 0 and s * (c.close - (b[0] + b[1]) / 2) > 0:
                if 80 + 20 * rec[s] >= min_score:
                    out.append((i, s))
                    ob[s] = None
    return out


def test_same_as_naive():
    total = 0
    for seed in range(6):
        cs = walk(3000, seed)
        data = prepare(cs)
        for m in (80, 85):
            got = [(i, d) for i, d, _ in signals(data, min_score=m)]
            assert got == naive(cs, m)
            total += len(got)
    assert total > 50


def test_no_future():
    cs = walk(4000, 9)
    full = signals(prepare(cs))
    for cut in (2503, 3111, 3777):
        assert signals(prepare(cs[:cut])) == [s for s in full if s[0] < cut]


def test_scores_are_only_80_or_100():
    data = prepare(walk(4000, 3))
    assert {s for _, _, s in signals(data, min_score=75)} <= {80, 100}
    assert signals(data, min_score=85) == signals(data, min_score=100)
    assert DEFAULT["min_score"] == 85


def test_m5_uses_previous_closed_candle():
    cs = walk(3000, 1)
    t = m5_trend([c.ts for c in cs], [c.close for c in cs])
    changes = [i for i in range(1, len(t)) if t[i] != t[i - 1]]
    assert changes and all(cs[i].ts % 300 == 0 for i in changes)
