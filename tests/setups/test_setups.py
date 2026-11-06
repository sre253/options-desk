import numpy as np
import pandas as pd
import pytest

from desk.ta.indicators import features
from desk.setups.candidates import Candidate, enumerate_candidates, scan
from desk.setups.filters import FILTER_SETS, FILTERS
from desk.setups.registry import SETUPS, _all_levels
from desk.ta.patterns import pivots, trading_range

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
    for sigs, lower in ((fl, True), (ce, False)):
        for s in sigs:
            i = df.index.get_loc(pd.Timestamp(s.day))
            floor, ceil = trading_range(df, i, RNG)  # this signal's own range
            close = float(df["close"].iloc[i])
            third = (ceil.price - floor.price) / 3
            if lower:
                assert (s.direction, s.structure) == ("bull", "put_credit")
                assert s.floor == pytest.approx(floor.price) and close <= floor.price + third
            else:
                assert (s.direction, s.structure) == ("bear", "call_credit")
                assert s.ceiling == pytest.approx(ceil.price) and close >= ceil.price - third


def _brk(close_last, vol_last=3e6):
    closes = np.append(_range_closes(), close_last)
    vols = np.full(len(closes), 1e6)
    vols[-1] = vol_last
    return closes, vols


def test_breakout_up_and_breakdown(make_df):
    closes, vols = _brk(113.0)
    p = {**RNG, **MT, "near_atr": 1.5}
    n = len(closes)
    df = make_df(closes, vols=vols)
    s = last("breakout_up", df, p)
    fl, ce = trading_range(df, n - 2, p)  # the range as of the prior bar
    assert (s.direction, s.structure) == ("bull", "call_debit")
    assert s.floor == pytest.approx(ce.price)
    assert s.target == pytest.approx(ce.price + (ce.price - fl.price))
    assert s.invalid_below == pytest.approx(ce.price - 0.25 * s.atr)
    assert SETUPS["breakout_up"].detect(make_df(closes), n - 1, "TST", p) is None  # no volume
    closes, vols = _brk(97.0)
    df = make_df(closes, vols=vols)
    s = last("breakdown", df, p)
    fl, ce = trading_range(df, n - 2, p)
    assert (s.direction, s.structure) == ("bear", "put_debit")
    assert s.ceiling == pytest.approx(fl.price)
    assert s.target == pytest.approx(fl.price - (ce.price - fl.price))
    assert s.invalid_above == pytest.approx(fl.price + 0.25 * s.atr)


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
    assert s.invalid_below == pytest.approx(s.floor - 0.5 * s.atr)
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
    t = np.arange(420)
    base = np.interp(t, [0, 100, 220, 230, 300, 310, 419], [130, 100, 100, 106, 106, 112, 112])
    return base + 3 * np.sin(2 * np.pi * t / 29)


def test_golden_and_death_cross(make_df):
    df = make_df(_cross_closes())
    gold = fires("golden_cross", df, {})
    assert gold and (gold[0].direction, gold[0].structure) == ("bull", "put_credit")
    most_levels = 0
    for g in gold:
        i = df.index.get_loc(pd.Timestamp(g.day))
        lows, _ = pivots(df, i)
        close = float(df["close"].iloc[i])
        levels = [l.price for l in _all_levels(df, lows, True, lambda l: l.price < close)]
        most_levels = max(most_levels, len(set(round(x, 6) for x in levels)))
        assert g.floor == pytest.approx(max(levels))  # highest qualifying support below close
        assert g.floor < close
        assert g.invalid_below == pytest.approx(g.floor - 0.5 * g.atr)
    assert most_levels >= 2  # fixture really offers two distinct supports
    mir = make_df(230 - _cross_closes())
    dead = fires("death_cross", mir, {})
    assert dead and (dead[0].direction, dead[0].structure) == ("bear", "call_credit")
    for d in dead:
        i = mir.index.get_loc(pd.Timestamp(d.day))
        _, highs = pivots(mir, i)
        close = float(mir["close"].iloc[i])
        levels = [l.price for l in _all_levels(mir, highs, False, lambda l: l.price > close)]
        assert d.ceiling == pytest.approx(min(levels))
        assert d.invalid_above == pytest.approx(d.ceiling + 0.5 * d.atr)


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


BULLISH = {"double_bottom", "triple_bottom", "range_floor", "hammer_support",
           "bb_lower", "golden_cross", "breakout_up", "cup_handle"}


def test_enumeration_count_399_and_77_stock():
    cands = enumerate_candidates()
    assert len(cands) == 399
    assert len({c.id for c in cands}) == 399
    assert sum(c.vehicle == "stock" for c in cands) == 77


def test_stock_candidates_only_bullish_and_no_construction_params():
    cands = enumerate_candidates()
    stock = [c for c in cands if c.vehicle == "stock"]
    assert {c.setup for c in stock} == BULLISH
    for c in stock:
        keys = {k for k, _ in c.params}
        assert not keys & {"buffer_atr", "dte", "candidate_id"}
        assert keys == set(SETUPS[c.setup].grid) - {"buffer_atr", "dte"}
    assert {c.filters for c in stock} == {tuple(f) for f in FILTER_SETS}


def test_candidate_id_includes_vehicle():
    a = Candidate("double_bottom", ("trend",), (("near_atr", 0.5),))
    b = Candidate("double_bottom", ("trend",), (("near_atr", 0.5),), "stock")
    assert a.vehicle == "option" and a.id != b.id


def test_enumeration_count_and_cap():
    cands = [c for c in enumerate_candidates() if c.vehicle == "option"]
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


RAW = ["open", "high", "low", "close", "volume"]


def _fixture_frames(make_df):
    """Raw OHLCV frames that make each setup fire (setup -> frames)."""
    def raw(closes, **kw):
        return make_df(closes, **kw)[RAW]

    def brk(last_close):
        closes, vols = _brk(last_close)
        return raw(closes, vols=vols)

    cup = path([(0, 95), (20, 100), (60, 80), (100, 99), (112, 94), (117, 95), (118, 102)])
    cup_v = np.full(len(cup), 1e6)
    cup_v[-1] = 3e6
    bb = np.full(40, 100.0)
    rng = raw(_range_closes())
    cross = _cross_closes()
    return {
        "double_bottom": [raw(path([(0, 108), (30, 100.5), (40, 108), (50, 101.3), (55, 102)]))],
        "triple_bottom": [raw(path([(0, 108), (20, 100.5), (40, 108), (60, 100.7), (80, 108), (100, 100.6), (105, 101.5)]))],
        "double_top": [raw(path([(0, 92), (20, 99.5), (40, 92), (60, 99.3), (65, 98.5)]))],
        "triple_top": [raw(path([(0, 92), (20, 99.5), (40, 92), (60, 99.3), (80, 92), (100, 99.4), (105, 98.5)]))],
        "range_condor": [rng], "range_floor": [rng], "range_ceiling": [rng],
        "breakout_up": [brk(113.0)], "breakdown": [brk(97.0)],
        "cup_handle": [raw(cup, vols=cup_v)],
        "hammer_support": [_candle_frame(make_df, False)[RAW]],
        "star_resistance": [_candle_frame(make_df, True)[RAW]],
        "bb_lower": [raw(np.append(bb[:-1], 95.0))], "bb_upper": [raw(np.append(bb[:-1], 105.0))],
        "golden_cross": [raw(cross)], "death_cross": [raw(230 - cross)],
    }


def _sample_candidates():
    """20 deterministic candidates: per setup the unfiltered, last-grid-point one (16),
    plus 4 filtered extras."""
    cands = enumerate_candidates()
    base = {}
    for c in cands:
        if not c.filters:
            base[c.setup] = c  # last unfiltered grid point wins
    extras = [next(c for c in cands if c.setup == n and c.filters == f)
              for n, f in (("double_bottom", ("rsi",)), ("range_condor", ("trend",)),
                           ("breakout_up", ("macd",)), ("bb_lower", ("heikin_ashi",)))]
    return list(base.values()), extras


def _check_invariance(raw, cand, start):
    """Returns the number of signals; asserts truncated scans match the full scan per bar."""
    full = features(raw)
    sigs = {s.day: s for s in scan(full, "TST", cand, start=start)}
    for i in range(start, len(raw)):
        got = scan(features(raw.iloc[: i + 1]), "TST", cand, start=i)
        day = full.index[i].date()
        assert got == ([sigs[day]] if day in sigs else []), (cand, i)
    return len(sigs)


def test_no_lookahead_truncation_invariance(make_df):
    rng = np.random.default_rng(7)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.012, 600)))
    spread = rng.uniform(0.002, 0.012, 600)
    o = c * (1 + rng.normal(0, 0.004, 600))
    walk = pd.DataFrame({
        "open": o, "high": np.maximum(o, c) * (1 + spread), "low": np.minimum(o, c) * (1 - spread),
        "close": c, "volume": rng.uniform(0.5e6, 3e6, 600),
    }, index=pd.bdate_range("2020-01-01", periods=600))
    base, extras = _sample_candidates()
    sample = base + extras
    assert len(sample) == 20 and {c.setup for c in base} == NAMES
    fixtures = _fixture_frames(make_df)
    fired = {}
    for cand in sample:
        n = _check_invariance(walk, cand, 250)  # random walk, every bar 250..599
        for frame in fixtures[cand.setup]:  # pattern fixture, every bar after warm-up
            n += _check_invariance(frame, cand, 20)
        if not cand.filters:
            fired[cand.setup] = n
    assert all(fired[name] > 0 for name in NAMES), fired
