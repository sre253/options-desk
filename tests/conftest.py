import numpy as np
import pandas as pd
import pytest

from desk.ta.indicators import features


def _make_df(closes, highs=None, lows=None, vols=None, opens=None):
    """Hand-built OHLCV frame run through features(). Defaults: high/low = close +/- 0.5,
    open = close, volume = 1e6. Dates are consecutive business days (tz-naive)."""
    c = np.asarray(closes, dtype=float)
    df = pd.DataFrame({
        "open": c if opens is None else np.asarray(opens, dtype=float),
        "high": c + 0.5 if highs is None else np.asarray(highs, dtype=float),
        "low": c - 0.5 if lows is None else np.asarray(lows, dtype=float),
        "close": c,
        "volume": np.full(len(c), 1e6) if vols is None else np.asarray(vols, dtype=float),
    }, index=pd.bdate_range("2020-01-01", periods=len(c)))
    return features(df)


@pytest.fixture
def make_df():
    return _make_df
