from datetime import date, datetime, timezone

from desk.books.model import DailyBar, Quote
from desk.books.store import BooksStore

T = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


def test_add_quotes_idempotent(tmp_path):
    s = BooksStore(tmp_path / "b.db")
    q = Quote("$SPX", T, 1.0, 2.0, 1.5)
    assert s.add_quotes([q], "schwab") == 1
    assert s.add_quotes([q], "schwab") == 0
    assert s.conn.execute("select count(*) from quotes").fetchone()[0] == 1


def test_active_watch_filters_expired(tmp_path):
    s = BooksStore(tmp_path / "b.db")
    s.add_watch("A", "SPX", date(2026, 12, 3), T, "r")
    s.add_watch("B", "SPX", date(2026, 12, 4), T, "r")
    assert s.active_watch(date(2026, 12, 4)) == ["B"]


def test_cursor_and_settlement_once(tmp_path):
    s = BooksStore(tmp_path / "b.db")
    assert s.cursor("c") == 0
    s.set_cursor("c", 5)
    s.set_cursor("c", 7)
    assert s.cursor("c") == 7
    assert s.add_settlement("SPX", date(2026, 12, 4), 1.0, "pm_close")
    assert not s.add_settlement("SPX", date(2026, 12, 4), 2.0, "pm_close")


def test_daily_bars_roundtrip(tmp_path):
    s = BooksStore(tmp_path / "b.db")
    bars = [DailyBar(date(2026, 12, d), 1.0 + d, 2.0 + d, 0.5, 1.5 + d) for d in (1, 2, 3)]
    assert s.add_daily_bars("$XSP", bars) == 3
    assert s.daily_bars("$XSP", date(2026, 12, 4), 2) == bars[1:]
    s.add_daily_bars("$XSP", bars[:1])
    assert s.conn.execute("select count(*) from daily_bars").fetchone()[0] == 3
    assert s.daily_bars("$XSP", date(2026, 12, 3), 5) == bars[:2]       # day < before
    assert s.daily_bars("SPY", date(2026, 12, 4), 2) == []


def test_screen_reads_skip_rows_without_posted_at(tmp_path):
    s = BooksStore(tmp_path / "b.db")
    s.put_screen_read("T1", 1, "h1", T.isoformat(), "m", "v", "ok", "[]", T)
    s.put_screen_read("T1", 2, "h2", "", "m", "v", "ok", "[]", T)
    s.put_screen_read("T1", 3, "h3", "not a time", "m", "v", "ok", "[]", T)
    with s.conn:
        s.conn.execute("update screen_reads set posted_at=null where message_id=3")
    s.put_screen_read("T1", 4, "h4", "garbage", "m", "v", "ok", "[]", T)
    assert s.screen_reads("T1") == {1: (T, [], T)}


def test_store_adds_no_quotes_index_beyond_the_key_and_seen(tmp_path):
    # a new index would be built under an exclusive lock on the live db: none is added
    s = BooksStore(tmp_path / "b.db")
    names = {r[1] for r in s.conn.execute("pragma index_list(quotes)")}
    assert names == {"quotes_key", "quotes_seen"}


def test_quote_index_is_not_built_at_startup_and_the_script_builds_it(tmp_path):
    import importlib.util
    from pathlib import Path
    from desk.books.sim import ET
    s = BooksStore(tmp_path / "b.db")
    assert not s.has_quote_index()
    s.conn.close()
    spec = importlib.util.spec_from_file_location(
        "build_quote_index", Path(__file__).parents[2] / "scripts" / "build_quote_index.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    noon = datetime(2026, 12, 4, 12, 0, tzinfo=ET)
    evening = datetime(2026, 12, 4, 18, 0, tzinfo=ET)
    db = str(tmp_path / "b.db")
    assert mod.main(["--db", db], now=noon) == 2               # recorder may be writing
    assert not BooksStore(db).has_quote_index()
    assert mod.main(["--db", str(tmp_path / "missing.db")], now=evening) == 2
    assert mod.main(["--db", db], now=evening) == 0
    assert BooksStore(db).has_quote_index()


def test_store_timeout_defaults_to_5_and_is_a_parameter(tmp_path):
    import inspect
    import sqlite3
    import time
    assert inspect.signature(BooksStore).parameters["timeout"].default == 5.0
    a = BooksStore(tmp_path / "b.db")
    b = BooksStore(tmp_path / "b.db", timeout=0.1)
    a.conn.execute("insert into recorder_events (ts, kind) values ('t', 'k')")   # held open
    t0 = time.monotonic()
    try:
        b.conn.execute("insert into recorder_events (ts, kind) values ('t', 'k')")
        raise AssertionError("expected a lock error")
    except sqlite3.OperationalError:
        pass
    assert time.monotonic() - t0 < 2
    a.conn.rollback()
