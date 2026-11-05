import numpy as np
import pytest

from desk.ta.patterns import (
    breakout, cross, cup_handle, double_bottom, double_top, hammer, multi_touch,
    pivots, Pivot, shooting_star, trading_range, triple_bottom, triple_top,
)

P = {"bounce_atr": 3.0, "near_atr": 2.0, "range_bars": 80, "min_height_atr": 3.0}


def path(knots, n=None):
    xs, ys = zip(*knots)
    n = n or xs[-1] + 1
    return np.interp(np.arange(n), xs, ys)


def test_pivot_needs_k_bars_to_confirm(make_df):
    closes = np.full(70, 110.0)
    lows = closes - 0.5
    lows[50] = 100.0
    df = make_df(closes, lows=lows)
    assert 50 not in [p.idx for p in pivots(df, 52, k=3)[0]]
    assert 50 in [p.idx for p in pivots(df, 53, k=3)[0]]
    # ties are not pivots
    lows2 = lows.copy()
    lows2[51] = 100.0
    assert pivots(make_df(closes, lows=lows2), 60, k=3)[0] == []


def test_pivots_ignore_future_rows(make_df):
    closes = path([(0, 110), (30, 100.5), (60, 110)])
    df = make_df(closes)
    a = pivots(df, 45)
    b = pivots(df.iloc[:46], 45)
    assert a == b


def test_multi_touch_mean_and_most_recent():
    ps = [Pivot(10, 100.0), Pivot(30, 100.8), Pivot(60, 100.2), Pivot(80, 100.4)]
    lvl = multi_touch(ps, touches=2)
    assert (lvl.first_idx, lvl.last_idx) == (60, 80)
    assert lvl.price == pytest.approx(100.3)
    assert multi_touch([Pivot(10, 100.0), Pivot(30, 110.0)]) is None


def _db(peak):
    return path([(0, 108), (30, 100.5), (40, peak), (50, 101.3), (55, 102)])


def test_double_bottom_detected_and_needs_bounce(make_df):
    df = make_df(_db(108))
    lvl = double_bottom(df, 55, P)
    assert lvl is not None and lvl.price == pytest.approx(100.4)
    assert (lvl.first_idx, lvl.last_idx) == (30, 50)
    assert double_bottom(make_df(_db(101.7)), 55, P) is None


def test_double_bottom_not_live_when_price_far_above(make_df):
    closes = path([(0, 108), (30, 100.5), (40, 108), (50, 101.3), (60, 112)])
    assert double_bottom(make_df(closes), 60, P) is None


def test_double_bottom_rejects_gap_outside_10_60(make_df):
    short = path([(0, 108), (30, 100.5), (33, 108), (36, 101.3), (41, 102)])
    assert double_bottom(make_df(short), 41, P) is None
    far = path([(0, 108), (20, 100.5), (50, 108), (90, 101.3), (95, 102)])
    assert double_bottom(make_df(far), 95, P) is None


def test_triple_top_requires_three_touches(make_df):
    two = path([(0, 92), (20, 99.5), (40, 92), (60, 99.3), (65, 98.5)])
    three = path([(0, 92), (20, 99.5), (40, 92), (60, 99.3), (80, 92), (100, 99.4), (105, 98.5)])
    assert double_top(make_df(two), 65, P) is not None
    assert triple_top(make_df(two), 65, P) is None
    lvl = triple_top(make_df(three), 105, P)
    assert lvl is not None and lvl.touches == 3
    assert lvl.price == pytest.approx((99.5 + 99.3 + 99.4) / 3 + 0.5, abs=0.01)


def test_triple_bottom(make_df):
    closes = path([(0, 108), (20, 100.5), (40, 108), (60, 100.7), (80, 108), (100, 100.6), (105, 101.5)])
    lvl = triple_bottom(make_df(closes), 105, P)
    assert lvl is not None and lvl.touches == 3


def test_range_floor_ceiling_and_min_height(make_df):
    t = np.arange(100)
    closes = 105 + 5 * np.sin(2 * np.pi * t / 28)
    df = make_df(closes)
    fl, ce = trading_range(df, 99, P)
    assert fl.price < 100.5 and ce.price > 109.5 and fl.touches >= 2 and ce.touches >= 2
    assert trading_range(df, 99, {**P, "min_height_atr": 30.0}) is None
    # a close far outside the band breaks the range
    c2 = closes.copy()
    c2[95] = 130.0
    assert trading_range(make_df(c2), 99, P) is None


def test_breakout_needs_volume_and_fresh_cross(make_df):
    closes = np.full(40, 100.0)
    closes[30:] = 103.0
    vols = np.full(40, 1e6)
    vols[30] = 3e6
    df = make_df(closes, vols=vols)
    assert breakout(df, 30, 101.0, "bull")
    assert not breakout(df, 31, 101.0, "bull")  # prior close already beyond, no volume
    vols2 = vols.copy()
    vols2[31] = 3e6
    assert not breakout(make_df(closes, vols=vols2), 31, 101.0, "bull")  # not fresh
    assert not breakout(make_df(closes), 30, 101.0, "bull")  # no volume
    assert not breakout(df, 30, 101.0, "bear")
    assert not breakout(df, 5, 99.0, "bull")  # atr NaN in warm-up


def test_breakout_bear(make_df):
    closes = np.full(40, 100.0)
    closes[30:] = 97.0
    vols = np.full(40, 1e6)
    vols[30] = 3e6
    assert breakout(make_df(closes, vols=vols), 30, 99.0, "bear")


def _candle(make_df, o, h, l, c, trend):
    closes = np.array(trend + [c], dtype=float)
    opens = closes.copy()
    highs = closes + 0.5
    lows = closes - 0.5
    opens[-1], highs[-1], lows[-1] = o, h, l
    return make_df(closes, highs=highs, lows=lows, opens=opens), len(closes) - 1


def test_hammer_and_shooting_star_shapes(make_df):
    down = [110, 109, 108, 107, 106, 105, 104]
    df, i = _candle(make_df, 100.0, 100.3, 98.0, 100.2, down)
    assert hammer(df, i) and not shooting_star(df, i)
    df, i = _candle(make_df, 100.0, 100.2, 99.9, 100.1, down)
    assert not hammer(df, i)
    up = [90, 91, 92, 93, 94, 95, 96]
    df, i = _candle(make_df, 100.2, 102.5, 100.0, 100.0, up)
    assert shooting_star(df, i) and not hammer(df, i)
    # not a hammer without a prior decline
    df, i = _candle(make_df, 100.0, 100.3, 98.0, 100.2, up)
    assert not hammer(df, i)


def test_doji_zero_body_does_not_divide_by_zero(make_df):
    down = [110, 109, 108, 107, 106, 105, 104]
    df, i = _candle(make_df, 100.0, 100.0, 99.0, 100.0, down)
    assert hammer(df, i) is True
    assert shooting_star(df, i) is False
    df, i = _candle(make_df, 100.0, 100.0, 100.0, 100.0, down)
    assert hammer(df, i) is False


def _cup(low):
    return path([(0, 95), (20, 100), (60, low), (100, 99), (112, 94), (117, 95), (118, 102)])


def _cup_df(make_df, low):
    closes = _cup(low)
    vols = np.full(len(closes), 1e6)
    vols[-1] = 3e6
    return make_df(closes, vols=vols), len(closes) - 1


def test_cup_handle_happy_path_and_too_deep_rejected(make_df):
    df, i = _cup_df(make_df, 80)
    ch = cup_handle(df, i, P)
    assert ch is not None
    assert ch.rim == pytest.approx(100.5)
    assert ch.cup_low == pytest.approx(79.5)
    assert ch.handle_low > (100.5 + 79.5) / 2
    df, i = _cup_df(make_df, 60)
    assert cup_handle(df, i, P) is None


def test_cup_handle_needs_breakout_volume(make_df):
    closes = _cup(80)
    assert cup_handle(make_df(closes), len(closes) - 1, P) is None


def test_golden_and_death_cross_exact_bar(make_df):
    closes = np.concatenate([np.linspace(150, 100, 250), np.linspace(100, 170, 150)])
    df = make_df(closes)
    gold = [j for j in range(len(df)) if cross(df, j) == "golden"]
    assert len(gold) == 1
    j = gold[0]
    assert df["sma50"].iloc[j - 1] <= df["sma200"].iloc[j - 1]
    assert df["sma50"].iloc[j] > df["sma200"].iloc[j]
    assert cross(df, j + 1) is None
    flip = make_df(np.concatenate([np.linspace(100, 150, 250), np.linspace(150, 80, 150)]))
    death = [j for j in range(len(flip)) if cross(flip, j) == "death"]
    assert len(death) == 1
    assert cross(flip, 50) is None  # warm-up NaN


def test_double_bottom_rejects_break_between_touches(make_df):
    closes = path([(0, 108), (30, 100.5), (40, 108), (50, 95.5), (60, 108), (70, 100.5), (75, 101.5)])
    assert double_bottom(make_df(closes), 75, P) is None


def test_older_qualifying_cluster_used_when_newest_fails(make_df):
    # newer raw clusters (40,70) and (20,70) span a break to 95.5, so the older pair (20,40) is used
    closes = path([(0, 108), (20, 100.5), (30, 108), (40, 101.3), (47, 108), (55, 96), (62, 108),
                   (70, 101.3), (75, 102.5)])
    df = make_df(closes)
    lvl = double_bottom(df, 75, {**P, "near_atr": 4.0})
    assert lvl is not None and (lvl.first_idx, lvl.last_idx) == (20, 40)
    lows, _ = pivots(df, 75)
    assert multi_touch(lows).last_idx > 40  # raw newest cluster is a different one


def test_breakout_rejects_bad_direction(make_df):
    with pytest.raises(ValueError):
        breakout(make_df(np.full(40, 100.0)), 30, 101.0, "up")
