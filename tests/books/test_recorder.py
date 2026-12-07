import pytest
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from desk.books.model import Quote
from desk.books.recorder import CHAIN, Recorder, chain_symbols, in_quote_window
from desk.books.schwab import occ_schwab
from desk.books.settings import BooksSettings
from desk.books.store import BooksStore
from desk.channels import ChannelStore

ET = ZoneInfo("America/New_York")
TEXT = "Sell SPX 7400C n Buy 7415C n collect $750 for Friday"


def et(y, m, d, hh, mm, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=ET)


class FakeSchwab:
    def __init__(self, result="echo"):
        self.calls, self.result, self.last_error = [], result, "Boom"
        self.ts = datetime(2026, 12, 4, 21, 15, tzinfo=timezone.utc)

    def quotes(self, symbols):
        self.calls.append(list(symbols))
        if self.result == "echo":
            return {s: Quote(s, self.ts,
                             1.0, 1.2, 7450.0) for s in symbols}
        return self.result


def make(tmp_path, schwab=None, **kw):
    s = BooksSettings(_env_file=None, BOOKS_DB_PATH=str(tmp_path / "b.db"),
                      CHANNELS_DB_PATH=str(tmp_path / "c.db"), **kw)
    ch = ChannelStore(s.CHANNELS_DB_PATH)
    store = BooksStore(s.BOOKS_DB_PATH)
    sc = schwab or FakeSchwab()
    return Recorder(s, store, s.CHANNELS_DB_PATH, sc, lambda: et(2026, 12, 2, 16, 25)), ch, store, sc


def watched(store):
    return {r[0] for r in store.conn.execute("select symbol from watch")}


def test_entry_alert_adds_legs_and_ladder(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 2, 16, 25), TEXT)
    rec.tick(et(2026, 12, 2, 16, 25))
    w = watched(store)
    d = date(2026, 12, 4)
    for k in range(-3, 4):
        assert occ_schwab("SPXW", d, "C", 7400 + 5 * k) in w
        assert occ_schwab("SPXW", d, "C", 7415 + 5 * k) in w
    assert "SPXW  261204C07400000" in w and "SPXW  261204C07415000" in w


def test_tick_polls_watch_and_index(tmp_path):
    rec, ch, store, sc = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)
    rec.tick(et(2026, 12, 3, 10, 0, 5))
    assert sorted(sc.calls[0]) == sorted(watched(store) | {"$SPX", "$XSP", "SPY"})
    srcs = {r[0] for r in store.conn.execute("select source from quotes")}
    assert srcs == {"schwab"}


def test_after_hours_alert_watched_no_poll(tmp_path):
    rec, ch, store, sc = make(tmp_path)
    # R44: the window closes at 17:00 ET and reopens at 20:00 ET before the next session
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 2, 17, 30), TEXT)
    rec.tick(et(2026, 12, 2, 17, 30))
    assert watched(store) and sc.calls == []
    assert not in_quote_window(et(2026, 12, 2, 17, 30))
    assert in_quote_window(et(2026, 12, 2, 16, 25))
    assert in_quote_window(et(2026, 12, 2, 9, 25))
    assert not in_quote_window(et(2026, 12, 5, 12, 0))  # Saturday


def test_alert_not_reprocessed_and_delete_ignored(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "delete", et(2026, 12, 2, 16, 25), TEXT)
    rec.tick(et(2026, 12, 2, 16, 26))
    assert watched(store) == set()
    assert store.cursor("OptionT1") == 1


def test_edit_adds_watch_and_rc_channel_followed(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("-1001431432035", 9, "edit", et(2026, 12, 2, 16, 25), TEXT)
    rec.tick(et(2026, 12, 2, 16, 26))
    assert watched(store)


def test_bad_alert_logged_and_next_processed(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 2, 16, 25),
                  "Sell SPX 7400C n Buy 7415C n collect $750 for 13/45")
    ch.save_event("OptionT1", 2, "new", et(2026, 12, 2, 16, 26), TEXT)
    rec.tick(et(2026, 12, 2, 16, 27))
    # a malformed expiry skips that entry (logged without text), not the whole event
    errs = store.events("unresolvable")
    assert len(errs) == 1 and errs[0]["detail"] == "event 1"
    assert store.events("alert_error") == []
    assert "SPXW  261204C07400000" in watched(store)
    assert store.cursor("OptionT1") == 2


def test_settlement_at_1615(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)
    rec.tick(et(2026, 12, 4, 16, 14, 59))       # SPY (ETF) settles at 16:00, indexes at 16:15
    assert [r[0] for r in store.conn.execute("select underlying from settlements")] == ["SPY"]
    rec.tick(et(2026, 12, 4, 16, 15, 5))
    rec.tick(et(2026, 12, 4, 16, 15, 10))
    rows = store.conn.execute(
        "select underlying, day, value, kind from settlements order by underlying").fetchall()
    assert [tuple(r) for r in rows] == [("SPX", "2026-12-04", 7450.0, "pm_close"),
                                        ("SPY", "2026-12-04", 7450.0, "close"),
                                        ("XSP", "2026-12-04", 7450.0, "pm_close")]
    assert len(store.events("settlement")) == 3


def test_early_close_settlement_time(tmp_path):
    rec, ch, store, sc = make(tmp_path)
    sc.ts = et(2026, 12, 24, 13, 10)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 23, 10, 0),
                  "Sell SPX 7400C n Buy 7415C n collect $750 for 12/24")
    rec.tick(et(2026, 12, 24, 12, 59))
    rec.tick(et(2026, 12, 24, 13, 5))
    assert [r[0] for r in store.conn.execute("select underlying from settlements")] == ["SPY"]
    rec.tick(et(2026, 12, 24, 13, 15, 1))
    assert store.conn.execute("select count(*) from settlements").fetchone()[0] == 3
    assert in_quote_window(et(2026, 12, 24, 14, 0))     # R44: early close + 60 min
    assert not in_quote_window(et(2026, 12, 24, 14, 0, 1))
    assert not in_quote_window(et(2026, 12, 24, 21, 0))  # Dec 25 is a holiday


def test_third_friday_watches_both_roots(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 14, 10, 0),
                  "Sell SPX 7400C n Buy 7415C n collect $750 for 12/18")
    rec.tick(et(2026, 12, 14, 16, 30))
    w = watched(store)
    assert "SPX   261218C07400000" in w and "SPXW  261218C07400000" in w


def test_schwab_down_records_gap(tmp_path):
    for bad in (None, {}):
        d = tmp_path / str(bad != None)
        d.mkdir()
        rec, ch, store, sc = make(d, schwab=FakeSchwab(bad))
        ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)
        rec.tick(et(2026, 12, 3, 10, 0, 5))
        assert store.conn.execute("select count(*) from quotes").fetchone()[0] == 0
        gaps = store.events("quote_gap")
        assert len(gaps) == 1 and gaps[0]["detail"] == "Boom count=1"


def test_main_exit_codes(tmp_path):
    from desk.books.recorder import main
    base = dict(_env_file=None, SCHWAB_TOKEN_PATH=str(tmp_path / "tok.json"))
    assert main(settings=BooksSettings(**base)) == 2
    assert main(settings=BooksSettings(SCHWAB_APP_KEY="k", SCHWAB_APP_SECRET="s", **base)) == 3


def test_gap_throttled_and_recovery(tmp_path):
    sc = FakeSchwab(None)
    rec, ch, store, _ = make(tmp_path, schwab=sc)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)
    for i in range(0, 130, 5):
        rec.tick(et(2026, 12, 3, 10, 0, 0) + timedelta(seconds=i))
    gaps = store.events("quote_gap")
    assert len(gaps) == 3 and gaps[1]["detail"].endswith("count=13")
    sc.result = "echo"
    rec.tick(et(2026, 12, 3, 10, 3))
    assert len(store.events("quote_ok")) == 1


def test_poll_error_label(tmp_path):
    class Boom(FakeSchwab):
        def quotes(self, symbols):
            raise RuntimeError("x")
    rec, ch, store, _ = make(tmp_path, schwab=Boom())
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)
    rec.tick(et(2026, 12, 3, 10, 0, 5))
    assert len(store.events("poll_error")) == 1 and not store.events("alert_error")


def test_settlement_kinds(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0),
                  "Sell SPY 600C n Buy 601C n collect $50 for 12/4")
    rec.tick(et(2026, 12, 4, 16, 0, 5))
    assert [tuple(r) for r in store.conn.execute("select underlying, kind from settlements")] \
        == [("SPY", "close")]       # 16:00: indexes settle at 16:15


def test_restart_after_window_still_settles(tmp_path):
    rec, ch, store, sc = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)
    rec.tick(et(2026, 12, 4, 16, 30))       # R44: 16:30 is inside the window: a full poll
    assert "$SPX" in sc.calls[0]
    assert store.conn.execute("select value from settlements").fetchone()[0] == 7450.0
    assert len(store.events("settlement")) == 3
    rec.tick(et(2026, 12, 4, 16, 31))
    assert len(store.events("settlement")) == 3


def test_stale_quote_not_used_and_missed_once(tmp_path):
    class Stale(FakeSchwab):
        def quotes(self, symbols):
            self.calls.append(list(symbols))
            return {s: Quote(s, et(2026, 12, 4, 15, 59), 1, 1, 7000.0) for s in symbols}
    rec, ch, store, sc = make(tmp_path, schwab=Stale())
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)
    rec.tick(et(2026, 12, 4, 16, 15, 5))
    rec.tick(et(2026, 12, 4, 16, 30))
    assert store.conn.execute("select count(*) from settlements").fetchone()[0] == 0
    assert not store.events("settlement_missed")
    rec.tick(et(2026, 12, 4, 17, 0, 1))
    rec.tick(et(2026, 12, 4, 17, 1))
    assert len(store.events("settlement_missed")) == 3


def test_main_exits_3_when_login_lapses(tmp_path):
    from desk.books.recorder import main
    tok = tmp_path / "tok.json"
    tok.write_text("{}")
    s = BooksSettings(_env_file=None, SCHWAB_APP_KEY="k", SCHWAB_APP_SECRET="s",
                      SCHWAB_TOKEN_PATH=str(tok), BOOKS_DB_PATH=str(tmp_path / "b.db"),
                      CHANNELS_DB_PATH=str(tmp_path / "c.db"))
    sc = FakeSchwab(None)
    sc.last_error = "RefreshExpired"
    assert main(settings=s, schwab=sc, sleep=lambda x: None) == 3
    sc.last_error = None
    sc.token_expires_at = lambda: datetime(2020, 1, 1, tzinfo=timezone.utc)
    assert main(settings=s, schwab=sc, sleep=lambda x: None) == 3


def test_main_sleep_is_drift_free(tmp_path):
    from desk.books.recorder import main
    tok = tmp_path / "tok.json"
    tok.write_text("{}")
    s = BooksSettings(_env_file=None, SCHWAB_APP_KEY="k", SCHWAB_APP_SECRET="s",
                      SCHWAB_TOKEN_PATH=str(tok), BOOKS_DB_PATH=str(tmp_path / "b.db"),
                      CHANNELS_DB_PATH=str(tmp_path / "c.db"))
    t = iter([100.0, 100.8, 200.0, 205.0])  # tick took 0.8 s, then 5 s (> interval)
    sleeps = []

    def sleep(x):
        sleeps.append(x)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    import desk.books.recorder as R
    orig = R.in_quote_window
    R.in_quote_window = lambda now: True
    try:
        try:
            main(settings=s, schwab=FakeSchwab(), sleep=sleep, mono=lambda: next(t))
        except KeyboardInterrupt:
            pass
    finally:
        R.in_quote_window = orig
    assert sleeps == [pytest.approx(2.2), 0.0]


def test_unsupported_underlying_entry_skipped_rest_of_message_watched(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 2, 16, 25),
                  "Two ideas. First a stock one, MSFT Sell 410P then Buy 405P (Friday). Second: " + TEXT)
    rec.tick(et(2026, 12, 2, 16, 25))
    assert "SPXW  261204C07400000" in watched(store)
    assert not any("MSFT" in s for s in watched(store))
    [ev] = store.events("unsupported_underlying")
    assert ev["detail"] == "event 1"
    assert store.events("alert_error") == []


# --- R44: polling window from 20:00 ET the evening before a session to 17:00 ET -------------

def test_quote_window_evening_before_session_through_1700():
    assert in_quote_window(et(2026, 12, 2, 21, 0))       # Wed 21:00 before Thu session
    assert not in_quote_window(et(2026, 12, 4, 18, 0))   # Fri 18:00 before the weekend
    assert in_quote_window(et(2026, 12, 6, 20, 30))      # Sun 20:30 before Mon session
    assert in_quote_window(et(2026, 12, 3, 3, 0))        # Thu 03:00
    assert not in_quote_window(et(2026, 12, 3, 17, 30))  # Thu 17:30
    assert in_quote_window(et(2026, 12, 3, 17, 0))
    assert not in_quote_window(et(2026, 12, 3, 19, 59))
    assert in_quote_window(et(2026, 12, 3, 20, 0))
    assert not in_quote_window(et(2026, 12, 5, 21, 0))   # Sat evening: Sunday is no session


def test_evening_poll_watches_next_session_and_never_settles(tmp_path):
    rec, ch, store, sc = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)    # expires Fri 12/4
    rec.tick(et(2026, 12, 3, 21, 0))
    assert sc.calls and "$SPX" in sc.calls[0]
    assert store.conn.execute("select count(*) from settlements").fetchone()[0] == 0
    rec.tick(et(2026, 12, 4, 21, 0))        # Fri evening: outside the window, nothing polled
    assert len(sc.calls) == 2       # the evening poll: watch/underlyings, then the chain


# --- C1: near-the-money chains for our own books ---------------------------------------------

class SpotSchwab(FakeSchwab):
    """Echo fake with realistic per-underlying last prices."""
    SPOT = {"$SPX": 7403.2, "$XSP": 740.4, "SPY": 740.6}

    def quotes(self, symbols):
        self.calls.append(list(symbols))
        return {s: Quote(s, self.ts, 1.0, 1.2, self.SPOT.get(s, 1.1)) for s in symbols}


def chunks(sc):
    """Chain requests: every call that is not the watch/underlying request."""
    return [c for c in sc.calls if "$SPX" not in c]


def cycles(sc):
    return -(-len(chunks(sc)) // 8)     # 1430 symbols = 8 chunks of <= 200


def test_chain_symbols_spx():
    syms = chain_symbols("SPX", 7403.2, date(2026, 12, 3))
    assert len(syms) == 610 == len(set(syms))
    strikes = {int(s[-8:]) // 1000 for s in syms}
    assert min(strikes) == 7255 and max(strikes) == 7555
    assert {s[12] for s in syms} == {"C", "P"}
    assert {s[:6].strip() for s in syms} == {"SPXW"}
    assert syms == chain_symbols("SPX", 7403.2, date(2026, 12, 3))


def test_chain_symbols_skip_weekend_and_holiday():
    exp = lambda syms: sorted({s[6:12] for s in syms})
    # Wed 12/23: 12/23, 12/24, (12/25 holiday), 12/28, 12/29, 12/30
    assert exp(chain_symbols("SPX", 7400, date(2026, 12, 23))) == \
        ["261223", "261224", "261228", "261229", "261230"]
    # a Saturday starts at the next session
    assert exp(chain_symbols("XSP", 740, date(2026, 12, 5)))[0] == "261207"
    assert len(exp(chain_symbols("XSP", 740, date(2026, 12, 5)))) == 5


def test_chain_symbols_xsp_and_spy_rounding():
    x = chain_symbols("XSP", 740.4, date(2026, 12, 3))
    assert len(x) == 5 * 41 * 2 == 410
    assert {int(s[-8:]) // 1000 for s in x} == set(range(720, 761))
    assert {s[:6].strip() for s in x} == {"XSP"}
    y = chain_symbols("SPY", 740.6, date(2026, 12, 3))
    assert {int(s[-8:]) // 1000 for s in y} == set(range(721, 762))
    assert {s[:6].strip() for s in y} == {"SPY"}


def test_chain_polled_with_empty_watch_table(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    rec.tick(et(2026, 12, 3, 10, 0))
    assert watched(store) == set()
    assert sorted(sc.calls[0]) == ["$SPX", "$XSP", "SPY"]
    assert len(sc.calls) == 2 and len(sc.calls[1]) == 200      # one chunk on the first tick
    for i in range(1, 9):
        rec.tick(et(2026, 12, 3, 10, 0, 3 * i))
    assert [len(c) for c in chunks(sc)] == [200] * 7 + [30]
    n = store.conn.execute("select count(*) from quotes").fetchone()[0]
    assert n == 3 + 1430


def test_chain_not_polled_outside_window(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    rec.tick(et(2026, 12, 3, 18, 0))
    rec.tick(et(2026, 12, 5, 12, 0))
    assert sc.calls == []


def test_chain_cadence_fast_in_session(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    t0 = et(2026, 12, 3, 10, 0)
    for i in range(0, 150, 3):
        rec.tick(t0 + timedelta(seconds=i))
    assert len(chunks(sc)) == 24 and cycles(sc) == 3   # t=0, 60, 120: one cycle per minute
    assert len(sc.calls) == 50 + 24


def test_chain_cadence_slow_in_evening(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    t0 = et(2026, 12, 2, 21, 0)
    for i in range(0, 633, 3):
        rec.tick(t0 + timedelta(seconds=i))
    assert cycles(sc) == 3 and len(chunks(sc)) == 24    # 21:00, 21:05, 21:10
    # the evening chain targets the next session
    assert min(s[6:12] for s in chunks(sc)[0]) == "261203"


def test_chain_fast_until_settle_time_then_slow(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    for i in range(0, 120, 3):
        rec.tick(et(2026, 12, 3, 16, 14) + timedelta(seconds=i))   # 16:14 -> 16:16
    assert cycles(sc) == 2   # fast before 16:15, then slow


def test_chain_symbols_not_watched_nor_requested_twice(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0),
                  "Sell SPX 7400C n Buy 7415C n collect $750 for 12/3")
    rec.tick(et(2026, 12, 3, 10, 0, 5))
    assert len(watched(store)) == 10
    assert not any(s.startswith("SPXW  261203P") for s in watched(store))
    sent = [s for c in sc.calls for s in c]
    assert len(sent) == len(set(sent))
    assert "SPXW  261203C07400000" in sc.calls[0] and "SPXW  261203C07400000" not in sc.calls[1]


def test_chain_failure_keeps_watch_quotes(tmp_path):
    class ChainDown(SpotSchwab):
        def quotes(self, symbols):
            if "$SPX" not in symbols:
                self.calls.append(list(symbols))
                raise RuntimeError("x")
            return super().quotes(symbols)
    rec, ch, store, sc = make(tmp_path, schwab=ChainDown())
    rec.tick(et(2026, 12, 3, 10, 0))
    assert store.conn.execute("select count(*) from quotes").fetchone()[0] == 3
    gaps = store.events("chain_gap")
    assert len(gaps) == 1 and gaps[0]["detail"] == "RuntimeError count=1"
    assert not store.events("quote_gap") and rec.auth_failures == 0


def test_settlements_for_chain_underlyings_without_watch_rows(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    sc.ts = et(2026, 12, 3, 16, 16)
    rec.tick(et(2026, 12, 3, 16, 15, 5))
    rows = {tuple(r) for r in store.conn.execute("select underlying, kind from settlements")}
    assert rows == {("SPX", "pm_close"), ("XSP", "pm_close"), ("SPY", "close")}
    assert watched(store) == set()


def test_settlement_missed_covers_chain_underlyings(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=FakeSchwab(None))
    rec.tick(et(2026, 12, 3, 17, 0, 1))
    rec.tick(et(2026, 12, 3, 17, 1))
    assert sorted(e["detail"] for e in store.events("settlement_missed")) == \
        ["SPX 2026-12-03", "SPY 2026-12-03", "XSP 2026-12-03"]


def test_chain_no_spot_once_per_underlying_per_day(tmp_path):
    class NoSpy(SpotSchwab):
        def quotes(self, symbols):
            out = super().quotes(symbols)
            out.pop("SPY", None)
            return out
    rec, ch, store, sc = make(tmp_path, schwab=NoSpy())
    for i in range(0, 200, 3):
        rec.tick(et(2026, 12, 3, 10, 0) + timedelta(seconds=i))
    ev = store.events("chain_no_spot")
    assert [e["detail"] for e in ev] == ["SPY 2026-12-03"]
    assert not any(s.startswith("SPY   ") for c in sc.calls for s in c)
    rec.tick(et(2026, 12, 4, 10, 0))
    assert len(store.events("chain_no_spot")) == 2


def test_request_count_under_schwab_limit(tmp_path):
    import math
    from desk.books.schwab import MAX_SYMBOLS
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    for i in range(3):      # about 20 watched symbols per poll plus the underlyings
        rec.store.add_watch(f"SPXW  261203C0{7400 + 5 * i}000", "SPX", date(2026, 12, 3),
                            et(2026, 12, 3, 9, 0), "t")
    for i in range(17):
        rec.store.add_watch(f"SPXW  261204C0{7400 + 5 * i}000", "SPX", date(2026, 12, 4),
                            et(2026, 12, 3, 9, 0), "t")
    for i in range(0, 60, 3):
        rec.tick(et(2026, 12, 3, 10, 0) + timedelta(seconds=i))
    reqs = sum(math.ceil(len(c) / MAX_SYMBOLS) for c in sc.calls)
    assert 20 < reqs <= rec.s.SCHWAB_MAX_REQ_PER_MIN


def test_chain_one_chunk_per_tick(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=SpotSchwab())
    t0 = et(2026, 12, 3, 10, 0)
    for i in range(0, 70, 3):
        n = len(sc.calls)
        rec.tick(t0 + timedelta(seconds=i))
        assert len(sc.calls) - n <= 2       # watch/underlyings + at most one chain chunk
    assert all(len(c) <= 200 for c in chunks(sc))


class FlakyChain(SpotSchwab):
    def __init__(self, fail_chunks):
        super().__init__()
        self.fail_chunks, self.n = set(fail_chunks), 0

    def quotes(self, symbols):
        if "$SPX" in symbols:
            return super().quotes(symbols)
        self.n += 1
        if self.n in self.fail_chunks:
            self.calls.append(list(symbols))
            self.last_error = "RateLimited"
            return None
        return super().quotes(symbols)


def test_failed_chunk_loses_only_that_chunk(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=FlakyChain({2}))
    for i in range(0, 24, 3):
        rec.tick(et(2026, 12, 3, 10, 0, i))
    assert [len(c) for c in chunks(sc)] == [200] * 7 + [30]
    n = store.conn.execute("select count(*) from quotes where symbol not in ('$SPX','$XSP','SPY')"
                           ).fetchone()[0]
    assert n == 1430 - 200
    [g] = store.events("chain_gap")
    assert g["detail"] == "RateLimited count=1"
    assert not store.events("quote_gap") and rec.auth_failures == 0


def test_chain_gap_rate_limited_and_counts_reset(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=FlakyChain(set(range(1, 21))))
    for i in range(0, 130, 3):      # every chunk of ~2 cycles fails
        rec.tick(et(2026, 12, 3, 10, 0) + timedelta(seconds=i))
    gaps = store.events("chain_gap")
    assert len(gaps) == 3 and gaps[0]["detail"] == "RateLimited count=1"
    assert gaps[1]["detail"] == "RateLimited count=9"       # 60 s later: 8 chunks of cycle 1 + first of cycle 2
    sc.fail_chunks = set()
    rec.tick(et(2026, 12, 3, 10, 3))        # next cycle: success resets the count
    assert rec._chain_failed == 0


# --- daily bars (own books) ------------------------------------------------------------------

from desk.books.model import DailyBar

BAR_SYMBOLS = ["$SPX", "$XSP", "SPY"]


class BarSchwab(SpotSchwab):
    def __init__(self, fail=False):
        super().__init__()
        self.bar_calls, self.fail = [], fail

    def daily_bars(self, symbol, years=2):
        self.bar_calls.append(symbol)
        if self.fail:
            self.last_error = "HTTP500"
            return None
        return [DailyBar(date(2026, 12, 2), 1.0, 2.0, 0.5, 1.5)]


def bar_rows(store):
    return store.conn.execute("select symbol, count(*) from daily_bars group by symbol order by 1"
                              ).fetchall()


def test_daily_bars_fetched_on_first_poll_only_until_after_1620(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=BarSchwab())
    t0 = et(2026, 12, 3, 10, 0)
    for i in range(0, 300, 3):
        rec.tick(t0 + timedelta(seconds=i))
    assert sc.bar_calls == BAR_SYMBOLS
    assert [tuple(r) for r in bar_rows(store)] == [("$SPX", 1), ("$XSP", 1), ("SPY", 1)]
    assert [e["detail"] for e in store.events("daily_bars")] == \
        ["$SPX 1", "$XSP 1", "SPY 1"]
    rec.tick(et(2026, 12, 3, 16, 10))
    assert len(sc.bar_calls) == 3
    rec.tick(et(2026, 12, 3, 16, 21))
    assert len(sc.bar_calls) == 6
    rec.tick(et(2026, 12, 3, 16, 40))
    rec.tick(et(2026, 12, 3, 16, 59))
    assert len(sc.bar_calls) == 6       # once per session day after 16:20
    rec.tick(et(2026, 12, 4, 10, 0))
    assert len(sc.bar_calls) == 6       # no refetch next morning; the post-close fetch is due
    rec.tick(et(2026, 12, 4, 16, 21))
    assert len(sc.bar_calls) == 9


def test_daily_bars_failure_records_gap_and_does_not_block_quotes(tmp_path):
    rec, ch, store, sc = make(tmp_path, schwab=BarSchwab(fail=True))
    rec.tick(et(2026, 12, 3, 10, 0))
    assert [e["detail"] for e in store.events("daily_bars_gap")] == \
        ["$SPX HTTP500", "$XSP HTTP500", "SPY HTTP500"]
    assert not store.events("daily_bars")
    assert store.conn.execute("select count(*) from quotes").fetchone()[0] >= 3
    rec.tick(et(2026, 12, 3, 10, 0, 3))
    assert len(sc.bar_calls) == 3       # a failed fetch is not retried every tick
    rec.tick(et(2026, 12, 3, 10, 11))
    assert len(sc.bar_calls) == 6       # but is retried after 10 minutes


def test_daily_bars_exception_does_not_block_quotes(tmp_path):
    class Boom(BarSchwab):
        def daily_bars(self, symbol, years=2):
            raise RuntimeError("x")
    rec, ch, store, sc = make(tmp_path, schwab=Boom())
    rec.tick(et(2026, 12, 3, 10, 0))
    assert store.conn.execute("select count(*) from quotes").fetchone()[0] >= 3
    assert [e["detail"] for e in store.events("daily_bars_gap")][0] == "$SPX RuntimeError"


def test_recorder_opens_books_db_with_a_5s_timeout(tmp_path, monkeypatch):
    import desk.books.recorder as recorder
    got = []
    real = recorder.BooksStore
    monkeypatch.setattr(recorder, "BooksStore",
                        lambda path, timeout=None: got.append(timeout) or real(path, timeout))
    tok = tmp_path / "tok.json"
    tok.write_text("{}")
    s = BooksSettings(_env_file=None, SCHWAB_APP_KEY="k", SCHWAB_APP_SECRET="s",
                      SCHWAB_TOKEN_PATH=str(tok), BOOKS_DB_PATH=str(tmp_path / "b.db"),
                      CHANNELS_DB_PATH=str(tmp_path / "c.db"))
    sc = FakeSchwab(None)
    sc.last_error = "RefreshExpired"
    assert recorder.main(settings=s, schwab=sc, sleep=lambda x: None) == 3
    assert got == [5.0]


# --- watch-only single options (owner 2026-12-07: record MK option prices until Dec 17) --------

MK = "buy  ABCD 100C at 2.5 for 12/9 Targets $3/3.9/5 SL 1.25  -XX"


def test_single_option_alert_watched_not_traded(tmp_path):
    rec, ch, store, sc = make(tmp_path)
    ch.save_event("-1001431432035", 5, "new", et(2026, 12, 7, 9, 36), MK)
    rec.tick(et(2026, 12, 7, 9, 37))
    assert watched(store) == {"ABCD  261209C00100000"}
    assert store.active_underlyings(date(2026, 12, 7)) == ["ABCD"]
    [ev] = store.events("watch_only")
    assert ev["detail"] == "event 1 ABCD"
    rec.tick(et(2026, 12, 7, 9, 38))                     # polled with the stock itself
    assert any("ABCD  261209C00100000" in c and "ABCD" in c for c in sc.calls)


def test_single_option_only_rc_channel_and_until_dec17(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 7, 9, 36), MK)
    ch.save_event("-1001431432035", 2, "new", et(2026, 12, 18, 9, 36),
                  MK.replace("12/9", "12/21"))
    rec.tick(et(2026, 12, 18, 9, 37))
    assert watched(store) == set()


def test_parse_single_options_dates():
    from desk.books.watch_only import parse_single_options
    [o] = parse_single_options(MK, et(2026, 12, 7, 9, 36))
    assert (o.ticker, o.strike, o.right, o.price, o.expiry, o.targets, o.stop) == (
        "ABCD", 100.0, "C", 2.5, date(2026, 12, 9), (3.0, 3.9, 5.0), 1.25)
    assert parse_single_options(MK.replace("12/9", "1/8"), et(2026, 12, 7, 9, 36))[0].expiry == \
        date(2027, 1, 8)
    assert parse_single_options(MK.replace("12/9", "12/12"), et(2026, 12, 7, 9, 36)) == []  # Sat
    assert parse_single_options(MK.replace("12/9", "12/4"), et(2026, 12, 7, 9, 36)) == []   # past
    assert parse_single_options("Sell SPX 7400C n Buy 7415C n collect $750 for Friday",
                                et(2026, 12, 7, 9, 36)) == []
