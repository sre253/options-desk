from datetime import date, datetime, timezone

from desk.books.model import Quote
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
