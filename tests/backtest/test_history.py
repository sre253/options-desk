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
    return c, History(c, str(tmp_path / "h.db"), sleep=lambda s: None)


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


# ---- clock: only the past is final -------------------------------------------------------
class Clock:
    def __init__(self, day):
        self.day = day

    def __call__(self):
        return self.day


def clocked(tmp_path, responder, clock):
    c = FakeClient(responder)
    return c, History(c, str(tmp_path / "h.db"), today=clock, sleep=lambda s: None)


def _bars_through(q, key):
    """Daily bars from q['start'] through q['end'] plus a partial bar for 'today' (2 days on)."""
    days = pd.bdate_range(q["start"][:10], date.fromisoformat(q["end"][:10]) + pd.Timedelta(days=2))
    return [{"t": f"{ts.date().isoformat()}T05:00:00Z", "o": 1, "h": 1, "l": 1,
             "c": float(ts.day), "v": 1} for ts in days]


def test_option_bars_future_end_is_clamped_and_refetched_after_clock_moves(tmp_path):
    def resp(b, p, q):
        bars = _bars_through(q, "c")
        return True, {"bars": {s: bars for s in q["symbols"].split(",")}, "next_page_token": None}
    clock = Clock(date(2026, 3, 10))  # a Tuesday
    c, h = clocked(tmp_path, resp, clock)
    sym = "XYZ260328P00100000"
    out = h.option_bars([sym], date(2026, 3, 2), date(2026, 3, 28))  # end = expiry, in the future
    assert c.calls[-1][2]["end"] == "2026-03-09T23:59:59Z"  # request clamped to yesterday
    assert out[sym].index[-1] == pd.Timestamp("2026-03-09")  # partial/future bars not stored
    h.option_bars([sym], date(2026, 3, 2), date(2026, 3, 28))
    assert len(c.calls) == 1  # same day: cached

    clock.day = date(2026, 3, 20)
    out = h.option_bars([sym], date(2026, 3, 2), date(2026, 3, 28))
    assert len(c.calls) == 2 and c.calls[-1][2]["end"] == "2026-03-19T23:59:59Z"
    assert out[sym].index[-1] == pd.Timestamp("2026-03-19")
    # A fresh History on the same file and day sees the range through yesterday as cached.
    c2, h2 = clocked(tmp_path, resp, clock)
    h2.option_bars([sym], date(2026, 3, 2), date(2026, 3, 28))
    assert c2.calls == []


def test_stock_bars_future_end_is_clamped_and_refetched_after_clock_moves(tmp_path):
    clock = Clock(date(2026, 3, 10))
    c, h = clocked(tmp_path, lambda b, p, q: (True, {"bars": _bars_through(q, "c"),
                                                     "next_page_token": None}), clock)
    df = h.stock_bars("AAPL", date(2026, 3, 2), date(2026, 12, 31), "all")
    assert c.calls[-1][2]["end"] == "2026-03-09T23:59:59Z" and df.index[-1] == pd.Timestamp("2026-03-09")
    h.stock_bars("AAPL", date(2026, 3, 2), date(2026, 12, 31), "all")
    assert len(c.calls) == 1
    clock.day = date(2026, 3, 13)
    df = h.stock_bars("AAPL", date(2026, 3, 2), date(2026, 12, 31), "all")
    assert len(c.calls) == 2 and df.index[-1] == pd.Timestamp("2026-03-12")
    # Entirely in the future: no request, empty frame.
    assert h.stock_bars("AAPL", date(2026, 4, 1), date(2026, 4, 30), "all").empty
    assert len(c.calls) == 2


def _contract_resp(expiries):
    def resp(b, p, q):
        rows = [{"symbol": f"AAPL{e[2:4]}{e[5:7]}{e[8:10]}{r[0].upper()}00150000",
                 "underlying_symbol": "AAPL", "expiration_date": e, "type": r,
                 "strike_price": "150"}
                for e in expiries for r in ("call", "put")
                if q.get("expiration_date", e) == e
                and q.get("expiration_date_gte", e) <= e <= q.get("expiration_date_lte", e)
                and q.get("type", r) == r]
        return True, {"option_contracts": rows if q["status"] == "active" else [],
                      "next_page_token": None}
    return resp


def test_future_expiry_contracts_not_cached_in_file(tmp_path):
    clock = Clock(date(2026, 3, 10))
    resp = _contract_resp(["2026-03-20"])
    c, h = clocked(tmp_path, resp, clock)
    assert len(h.contracts("AAPL", date(2026, 3, 20), "put")) == 1
    n = len(c.calls)
    h.contracts("AAPL", date(2026, 3, 20), "put")
    assert len(c.calls) == n  # same History, same day: remembered in memory
    c2, h2 = clocked(tmp_path, resp, clock)
    h2.contracts("AAPL", date(2026, 3, 20), "put")
    assert len(c2.calls) == n  # new run: the future expiry is fetched again
    clock.day = date(2026, 3, 23)  # expiry now in the past: final, cached in the file
    h2.contracts("AAPL", date(2026, 3, 20), "put")
    c3, h3 = clocked(tmp_path, resp, clock)
    h3.contracts("AAPL", date(2026, 3, 20), "put")
    assert c3.calls == []


def test_expiries_marked_only_through_yesterday(tmp_path):
    clock = Clock(date(2026, 3, 10))
    resp = _contract_resp(["2026-03-06", "2026-03-13"])
    c, h = clocked(tmp_path, resp, clock)
    assert h.expiries("AAPL", date(2026, 3, 1), date(2026, 3, 31)) == [date(2026, 3, 6),
                                                                       date(2026, 3, 13)]
    n = len(c.calls)
    assert h.expiries("AAPL", date(2026, 3, 1), date(2026, 3, 31))  # memory hit
    assert len(c.calls) == n
    c2, h2 = clocked(tmp_path, resp, clock)
    h2.expiries("AAPL", date(2026, 3, 1), date(2026, 3, 9))  # the past part: file hit
    assert c2.calls == []
    h2.expiries("AAPL", date(2026, 3, 1), date(2026, 3, 31))  # includes the future: refetch
    assert len(c2.calls) == n


def test_adjacent_ranges_cover_a_straddling_query_and_contracts(tmp_path):
    clock = Clock(date(2026, 6, 1))
    c, h = clocked(tmp_path, _contract_resp(["2026-03-06", "2026-03-13"]), clock)
    h.expiries("AAPL", date(2026, 3, 1), date(2026, 3, 10))
    h.expiries("AAPL", date(2026, 3, 11), date(2026, 3, 31))
    n = len(c.calls)
    assert h.expiries("AAPL", date(2026, 3, 5), date(2026, 3, 20)) == [date(2026, 3, 6),
                                                                       date(2026, 3, 13)]
    # an expiries() fetch holds every contract of its expiries, both rights
    assert [x.right for x in h.contracts("AAPL", date(2026, 3, 13), "call")] == ["call"]
    assert len(c.calls) == n
    h.expiries("AAPL", date(2026, 2, 20), date(2026, 3, 5))  # gap before: fetched
    assert len(c.calls) == n + 2


def test_request_end_is_an_explicit_utc_timestamp(tmp_path):
    # Alpaca reads a date-only `end` as end of that day in New York time, which for
    # "yesterday" can still be in the future in UTC -> 403 "recent SIP data" on the free plan.
    c = FakeClient(lambda base, path, params: (True, {"bars": {} if "options" in path else []}))
    h = History(c, str(tmp_path / "h.db"), today=lambda: date(2026, 11, 6))
    h.stock_bars("SPY", date(2026, 10, 1), date(2026, 11, 5), "all")
    h.option_bars(["SPY261211C00700000"], date(2026, 10, 1), date(2026, 11, 5))
    ends = [call[2]["end"] for call in c.calls]
    assert ends and all(e == "2026-11-05T23:59:59Z" for e in ends)
    assert all(call[2]["start"] == "2026-10-01T00:00:00Z" for call in c.calls)


def test_lookup_indexes_exist(tmp_path):
    # contracts grows past 1M rows; lookups by (underlying, expiry) must not scan the table.
    h = History(FakeClient(lambda *a: (True, {})), str(tmp_path / "h.db"))
    names = {r[0] for r in h.db.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"contracts_by_expiry", "fetched_by_key"} <= names
    plan = " ".join(str(r) for r in h.db.execute(
        "EXPLAIN QUERY PLAN SELECT symbol FROM contracts WHERE underlying=? AND expiry=? AND right=?",
        ("SPY", "2026-12-11", "put")))
    assert "contracts_by_expiry" in plan


def _flaky(fails):
    state = {"n": 0}

    def resp(base, path, params):
        state["n"] += 1
        if state["n"] <= fails:
            return (False, None)  # e.g. a ReadTimeout inside AlpacaClient._call
        return (True, {"bars": []})
    return resp


def test_transient_failure_is_retried(tmp_path):
    waits = []
    c = FakeClient(_flaky(2))
    h = History(c, str(tmp_path / "h.db"), sleep=waits.append)
    h.stock_bars("SPY", date(2024, 1, 2), date(2024, 1, 5), "all")
    assert len(c.calls) == 3 and waits == [2, 4]


def test_persistent_failure_raises_after_retries(tmp_path):
    waits = []
    c = FakeClient(_flaky(99))
    h = History(c, str(tmp_path / "h.db"), sleep=waits.append)
    with pytest.raises(HistoryError):
        h.stock_bars("SPY", date(2024, 1, 2), date(2024, 1, 5), "all")
    assert len(c.calls) == 5 and waits == [2, 4, 8, 16]
