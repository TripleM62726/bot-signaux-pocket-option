import pytest

from pobot.candles import Candle, load_csv
from pobot.otcharts import ApiError, clean_key, clock_offset, merge, missing_bars, to_utc

NOW = 1_800_000_030  # 30 s après l'ouverture d'une bougie


def row(ts):
    return {"time": ts, "open": 1, "high": 2, "low": 0.5, "close": 1.5}


def test_heure_pocket_option_ramenee_en_utc_et_bougie_en_cours_exclue():
    current = NOW - 30
    got = to_utc([row(current + 7200), row(current - 60 + 7200)], 60, NOW)
    assert [c.ts for c in got] == [current - 60]


def test_decalage():
    assert clock_offset(NOW - 30, NOW) == 0
    assert clock_offset(NOW - 30 + 7200, NOW) == 7200
    for bad in (NOW - 7200, NOW + 7200 - 1500):
        with pytest.raises(ApiError):
            clock_offset(bad, NOW)


def test_fusion_sans_doublon(tmp_path):
    p = str(tmp_path / "X_otc_60s.csv")
    merge(p, [Candle(0, 1, 1, 1, 1), Candle(60, 1, 1, 1, 1)])
    merge(p, [Candle(60, 1, 2, 1, 2), Candle(240, 1, 1, 1, 1)])
    got = load_csv(p)
    assert [c.ts for c in got] == [0, 60, 240]
    assert got[1].close == 2
    assert missing_bars(got, 60) == 2


def test_cle_copiee_avec_du_texte():
    assert clean_key("Compte\n\nFrançais\n\notc_live_aB3-x_9\n") == "otc_live_aB3-x_9"
    for bad in ("", "Français", "otc_live_a otc_live_b"):
        with pytest.raises(ApiError):
            clean_key(bad)
