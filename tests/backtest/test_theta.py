"""ThetaData EOD option quotes as the backtest's option-price source (one request per contract)."""
from datetime import date

import pandas as pd
import pytest

from desk.backtest.theta import ThetaOptionHistory, LIFE_BEFORE_EXPIRY

SYM = "SPY240315P00487000"  # SPY 2024-03-15 487 put


class NoDataFoundError(Exception):
    pass


class FakeTheta:
    def __init__(self, rows=None, fail=0, nodata=False):
        self.rows, self.fail, self.nodata, self.calls = rows, fail, nodata, []

    def option_history_eod(self, **kw):
        self.calls.append(kw)
        if self.fail:
            self.fail -= 1
            raise RuntimeError("timeout")
        if self.nodata:
            raise NoDataFoundError("No data found")
        idx = pd.to_datetime(["2024-02-01 17:19", "2024-02-02 17:19"]).tz_localize("America/New_York")
        return pd.DataFrame({"created": idx, "strike": 487.0, "right": "PUT",
                             "close": [5.62, 0.0], "volume": [4428, 0],
                             "bid": [5.52, 5.10], "ask": [5.56, 5.14],
                             "bid_size": [10, 12], "ask_size": [11, 13]})


class Base:
    def __init__(self):
        self.stock_calls = []

    def stock_bars(self, *a, **k):
        self.stock_calls.append(a)
        return "stock"


def make(theta, tmp_path, today=date(2026, 11, 6)):
    return ThetaOptionHistory(Base(), theta, str(tmp_path / "t.db"), today=lambda: today,
                              sleep=lambda s: None)


def test_one_request_per_contract_over_its_life_and_cached(tmp_path):
    th = FakeTheta()
    h = make(th, tmp_path)
    out = h.option_bars([SYM], date(2024, 2, 1), date(2024, 2, 1))
    assert len(th.calls) == 1
    kw = th.calls[0]
    assert kw["symbol"] == "SPY" and kw["expiration"] == date(2024, 3, 15)
    assert kw["strike"] == "487.00" and kw["right"] == "put"
    assert kw["start_date"] == date(2024, 3, 15) - LIFE_BEFORE_EXPIRY and kw["end_date"] == date(2024, 3, 15)
    df = out[SYM]
    assert list(df.index) == [pd.Timestamp("2024-02-01")]  # trimmed to the request
    assert df.loc[pd.Timestamp("2024-02-01"), "bid"] == 5.52
    # the later simulate call over the contract's life is served from the cache
    full = h.option_bars([SYM], date(2024, 2, 1), date(2024, 3, 15))
    assert len(th.calls) == 1 and len(full[SYM]) == 2


def test_zero_volume_close_becomes_unknown(tmp_path):
    df = make(FakeTheta(), tmp_path).option_bars([SYM], date(2024, 2, 1), date(2024, 2, 2))[SYM]
    assert pd.isna(df.loc[pd.Timestamp("2024-02-02"), "close"])  # 0.00 with no trades is not a price
    assert df.loc[pd.Timestamp("2024-02-02"), "ask"] == 5.14


def test_no_data_is_cached_as_empty(tmp_path):
    th = FakeTheta(nodata=True)
    h = make(th, tmp_path)
    assert h.option_bars([SYM], date(2024, 2, 1), date(2024, 2, 1))[SYM].empty
    h.option_bars([SYM], date(2024, 2, 1), date(2024, 2, 1))
    assert len(th.calls) == 1


def test_transient_failures_are_retried(tmp_path):
    th = FakeTheta(fail=2)
    assert len(make(th, tmp_path).option_bars([SYM], date(2024, 2, 1), date(2024, 2, 2))[SYM]) == 2
    assert len(th.calls) == 3


def test_a_server_outage_of_minutes_is_waited_out(tmp_path):
    waits = []
    th = FakeTheta(fail=8)  # an outage several minutes long
    h = ThetaOptionHistory(Base(), th, str(tmp_path / "t.db"), today=lambda: date(2026, 11, 6),
                           sleep=waits.append)
    assert len(h.option_bars([SYM], date(2024, 2, 1), date(2024, 2, 2))[SYM]) == 2
    assert sum(waits) >= 300  # backs off for minutes, not seconds


def test_a_persistent_failure_names_the_contract(tmp_path):
    from desk.backtest.history import HistoryError
    with pytest.raises(HistoryError, match=SYM):
        make(FakeTheta(fail=99), tmp_path).option_bars([SYM], date(2024, 2, 1), date(2024, 2, 2))


def test_contract_still_trading_is_fetched_only_through_yesterday(tmp_path):
    th = FakeTheta()
    h = make(th, tmp_path, today=date(2024, 3, 1))
    h.option_bars([SYM], date(2024, 2, 1), date(2024, 3, 15))
    assert th.calls[0]["end_date"] == date(2024, 2, 29)
    h2 = make(th, tmp_path, today=date(2024, 3, 20))  # later run: the rest is fetched
    h2.option_bars([SYM], date(2024, 2, 1), date(2024, 3, 15))
    assert len(th.calls) == 2 and th.calls[1]["end_date"] == date(2024, 3, 15)


def test_everything_else_comes_from_the_base_history(tmp_path):
    h = make(FakeTheta(), tmp_path)
    assert h.stock_bars("SPY", 1, 2) == "stock" and h.base.stock_calls
