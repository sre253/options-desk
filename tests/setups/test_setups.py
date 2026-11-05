import numpy as np
import pandas as pd
import pytest

from desk.ta.indicators import features
from desk.setups.candidates import Candidate, enumerate_candidates, scan
from desk.setups.filters import FILTER_SETS, FILTERS
from desk.setups.registry import SETUPS

NAMES = {
    "double_bottom", "triple_bottom", "double_top", "triple_top", "range_condor", "range_floor",
    "range_ceiling", "breakout_up", "breakdown", "cup_handle", "hammer_support", "star_resistance",
    "bb_lower", "bb_upper", "golden_cross", "death_cross",
}
MT = {"bounce_atr": 3.0, "near_atr": 2.0}
RNG = {"range_bars": 80, "min_height_atr": 3.0}


def path(knots, n=None):
    xs, ys = zip(*knots)
    n = n or xs[-1] + 1
    return np.interp(np.arange(n), xs, ys)


def fires(name, df, params, start=0):
    spec = SETUPS[name]
    return [s for i in range(start, len(df)) if (s := spec.detect(df, i, "TST", params))]


def last(name, df, params):
    sig = SETUPS[name].detect(df, len(df) - 1, "TST", params)
    assert sig is not None
    return sig


def test_registry_names_exact():
    assert set(SETUPS) == NAMES


def test_double_and_triple_bottoms_and_tops(make_df):
    s = last("double_bottom", make_df(path([(0, 108), (30, 100.5), (40, 108), (50, 101.3), (55, 102)])), MT)
    assert (s.direction, s.structure, s.ceiling) == ("bull", "put_credit", None)
    assert s.floor == pytest.approx(100.4)
    assert s.invalid_below == pytest.approx(s.floor - 0.5 * s.atr) and s.atr > 0

    s = last("triple_bottom", make_df(path([(0, 108), (20, 100.5), (40, 108), (60, 100.7), (80, 108),
                                          (100, 100.6), (105, 101.5)])), MT)
    assert (s.direction, s.structure) == ("bull", "put_credit")

    two = path([(0, 92), (20, 99.5), (40, 92), (60, 99.3), (65, 98.5)])
    s = last("double_top", make_df(two), MT)
    assert (s.direction, s.structure, s.floor) == ("bear", "call_credit", None)
    assert s.invalid_above == pytest.approx(s.ceiling + 0.5 * s.atr)
    assert SETUPS["triple_top"].detect(make_df(two), len(two) - 1, "TST", MT) is None
    three = path([(0, 92), (20, 99.5), (40, 92), (60, 99.3), (80, 92), (100, 99.4), (105, 98.5)])
    assert last("triple_top", make_df(three), MT).structure == "call_credit"


def _range_closes(n=100):
    return 105 + 5 * np.sin(2 * np.pi * np.arange(n) / 28)


def test_range_setups(make_df):
    df = make_df(_range_closes())
    cond = fires("range_condor", df, RNG, 99)
    assert cond and (cond[0].direction, cond[0].structure) == ("neutral", "iron_condor")
    c = cond[0]
    assert c.invalid_below == pytest.approx(c.floor - 0.5 * c.atr)
    assert c.invalid_above == pytest.approx(c.ceiling + 0.5 * c.atr)
    fl = fires("range_floor", df, RNG, 60)
    ce = fires("range_ceiling", df, RNG, 60)
    assert fl and ce
    for s in fl:
        close = float(df["close"].loc[pd.Timestamp(s.day)])
        assert (s.direction, s.structure) == ("bull", "put_credit")
        assert close <= s.floor + (c.ceiling - c.floor) / 3 + 1.0
    assert all((s.direction, s.structure) == ("bear", "call_credit") and s.ceiling for s in ce)


def _brk(close_last, vol_last=3e6):
    closes = np.append(_range_closes(), close_last)
    vols = np.full(len(closes), 1e6)
    vols[-1] = vol_last
    return closes, vols


def test_breakout_up_and_breakdown(make_df):
    closes, vols = _brk(113.0)
    p = {**RNG, **MT, "near_atr": 1.5}
    s = last("breakout_up", make_df(closes, vols=vols), p)
    assert (s.direction, s.structure) == ("bull", "call_debit")
    assert s.invalid_below == pytest.approx(s.floor - 0.25 * s.atr)
    assert s.target > s.floor
    assert SETUPS["breakout_up"].detect(make_df(closes), len(closes) - 1, "TST", p) is None  # no volume
    closes, vols = _brk(97.0)
    s = last("breakdown", make_df(closes, vols=vols), p)
    assert (s.direction, s.structure) == ("bear", "put_debit")
    assert s.invalid_above == pytest.approx(s.ceiling + 0.25 * s.atr)
    assert s.target < s.ceiling


def test_cup_handle(make_df):
    closes = path([(0, 95), (20, 100), (60, 80), (100, 99), (112, 94), (117, 95), (118, 102)])
    vols = np.full(len(closes), 1e6)
    vols[-1] = 3e6
    s = last("cup_handle", make_df(closes, vols=vols), {})
    assert (s.direction, s.structure) == ("bull", "call_debit")
    assert s.target == pytest.approx(100.5 + (100.5 - 79.5))
    assert s.invalid_below == pytest.approx(94 - 0.5, abs=1.0)


def _candle_frame(make_df, mirror):
    closes = path([(0, 108), (30, 100.5), (40, 108), (50, 101.3), (55, 108), (59, 102), (60, 102.1)])
    o, h, l = closes.copy(), closes + 0.5, closes - 0.5
    o[-1], h[-1], l[-1] = 102.0, 102.1, 100.4
    if mirror:
        closes, o, h, l = 230 - closes, 230 - o, 230 - l, 230 - h
    return make_df(closes, highs=h, lows=l, opens=o)


def test_hammer_support_and_star_resistance(make_df):
    s = last("hammer_support", _candle_frame(make_df, False), {})
    assert (s.direction, s.structure) == ("bull", "put_credit")
    assert s.floor == pytest.approx(100.4, abs=0.2)
    s = last("star_resistance", _candle_frame(make_df, True), {})
    assert (s.direction, s.structure) == ("bear", "call_credit")
    assert s.ceiling == pytest.approx(230 - 100.4, abs=0.2)
    assert s.invalid_above == pytest.approx(s.ceiling + 0.5 * s.atr)


def test_bollinger_setups(make_df):
    closes = np.full(40, 100.0)
    closes[-1] = 95.0
    df = make_df(closes)
    s = last("bb_lower", df, {})
    assert (s.direction, s.structure) == ("bull", "put_credit")
    assert s.floor == pytest.approx(min(94.5, df["bb_lower"].iloc[-1]))
    assert s.target == pytest.approx(df["bb_mid"].iloc[-1])
    assert s.invalid_below == pytest.approx(s.floor - 0.5 * s.atr)
    assert SETUPS["bb_upper"].detect(df, len(df) - 1, "TST", {}) is None
    closes[-1] = 105.0
    df = make_df(closes)
    s = last("bb_upper", df, {})
    assert (s.direction, s.structure) == ("bear", "call_credit")
    assert s.ceiling == pytest.approx(max(105.5, df["bb_upper"].iloc[-1]))


def _cross_closes():
    t = np.arange(380)
    base = np.interp(t, [0, 100, 300, 379], [130, 100, 100, 100])
    return base + 3 * np.sin(2 * np.pi * t / 29)


def test_golden_and_death_cross(make_df):
    gold = fires("golden_cross", make_df(_cross_closes()), {})
    assert gold and (gold[0].direction, gold[0].structure) == ("bull", "put_credit")
    assert gold[0].floor is not None and gold[0].invalid_below == pytest.approx(gold[0].floor - 0.5 * gold[0].atr)
    dead = fires("death_cross", make_df(230 - _cross_closes()), {})
    assert dead and (dead[0].direction, dead[0].structure) == ("bear", "call_credit")
    assert dead[0].ceiling is not None and dead[0].invalid_above == pytest.approx(dead[0].ceiling + 0.5 * dead[0].atr)


def test_filters_block_wrong_direction(make_df):
    up = make_df(100 * 1.01 ** np.arange(400))
    dn = make_df(300 * 0.99 ** np.arange(400))
    i = 399
    for name in ("trend", "heikin_ashi"):
        assert FILTERS[name](up, i, "bull") and not FILTERS[name](up, i, "bear")
        assert FILTERS[name](dn, i, "bear") and not FILTERS[name](dn, i, "bull")
    assert not FILTERS["rsi"](up, i, "bull") and FILTERS["rsi"](up, i, "bear")
    assert FILTERS["rsi"](dn, i, "bull") and not FILTERS["rsi"](dn, i, "bear")
    for name in ("macd", "rmacd"):
        for d in (up, dn):
            assert FILTERS[name](d, i, "bull") != FILTERS[name](d, i, "bear")
    r = up.iloc[i]
    assert FILTERS["macd"](up, i, "bull") == (r.macd > r.macd_signal)
    assert FILTERS["rmacd"](up, i, "bull") == (r.close >= r.rmacd)
    # neutral passes the directional filters; bb_inside only constrains neutral
    for name in ("trend", "macd", "rmacd", "rsi", "heikin_ashi"):
        assert FILTERS[name](up, i, "neutral")
    assert FILTERS["bb_inside"](up, i, "bull")
    flat = make_df(np.full(40, 100.0))
    assert FILTERS["bb_inside"](flat, 39, "neutral")
    spike = np.full(40, 100.0)
    spike[-1] = 120.0
    assert not FILTERS["bb_inside"](make_df(spike), 39, "neutral")
    # NaN warm-up fails closed
    assert not FILTERS["trend"](up, 10, "bull") and not FILTERS["macd"](up, 10, "bull")
    assert not FILTERS["heikin_ashi"](up, 0, "bull")


def test_enumeration_count_and_cap():
    cands = enumerate_candidates()
    assert len(cands) == 322
    assert len({c.id for c in cands}) == 322
    assert len(FILTER_SETS) == 7
    with pytest.raises(ValueError):
        enumerate_candidates(max_candidates=10)
    for c in cands:
        d = dict(c.params)
        assert d["buffer_atr"] in (0, 0.5)
        assert d["dte"] == (30 if c.setup in ("breakout_up", "breakdown", "cup_handle") else 38)


def test_candidate_id_stable():
    a = Candidate("double_bottom", ("trend",), (("near_atr", 0.5), ("bounce_atr", 3)))
    b = Candidate("double_bottom", ("trend",), (("bounce_atr", 3), ("near_atr", 0.5)))
    assert a.id == b.id == Candidate("double_bottom", ("trend",), (("near_atr", 0.5), ("bounce_atr", 3))).id
    assert len(a.id) == 10
    assert a.id != Candidate("double_bottom", (), a.params).id


def test_scan_applies_filters(make_df):
    df = make_df(_cross_closes())
    base = enumerate_candidates()
    plain = next(c for c in base if c.setup == "bb_lower" and not c.filters)
    n_plain = len(scan(df, "TST", plain))
    both = Candidate("bb_lower", ("trend", "macd"), plain.params)
    assert len(scan(df, "TST", both)) <= n_plain
    gold = next(c for c in base if c.setup == "golden_cross" and not c.filters)
    assert scan(df, "TST", gold)


def test_no_lookahead_truncation_invariance():
    rng = np.random.default_rng(7)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.012, 600)))
    spread = rng.uniform(0.002, 0.012, 600)
    o = c * (1 + rng.normal(0, 0.004, 600))
    df = pd.DataFrame({
        "open": o, "high": np.maximum(o, c) * (1 + spread), "low": np.minimum(o, c) * (1 - spread),
        "close": c, "volume": rng.uniform(0.5e6, 3e6, 600),
    }, index=pd.bdate_range("2020-01-01", periods=600))
    full = features(df)
    cands = enumerate_candidates()
    # 20 candidates: one per setup (varying filter set), plus extras for the multi-touch family
    sample = [cands[j] for j in range(0, len(cands), 17)][:20]
    assert len({c.setup for c in sample}) >= 10
    total = 0
    for cand in sample:
        full_sigs = {s.day: s for s in scan(full, "TST", cand, start=250)}
        total += len(full_sigs)
        for i in range(250, 600):
            trunc = features(df.iloc[: i + 1])
            got = scan(trunc, "TST", cand, start=i)
            day = full.index[i].date()
            assert got == ([full_sigs[day]] if day in full_sigs else []), (cand, i)
    assert total > 0
