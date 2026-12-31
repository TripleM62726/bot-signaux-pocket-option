"""Setups A et B recalculés naïvement à partir des bougies, absence de regard sur le futur, symétrie, hasard à 50 %."""
from pobot.analyse_reaction_sniper import calls, mirror, prepare, regime, result, signals
from pobot.candles import Candle

from test_smc_sniper import walk


def alive(cs, atr, end, high):
    """Pivots connus et jamais franchis en clôture, vus par la bougie `end` (exclue)."""
    out = []
    for j in range(max(60, end - 100), end - 3):
        v = [c.high if high else -c.low for c in cs[j - 3: j + 4]]
        s = 1 if high else -1
        if v[3] >= max(v[:3]) and v[3] > max(v[4:]) and all(
                s * cs[q].close <= v[3] + .15 * atr[q] for q in range(j + 3, end)):
            out.append((j, s * v[3]))
    return out


def groups(pv, tol):
    for _, p in pv:
        g = [q for q in pv if abs(q[1] - p) <= tol]
        if len(g) >= 2:
            yield g


def naive_a(cs, d, i):
    s, c, b = i - 1, cs[i], cs[i - 1]
    atr, rsi = d["atr"], d["rsi"]
    if regime(d, i) != "RANGE" or not .7 <= d["ratio"][i] <= 2 or c.close <= max(c.open, b.close) or rsi[i] <= rsi[s]:
        return False
    if b.range == 0 or b.lower_wick < .5 * b.range:
        return False
    hit = [(min(q[1] for q in g), max(q[0] for q in g)) for g in groups(alive(cs, atr, s, False), .15 * atr[s])]
    hit = [h for h in hit if b.low < h[0] < b.close]
    return bool(hit) and (min(rsi[s - 4: s + 1]) < 30 < rsi[i] or rsi[s] > rsi[min(hit)[1]])


def test_setup_a_naif():
    total = 0
    for seed in range(45):
        cs = walk(5000, seed)
        d = prepare(cs)
        got = [i for i, s in calls(d) if s == "A" and i > 170]
        assert got == [i for i in range(171, len(cs)) if naive_a(cs, d, i)]
        total += len(got)
    assert total > 5


def test_setup_b_regles():
    total = 0
    for seed in range(4):
        cs = walk(4000, seed)
        d = prepare(cs)
        for i, s in calls(d):
            if s != "B" or i <= 170:
                continue
            total += 1
            assert regime(d, i) == "UP" and d["rsi"][i] > 50 and d["e20"][i] > d["e50"][i] and cs[i].green
            assert any(
                cs[b].close - cs[b].open >= .6 * cs[b].range and cs[b].close > lv + t >= cs[b - 1].close
                and min(c.low for c in cs[max(b + 1, i - 1): i + 1]) <= lv + t and cs[i].close > lv
                and all(c.close >= lv - t for c in cs[b + 1: i + 1])
                for b in range(i - 10, i) for t in [.15 * d["atr"][b]]
                for lv in [max(q[1] for q in g) for g in groups(alive(cs, d["atr"], b, True), t)])
    assert total > 5


def test_pas_de_futur_et_symetrie():
    cs = walk(3000, 9)
    d = prepare(cs)
    full = signals(d, mirror(d))
    for cut in (1000, 1777, 2500):
        e = prepare(cs[:cut])
        assert signals(e, mirror(e)) == [s for s in full if s[0] < cut]
    inv = prepare([Candle(c.ts, 200 - c.open, 200 - c.low, 200 - c.high, 200 - c.close) for c in cs])
    flipped = signals(inv, mirror(inv))
    # arrondis flottants près : au plus un signal limite de différence
    assert len(set((i, -k, s) for i, k, s in flipped) ^ set(full)) <= 1


def test_hasard():
    win = n = 0
    for seed in range(12):
        cs = walk(6000, 100 + seed)
        d = prepare(cs)
        for i, k, _ in signals(d, mirror(d), regime=False, rsi=False, touches=1):
            r = result(d["ts"], d["cl"], i, k, 3)
            if r:
                n, win = n + 1, win + (r > 0)
    assert n > 500 and abs(win / n - .5) < 2.6 * .5 / n ** .5
