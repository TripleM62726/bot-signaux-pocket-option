from pobot.candles import Candle
from pobot.schemas import SCHEMAS, best_match, colors


def c(o, cl, h=None, l=None):
    return Candle(0, o, h if h is not None else max(o, cl), l if l is not None else min(o, cl), cl)


def test_colors_and_match():
    assert len(SCHEMAS) == 103
    cs = [c(1, 0.5), c(1, 1.0, 1.5, 0.5), c(1, 0.5), c(0.5, 1), c(1, 0.5)]  # R D R V R
    assert colors(cs) == "RDRVR"
    m = best_match(["UG1"], "PUT", cs)
    assert m and m[0] == "UG1" and abs(m[2] - 63 / 114) < 1e-9
    assert best_match(["UG1"], "CALL", cs) is None
    assert best_match(["Q6"], "PUT", cs) is None
