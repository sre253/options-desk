import numpy as np
import pandas as pd

from desk.ta.indicators import (
    atr, bollinger, ema, features, heikin_ashi, macd, reverse_macd, rsi, sma,
)


def _frame(n=320, seed=7):
    rng = np.random.default_rng(seed)
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    open_ = close + rng.normal(0, 0.3, n)
    high = np.maximum(open_, close) + rng.uniform(0, 1, n)
    low = np.minimum(open_, close) - rng.uniform(0, 1, n)
    vol = rng.uniform(1e5, 2e5, n)
    idx = pd.bdate_range("2023-01-02", periods=n)
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol}, index=idx
    )


def test_sma_ema_known_values():
    s = pd.Series(range(1, 11), dtype=float)
    r = sma(s, 3)
    assert r.iloc[-1] == 9
    assert r.iloc[:2].isna().all()
    e = ema(s, 4)
    pd.testing.assert_series_equal(
        e.iloc[3:], s.ewm(span=4, adjust=False).mean().iloc[3:]
    )
    assert e.iloc[:3].isna().all()


def test_rsi_all_up_is_100_and_flat_is_nan_or_50():
    up = pd.Series(np.arange(1.0, 60.0))
    assert rsi(up).iloc[-1] == 100
    assert rsi(up).iloc[:14].isna().all()
    flat = rsi(pd.Series([5.0] * 60)).iloc[-1]
    assert np.isnan(flat) or flat == 50


def test_atr_wilder_first_value():
    df = _frame(60)
    a = atr(df, 14)
    assert a.iloc[:13].isna().all()
    assert a.iloc[13:].notna().all()
    assert (a.dropna() > 0).all()


def test_bollinger_band_width():
    b = bollinger(pd.Series([10.0] * 40))
    last = b.iloc[-1]
    assert last["upper"] == last["lower"] == last["mid"] == 10.0
    assert list(b.columns) == ["mid", "upper", "lower"]


def test_reverse_macd_price_flips_cross():
    s = _frame(120)["close"]
    p = reverse_macd(s).iloc[-1]
    m = macd(pd.concat([s, pd.Series([p], index=[s.index[-1] + pd.Timedelta(days=1)])]))
    assert abs(m["macd"].iloc[-1] - m["signal"].iloc[-1]) < 1e-6
    assert abs(m["hist"].iloc[-1]) < 1e-6


def test_heikin_ashi_first_and_recursive():
    df = _frame(30)
    ha = heikin_ashi(df)
    o, h, l, c = (df[k] for k in ("open", "high", "low", "close"))
    assert ha["ha_open"].iloc[0] == (o.iloc[0] + c.iloc[0]) / 2
    for i in (1, 5, 20):
        assert ha["ha_open"].iloc[i] == (ha["ha_open"].iloc[i - 1] + ha["ha_close"].iloc[i - 1]) / 2
        assert ha["ha_close"].iloc[i] == (o.iloc[i] + h.iloc[i] + l.iloc[i] + c.iloc[i]) / 4
    assert (ha["ha_high"] >= ha[["ha_open", "ha_close"]].max(axis=1)).all()
    assert (ha["ha_low"] <= ha[["ha_open", "ha_close"]].min(axis=1)).all()


def test_features_causal():
    df = _frame(320)
    full = features(df)
    for k in (220, 300):
        part = features(df.iloc[:k]).iloc[-1]
        pd.testing.assert_series_equal(part, full.iloc[k - 1], check_names=False)
    for col in ("sma20", "sma50", "sma200", "atr14", "rsi14", "macd", "macd_signal",
                "macd_hist", "rmacd", "bb_mid", "bb_upper", "bb_lower", "ha_open",
                "ha_close", "vol20"):
        assert col in full.columns
    assert not any(c in df.columns for c in ("sma20",))  # input not mutated
