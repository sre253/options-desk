from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from desk.backtest.history import Contract, History, HistoryError


class FakeClient:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []
        self.s = SimpleNamespace(ALPACA_TRADING_URL="https://trade", ALPACA_DATA_URL="https://data")

    def _call(self, method, base, path, *, params=None, json=None, not_found=None):
        self.calls.append((base, path, dict(params or {})))
        return self.responder(base, path, dict(params or {}))


def hist(tmp_path, responder):
    tmp_path.mkdir(exist_ok=True)
    c = FakeClient(responder)
    return c, History(c, str(tmp_path / "h.db"))


BARS = {"bars": [
    {"t": "2022-01-03T05:00:00Z", "o": 10, "h": 12, "l": 9, "c": 11, "v": 1000},
    {"t": "2022-01-04T05:00:00Z", "o": 11, "h": 13, "l": 10, "c": 12.5, "v": 2000},
], "next_page_token": None}


def test_stock_bars_parses_and_caches(tmp_path):
    c, h = hist(tmp_path, lambda b, p, q: (True, BARS))
    df = h.stock_bars("AAPL", date(2022, 1, 3), date(2022, 1, 4), "all")
    assert c.calls[0][1] == "/v2/stocks/AAPL/bars"
    assert c.calls[0][2]["timeframe"] == "1Day" and c.calls[0][2]["feed"] == "sip"
    assert c.calls[0][2]["adjustment"] == "all"
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert list(df.index) == [pd.Timestamp("2022-01-03"), pd.Timestamp("2022-01-04")]
    assert df.index.tz is None
    assert df["close"].dtype == float
    assert list(df["close"]) == [11.0, 12.5]
    n = len(c.calls)
    df2 = h.stock_bars("AAPL", date(2022, 1, 3), date(2022, 1, 4), "all")
    assert len(c.calls) == n
    pd.testing.assert_frame_equal(df, df2)
    # sub-range is covered too; other adjustment is not
    h.stock_bars("AAPL", date(2022, 1, 4), date(2022, 1, 4), "all")
    assert len(c.calls) == n
    h.stock_bars("AAPL", date(2022, 1, 3), date(2022, 1, 4), "raw")
    assert len(c.calls) == n + 1


def test_contracts_merges_active_and_inactive(tmp_path):
    def row(sym, strike):
        return {"symbol": sym, "underlying_symbol": "AAPL", "expiration_date": "2024-03-01",
                "type": "put", "strike_price": strike}
    pages = {
        "active": [row("AAPL240301P00160000", "160"), row("AAPL240301P00155000", "155")],
        "inactive": [row("AAPL240301P00160000", "160"), row("AAPL240301P00150000", "150.5")],
    }
    c, h = hist(tmp_path, lambda b, p, q: (True, {"option_contracts": pages[q["status"]],
                                                   "next_page_token": None}))
    out = h.contracts("AAPL", date(2024, 3, 1), "put")
    assert c.calls[0][0] == "https://trade" and c.calls[0][1] == "/v2/options/contracts"
    assert {x.symbol for x in out} == {"AAPL240301P00160000", "AAPL240301P00155000",
                                       "AAPL240301P00150000"}
    assert len(out) == 3
    by = {x.symbol: x for x in out}
    assert by["AAPL240301P00150000"] == Contract("AAPL240301P00150000", "AAPL",
                                                 date(2024, 3, 1), "put", 150.5)
    n = len(c.calls)
    assert len(h.contracts("AAPL", date(2024, 3, 1), "put")) == 3
    assert len(c.calls) == n


def test_expiries_sorted(tmp_path):
    def resp(b, p, q):
        rows = [{"symbol": f"X{d}", "underlying_symbol": "AAPL", "expiration_date": d,
                 "type": "call", "strike_price": "1"} for d in ("2024-03-08", "2024-03-01")]
        return True, {"option_contracts": rows if q["status"] == "active" else rows[:1],
                      "next_page_token": None}
    c, h = hist(tmp_path, resp)
    got = h.expiries("AAPL", date(2024, 3, 1), date(2024, 3, 31))
    assert got == [date(2024, 3, 1), date(2024, 3, 8)]
    n = len(c.calls)
    assert h.expiries("AAPL", date(2024, 3, 1), date(2024, 3, 31)) == got
    assert len(c.calls) == n


def test_option_bars_batches_100_and_empty_symbol(tmp_path):
    syms = [f"AAPL240301P{i:08d}" for i in range(150)]

    def resp(b, p, q):
        assert p == "/v1beta1/options/bars" and b == "https://data"
        got = q["symbols"].split(",")
        return True, {"bars": {s: [{"t": "2024-02-01T05:00:00Z", "c": 1.5, "v": 7}]
                               for s in got if s != syms[3]}, "next_page_token": None}
    c, h = hist(tmp_path, resp)
    out = h.option_bars(syms, date(2024, 2, 1), date(2024, 2, 1))
    assert len(c.calls) == 2
    assert len(c.calls[0][2]["symbols"].split(",")) == 100
    assert set(out) == set(syms)
    assert out[syms[3]].empty and list(out[syms[3]].columns) == ["close", "volume"]
    assert out[syms[0]]["close"].iloc[0] == 1.5
    assert out[syms[0]].index[0] == pd.Timestamp("2024-02-01")
    h.option_bars(syms, date(2024, 2, 1), date(2024, 2, 1))
    assert len(c.calls) == 2


def test_pagination_follows_token_and_caps(tmp_path):
    seq = iter(["t1", "t2", None])
    c, h = hist(tmp_path, lambda b, p, q: (True, {**BARS, "next_page_token": next(seq)}))
    h.stock_bars("AAPL", date(2022, 1, 3), date(2022, 1, 4), "all")
    assert len(c.calls) == 3
    assert c.calls[1][2]["page_token"] == "t1"

    c2, h2 = hist(tmp_path / "b", lambda b, p, q: (True, {**BARS, "next_page_token": "same"}))
    with pytest.raises(HistoryError):
        h2.stock_bars("MSFT", date(2022, 1, 3), date(2022, 1, 4), "all")
    assert len(c2.calls) < 10


def test_failed_call_raises_history_error(tmp_path):
    state = {"ok": False}
    c, h = hist(tmp_path, lambda b, p, q: (True, BARS) if state["ok"] else (False, None))
    with pytest.raises(HistoryError):
        h.stock_bars("AAPL", date(2022, 1, 3), date(2022, 1, 4), "all")
    state["ok"] = True
    n = len(c.calls)
    df = h.stock_bars("AAPL", date(2022, 1, 3), date(2022, 1, 4), "all")
    assert len(c.calls) == n + 1 and len(df) == 2
