from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from desk.books.model import Quote
from desk.books.recorder import Recorder, in_quote_window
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

    def quotes(self, symbols):
        self.calls.append(list(symbols))
        if self.result == "echo":
            return {s: Quote(s, datetime(2026, 12, 4, 21, 15, tzinfo=timezone.utc),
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
    assert sorted(sc.calls[0]) == sorted(watched(store) | {"$SPX"})
    srcs = {r[0] for r in store.conn.execute("select source from quotes")}
    assert srcs == {"schwab"}


def test_after_hours_alert_watched_no_poll(tmp_path):
    rec, ch, store, sc = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 2, 16, 25), TEXT)
    rec.tick(et(2026, 12, 2, 16, 25))
    assert watched(store) and sc.calls == []
    assert not in_quote_window(et(2026, 12, 2, 16, 25))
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
    errs = store.events("alert_error")
    assert len(errs) == 1 and "ValueError" in errs[0]["detail"] and "7400" not in errs[0]["detail"]
    assert "SPXW  261204C07400000" in watched(store)
    assert store.cursor("OptionT1") == 2


def test_settlement_at_1615(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0), TEXT)
    rec.tick(et(2026, 12, 4, 16, 14, 59))
    assert store.conn.execute("select count(*) from settlements").fetchone()[0] == 0
    rec.tick(et(2026, 12, 4, 16, 15, 5))
    rec.tick(et(2026, 12, 4, 16, 15, 10))
    rows = store.conn.execute("select underlying, day, value, kind from settlements").fetchall()
    assert [tuple(r) for r in rows] == [("SPX", "2026-12-04", 7450.0, "pm_close")]
    assert len(store.events("settlement")) == 1


def test_early_close_settlement_time(tmp_path):
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 23, 10, 0),
                  "Sell SPX 7400C n Buy 7415C n collect $750 for 12/24")
    rec.tick(et(2026, 12, 24, 12, 59))
    rec.tick(et(2026, 12, 24, 13, 5))
    assert store.conn.execute("select count(*) from settlements").fetchone()[0] == 0
    rec.tick(et(2026, 12, 24, 13, 15, 1))
    assert store.conn.execute("select count(*) from settlements").fetchone()[0] == 1
    assert in_quote_window(et(2026, 12, 24, 13, 20))
    assert not in_quote_window(et(2026, 12, 24, 13, 21))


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
        assert len(gaps) == 1 and gaps[0]["detail"] == "Boom"


def test_main_exit_codes(tmp_path):
    from desk.books.recorder import main
    base = dict(_env_file=None, SCHWAB_TOKEN_PATH=str(tmp_path / "tok.json"))
    assert main(settings=BooksSettings(**base)) == 2
    assert main(settings=BooksSettings(SCHWAB_APP_KEY="k", SCHWAB_APP_SECRET="s", **base)) == 3
