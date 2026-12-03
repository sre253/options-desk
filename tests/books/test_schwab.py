import json
import logging
import os
import stat
from zoneinfo import ZoneInfo
from datetime import date, datetime, timezone

import pytest

from desk.books import schwab as sw
from desk.books.model import DailyBar
from desk.books.schwab import SchwabData, occ_schwab, option_root, index_symbol
from desk.books.settings import BooksSettings

NOW = 1_800_000_000.0


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data if data is not None else {}

    def json(self):
        return self._data


class FakeHttp:
    def __init__(self, gets=(), posts=()):
        self.gets, self.posts = list(gets), list(posts)
        self.get_calls, self.post_calls = [], []

    def get(self, url, **kw):
        self.get_calls.append((url, kw))
        return self.gets.pop(0)

    def post(self, url, **kw):
        self.post_calls.append((url, kw))
        return self.posts.pop(0)


def settings(tmp_path, **kw):
    base = dict(_env_file=None, SCHWAB_APP_KEY="key", SCHWAB_APP_SECRET="sec",
                SCHWAB_TOKEN_PATH=str(tmp_path / "sub" / "tok.json"))
    base.update(kw)
    return BooksSettings(**base)


def write_token(s, access="ACCESS-1", access_exp=NOW + 1000, refresh="REFRESH-1",
                refresh_exp=NOW + 5 * 86400):
    os.makedirs(os.path.dirname(s.SCHWAB_TOKEN_PATH), exist_ok=True)
    with open(s.SCHWAB_TOKEN_PATH, "w") as f:
        json.dump({"access_token": access, "refresh_token": refresh,
                   "access_expires_at": access_exp, "refresh_expires_at": refresh_exp}, f)


def client(s, http, sleeps=None, clock=None):
    sleeps = sleeps if sleeps is not None else []
    return SchwabData(s, http, clock=clock or (lambda: 0.0), sleep=sleeps.append,
                      wall=lambda: NOW)


def qresp(sym="SPY", **q):
    d = {"bidPrice": 6.1, "askPrice": 6.4, "lastPrice": 6.2, "quoteTime": 1_780_000_000_000}
    d.update(q)
    return Resp(200, {sym: {"quote": d}})


def test_occ_symbol():
    assert occ_schwab("SPXW", date(2026, 12, 4), "C", 7400) == "SPXW  261204C07400000"
    assert index_symbol("SPX") == "$SPX" and index_symbol("RUT") == "$RUT"


def test_root_third_friday_is_am_settled():
    # books trade SPXW (PM) on third Fridays too; the AM monthly only when the alert asks
    assert option_root("SPX", date(2026, 12, 18)) == ("SPXW", "PM")
    assert option_root("SPX", date(2026, 12, 18), am=True) == ("SPX", "AM")
    assert option_root("SPX", date(2026, 12, 4)) == ("SPXW", "PM")
    assert option_root("NDX", date(2026, 12, 4)) == ("NDXP", "PM")
    assert option_root("RUT", date(2026, 12, 4)) == ("RUTW", "PM")
    assert option_root("XSP", date(2026, 12, 4)) == ("XSP", "PM")
    assert option_root("SPY", date(2026, 12, 4)) == ("SPY", "PM")
    with pytest.raises(ValueError):
        option_root("FOO", date(2026, 12, 4))


def test_root_holiday_third_friday_uses_prior_session():
    # 2026-06-19 (Juneteenth) is the 3rd Friday and a holiday: AM expiry is Thursday the 18th
    assert option_root("SPX", date(2026, 6, 18), am=True) == ("SPX", "AM")
    assert option_root("SPX", date(2027, 6, 17), am=True) == ("SPX", "AM")  # 2027-06-18 holiday


def test_root_sessions_callable_injected():
    sessions = lambda d: d != date(2026, 12, 18) and d.weekday() < 5  # noqa: E731
    assert option_root("SPX", date(2026, 12, 17), sessions, am=True) == ("SPX", "AM")
    assert option_root("SPX", date(2026, 12, 18), sessions, am=True) == ("SPXW", "PM")


def test_login_url(tmp_path):
    c = client(settings(tmp_path), FakeHttp())
    assert c.login_url() == ("https://api.schwabapi.com/v1/oauth/authorize?client_id=key"
                             "&redirect_uri=https%3A%2F%2F127.0.0.1")


def test_exchange_code_parses_code_and_mode(tmp_path):
    s = settings(tmp_path)
    http = FakeHttp(posts=[Resp(200, {"access_token": "A", "refresh_token": "R",
                                      "expires_in": 1800})])
    c = client(s, http)
    c.exchange_code("https://127.0.0.1/?code=abc%40def&session=xyz")
    url, kw = http.post_calls[0]
    assert url.endswith("/v1/oauth/token")
    assert kw["auth"] == ("key", "sec")
    assert kw["data"] == {"grant_type": "authorization_code", "code": "abc@def",
                          "redirect_uri": "https://127.0.0.1"}
    assert oct(stat.S_IMODE(os.stat(s.SCHWAB_TOKEN_PATH).st_mode)) == "0o600"
    tok = json.load(open(s.SCHWAB_TOKEN_PATH))
    assert tok["access_expires_at"] == NOW + 1800
    assert tok["refresh_expires_at"] == NOW + 7 * 86400
    assert c.token_expires_at() == datetime.fromtimestamp(NOW + 7 * 86400, timezone.utc)


def test_exchange_code_without_code_raises(tmp_path):
    c = client(settings(tmp_path), FakeHttp())
    with pytest.raises(ValueError):
        c.exchange_code("https://127.0.0.1/?error=access_denied")


def test_quotes_parses_bid_ask(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    http = FakeHttp(gets=[qresp()])
    out = client(s, http).quotes(["SPY"])
    q = out["SPY"]
    assert (q.bid, q.ask, q.last) == (6.1, 6.4, 6.2)
    assert q.ts == datetime.fromtimestamp(1_780_000_000, timezone.utc)
    url, kw = http.get_calls[0]
    assert url.endswith("/marketdata/v1/quotes")
    assert kw["params"]["symbols"] == "SPY"
    assert kw["headers"]["Authorization"] == "Bearer ACCESS-1"


def test_index_without_bid_ask_uses_last(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    r = Resp(200, {"$SPX": {"quote": {"lastPrice": 7400.5, "quoteTime": 1_780_000_000_000}},
                   "$BAD": {"quote": {}}})
    out = client(s, FakeHttp(gets=[r])).quotes(["$SPX", "$BAD"])
    assert out["$SPX"].bid == out["$SPX"].ask == 7400.5
    assert "$BAD" not in out


def test_quotes_batches_over_200(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    syms = [f"S{i}" for i in range(450)]
    gets = [Resp(200, {x: {"quote": {"bidPrice": 1, "askPrice": 2, "quoteTime": 1}}
                       for x in syms[i:i + 200]}) for i in (0, 200, 400)]
    http = FakeHttp(gets=gets)
    out = client(s, http).quotes(syms)
    assert len(http.get_calls) == 3 and len(out) == 450
    assert len(http.get_calls[0][1]["params"]["symbols"].split(",")) == 200


def test_batch_failure_returns_none(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    syms = [f"S{i}" for i in range(250)]
    http = FakeHttp(gets=[Resp(200, {}), Resp(500)])
    assert client(s, http).quotes(syms) is None


def test_refresh_before_expiry(tmp_path):
    s = settings(tmp_path)
    write_token(s, access_exp=NOW + 30)
    http = FakeHttp(gets=[qresp()], posts=[Resp(200, {"access_token": "NEW", "expires_in": 1800})])
    out = client(s, http).quotes(["SPY"])
    assert out is not None
    assert len(http.post_calls) == 1
    assert http.post_calls[0][1]["data"] == {"grant_type": "refresh_token",
                                             "refresh_token": "REFRESH-1"}
    assert http.get_calls[0][1]["headers"]["Authorization"] == "Bearer NEW"


def test_refresh_keeps_refresh_expiry_and_old_refresh_token(tmp_path):
    s = settings(tmp_path)
    write_token(s, access_exp=NOW + 5, refresh_exp=NOW + 12345)
    http = FakeHttp(gets=[qresp()], posts=[Resp(200, {"access_token": "NEW", "expires_in": 1800})])
    client(s, http).quotes(["SPY"])
    tok = json.load(open(s.SCHWAB_TOKEN_PATH))
    assert tok["refresh_expires_at"] == NOW + 12345
    assert tok["refresh_token"] == "REFRESH-1"
    assert tok["access_token"] == "NEW"
    assert oct(stat.S_IMODE(os.stat(s.SCHWAB_TOKEN_PATH).st_mode)) == "0o600"


def test_401_after_other_login_recovers(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    http = FakeHttp(gets=[Resp(401), qresp()],
                    posts=[Resp(200, {"access_token": "NEW", "expires_in": 1800})])
    assert client(s, http).quotes(["SPY"]) is not None
    assert len(http.post_calls) == 1 and len(http.get_calls) == 2


def test_never_logs_token(caplog, tmp_path):
    s = settings(tmp_path)
    write_token(s)
    http = FakeHttp(gets=[Resp(401), Resp(401)],
                    posts=[Resp(200, {"access_token": "NEW-SECRET", "expires_in": 1800})])
    with caplog.at_level(logging.DEBUG):
        assert client(s, http).quotes(["SPY"]) is None
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "schwab auth failed" in text
    for secret in ("ACCESS-1", "NEW-SECRET", "REFRESH-1", "sec"):
        assert secret not in text


def test_network_error_returns_none(tmp_path):
    s = settings(tmp_path)
    write_token(s)

    class Boom:
        def get(self, *a, **k):
            raise ConnectionError("https://x?token=SECRET")
    assert SchwabData(s, Boom(), clock=lambda: 0.0, sleep=lambda x: None,
                      wall=lambda: NOW).quotes(["SPY"]) is None


def test_rate_limit_60_per_min(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    now = [0.0]
    sleeps = []

    def fake_sleep(x):
        sleeps.append(x)
        now[0] += x
    http = FakeHttp(gets=[qresp() for _ in range(61)])
    c = SchwabData(s, http, clock=lambda: now[0], sleep=fake_sleep, wall=lambda: NOW)
    for _ in range(60):
        c.quotes(["SPY"])
    assert sleeps == []
    c.quotes(["SPY"])
    assert sleeps and abs(sum(sleeps) - 60.0) < 1e-6


def test_429_backs_off(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    sleeps = []
    http = FakeHttp(gets=[Resp(429), Resp(429), qresp()])
    assert client(s, http, sleeps).quotes(["SPY"]) is not None
    assert sleeps == [2, 4]


def test_429_gives_up_after_6(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    sleeps = []
    http = FakeHttp(gets=[Resp(429)] * 6)
    assert client(s, http, sleeps).quotes(["SPY"]) is None
    assert len(http.get_calls) == 6
    assert sleeps == [2, 4, 8, 16, 32]


# ---- CLI ----

def test_cli_check_no_token(tmp_path, capsys):
    rc = sw.main(["--check"], settings=settings(tmp_path))
    assert rc == 1
    assert "no token: run --login" in capsys.readouterr().out


def test_cli_missing_keys_exit_2(tmp_path, capsys):
    rc = sw.main(["--check"], settings=settings(tmp_path, SCHWAB_APP_KEY=""))
    assert rc == 2
    assert "SCHWAB_APP_KEY" in capsys.readouterr().err


def test_cli_login_never_echoes(tmp_path, capsys):
    s = settings(tmp_path)
    http = FakeHttp(posts=[Resp(200, {"access_token": "AT", "refresh_token": "RT",
                                      "expires_in": 1800})])
    rc = sw.main(["--login"], settings=s, http=http,
                 stdin=iter(["https://127.0.0.1/?code=SECRETCODE\n"]))
    out = capsys.readouterr()
    assert rc == 0 and "logged in; login valid until" in out.out
    assert "SECRETCODE" not in out.out + out.err


def test_cli_login_failure(tmp_path, capsys):
    rc = sw.main(["--login"], settings=settings(tmp_path), http=FakeHttp(posts=[Resp(400)]),
                 stdin=iter(["https://127.0.0.1/?code=X\n"]))
    assert rc == 1 and "login failed:" in capsys.readouterr().out


def test_cli_check_ok(tmp_path, capsys):
    s = settings(tmp_path)
    write_token(s)
    http = FakeHttp(gets=[Resp(200, {"$SPX": {"quote": {"lastPrice": 7400.5,
                                                         "quoteTime": 1_780_000_000_000}}})])
    rc = sw.main(["--check"], settings=s, http=http)
    out = capsys.readouterr().out
    assert rc == 0 and out.startswith("ok $SPX 7400.5; login valid until")


# ---- fix round 1 ----

def test_cli_check_reports_auth_failed(tmp_path, capsys):
    s = settings(tmp_path)
    write_token(s)
    http = FakeHttp(gets=[Resp(401)], posts=[Resp(400)])
    assert sw.main(["--check"], settings=s, http=http) == 1
    assert capsys.readouterr().out.strip() == "failed: AuthFailed"


def test_cli_check_reports_rate_limited(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(sw._time, "sleep", lambda x: None)
    s = settings(tmp_path)
    write_token(s)
    http = FakeHttp(gets=[Resp(429)] * 6)
    assert sw.main(["--check"], settings=s, http=http) == 1
    assert capsys.readouterr().out.strip() == "failed: RateLimited"


def test_last_error_kinds(tmp_path):
    s = settings(tmp_path)
    write_token(s, refresh_exp=NOW - 1, access_exp=NOW - 1)
    c = client(s, FakeHttp())
    assert c.quotes(["SPY"]) is None and c.last_error == "RefreshExpired"
    write_token(s)
    c = client(s, FakeHttp(gets=[Resp(500)]))
    assert c.quotes(["SPY"]) is None and c.last_error == "HTTP500"


def test_missing_quote_time_skipped(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    r = Resp(200, {"A": {"quote": {"bidPrice": 1, "askPrice": 2}},
                   "B": {"quote": {"bidPrice": 1, "askPrice": 2, "quoteTime": 0}},
                   "C": {"quote": {"bidPrice": 1, "askPrice": 2, "quoteTime": 5}}})
    assert list(client(s, FakeHttp(gets=[r])).quotes(["A", "B", "C"])) == ["C"]


def test_zero_bid_ask_falls_back_to_last(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    r = Resp(200, {"$SPX": {"quote": {"bidPrice": 0, "askPrice": 0, "lastPrice": 6800,
                                      "quoteTime": 1_780_000_000_000}}})
    q = client(s, FakeHttp(gets=[r])).quotes(["$SPX"])["$SPX"]
    assert q.bid == q.ask == 6800


def test_refresh_400_at_startup_returns_none_no_leak(caplog, tmp_path):
    s = settings(tmp_path)
    write_token(s, access_exp=NOW - 10)
    http = FakeHttp(posts=[Resp(400)])
    with caplog.at_level(logging.DEBUG):
        assert client(s, http).quotes(["SPY"]) is None
    assert len(http.post_calls) == 1 and http.get_calls == []
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "REFRESH-1" not in text and "sec" not in text


def test_option_zero_bid_is_real_and_bad_quotes_skipped(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    sym = "SPXW  261204C07500000"
    t = 1_780_000_000_000
    r = Resp(200, {sym: {"quote": {"bidPrice": 0, "askPrice": 0.05, "lastPrice": 0.10,
                                   "quoteTime": t}},
                   "B": {"quote": {"bidPrice": 0, "askPrice": 0, "lastPrice": 0.10, "quoteTime": t}},
                   "C": {"quote": {"askPrice": 0.05, "lastPrice": 0.10, "quoteTime": t}},
                   "D": {"quote": {"bidPrice": -1, "askPrice": 0.05, "quoteTime": t}}})
    out = client(s, FakeHttp(gets=[r])).quotes([sym, "B", "C", "D"])
    assert list(out) == [sym]
    assert (out[sym].bid, out[sym].ask) == (0.0, 0.05)


def test_error_and_non_dict_entries_skipped_quietly(caplog, tmp_path):
    s = settings(tmp_path)
    write_token(s)
    t = 1_780_000_000_000
    r = Resp(200, {"SPY": {"quote": {"bidPrice": 1, "askPrice": 2, "quoteTime": t}},
                   "errors": {"invalidSymbols": ["XYZ"]},
                   "BAD": "not a dict", "NOQ": {"assetMainType": "OPTION"}})
    with caplog.at_level(logging.DEBUG):
        out = client(s, FakeHttp(gets=[r])).quotes(["SPY", "XYZ", "BAD", "NOQ"])
    assert list(out) == ["SPY"]
    assert not [x for x in caplog.records if "parse failed" in x.getMessage()]


def test_regular_market_close_carried_for_settlement(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    t = 1_780_000_000_000
    r = Resp(200, {"SPY": {"quote": {"bidPrice": 1, "askPrice": 2, "lastPrice": 680.5,
                                     "quoteTime": t},
                           "regular": {"regularMarketLastPrice": 680.25}},
                   "QQQ": {"quote": {"bidPrice": 1, "askPrice": 2, "lastPrice": 600.0,
                                     "quoteTime": t}}})
    out = client(s, FakeHttp(gets=[r])).quotes(["SPY", "QQQ"])
    assert out["SPY"].close == 680.25 and out["QQQ"].close is None


def test_refresh_network_or_server_error_is_not_auth_failed(tmp_path):
    class Boom:
        def post(self, url, **kw):
            raise ConnectionError("down")
    s = settings(tmp_path)
    write_token(s, access_exp=NOW - 10)
    c = client(s, Boom())
    assert c.quotes(["SPY"]) is None and c.last_error == "ConnectionError"
    c = client(s, FakeHttp(posts=[Resp(503)]))
    assert c.quotes(["SPY"]) is None and c.last_error == "TokenHTTP503"
    c = client(s, FakeHttp(posts=[Resp(400)]))
    assert c.quotes(["SPY"]) is None and c.last_error == "AuthFailed"


def test_index_quote_uses_trade_time_when_no_quote_time(tmp_path):
    # Live Schwab index quotes ($SPX, $XSP) carry lastPrice + tradeTime, no bid/ask/quoteTime
    s = settings(tmp_path)
    write_token(s)
    r = Resp(200, {"$SPX": {"quote": {"lastPrice": 7401.26, "closePrice": 7401.26,
                                      "tradeTime": 1_780_000_000_000}},
                   "SPY": {"quote": {"bidPrice": 1, "askPrice": 2, "tradeTime": 1_780_000_000_000}}})
    out = client(s, FakeHttp(gets=[r])).quotes(["$SPX", "SPY"])
    assert out["$SPX"].bid == out["$SPX"].ask == 7401.26
    assert out["$SPX"].ts == datetime.fromtimestamp(1_780_000_000, timezone.utc)
    assert "SPY" not in out  # non-index quotes still need quoteTime


def test_daily_bars_parses_candles(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    ms = int(datetime(2026, 12, 2, 0, 0, tzinfo=ZoneInfo("America/New_York")).timestamp() * 1000)
    http = FakeHttp(gets=[Resp(200, {"candles": [
        {"open": 1, "high": 2, "low": 0.5, "close": 1.5, "datetime": ms}]})])
    assert client(s, http).daily_bars("$XSP") == [DailyBar(date(2026, 12, 2), 1, 2, 0.5, 1.5)]
    url, kw = http.get_calls[0]
    assert url.endswith("/marketdata/v1/pricehistory")
    assert kw["params"] == {"symbol": "$XSP", "periodType": "year", "period": 2,
                            "frequencyType": "daily", "frequency": 1}


def test_daily_bars_error_gives_none(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    c = client(s, FakeHttp(gets=[Resp(500)]))
    assert c.daily_bars("$XSP") is None
    assert c.last_error == "HTTP500"


def test_daily_bars_skips_bad_candles(tmp_path):
    s = settings(tmp_path)
    write_token(s)
    ms = int(datetime(2026, 12, 2, 0, 0, tzinfo=ZoneInfo("America/New_York")).timestamp() * 1000)
    http = FakeHttp(gets=[Resp(200, {"candles": [
        {"open": 1, "high": 2, "low": 0.5, "close": 1.5, "datetime": ms}, {"open": 1}]})])
    assert len(client(s, http).daily_bars("SPY")) == 1
