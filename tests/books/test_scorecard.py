from datetime import date

from desk.books.scorecard import build, header
from desk.books.store import BooksStore

D1, D2 = date(2026, 12, 3), date(2026, 12, 4)


def row(account, day, realised, trades, wins=0, losses=0, worst=0.0, breach=0, marked=0.0):
    return dict(account=account, day=day, pnl=round(realised + marked, 2), realised=realised,
                marked=marked, trades=trades, wins=wins, losses=losses, worst_loss=worst,
                breach=breach)


def test_phone_layout_blocks_and_cumulative():
    store = BooksStore(":memory:")
    store.put_book_days([
        row("t1_follow/10k", D1, 100.0, 2, 1, 1, -50.0),
        row("rc_fade/10k", D1, -20.0, 1, 0, 1, -20.0, 1),
        row("t1_follow/10k", D2, 40.5, 1, 1, 0),
        row("rc_fade/10k", D2, 30.0, 2, 2, 0),
        row("rc_follow/10k", D2, -10.0, 1, 0, 1, -10.0),
        row("premium/10k", D2, 0.0, 0),
        row("rc_follow/unlimited", D2, -10.0, 1, 0, 1),
        row("rc_follow/1k", D2, 5.0, 1, 1, 0),
        row("t1_follow/1k", D2, 0.0, 0),
    ])
    store.put_book_days([row("rc_fade/10k", D2, 35.0, 2, 2, 0)])    # upsert replaces the day
    text = build(store, D2)
    lines = text.splitlines()
    assert lines[0] == header(D2) == "📊 Books · Fri Dec 4"
    i = lines.index("FOLLOW")
    assert lines[i + 1:i + 6] == ["rc_follow  -$10.00", "  1 trade · 0W 1L",
                                  "t1_follow  +$40.50", "  1 trade · 1W 0L", "  since Dec 3: +$140.50"]
    j = lines.index("OWN")
    assert lines[j + 1:j + 5] == ["rc_fade  +$35.00", "  2 trades · 2W 0L", "  since Dec 3: +$15.00",
                                  "No trades: premium"]
    assert lines[-2:] == ["1K ACCOUNTS", "rc_follow  +$5.00"]
    assert "unlimited" not in text and max(len(x) for x in lines) <= 40
    # the first day's card ignores later rows
    assert "t1_follow  +$100.00" in build(store, D1).splitlines()


def test_open_pnl_and_breach_lines():
    store = BooksStore(":memory:")
    store.put_book_days([row("premium/10k", D1, 0.0, 1, marked=-8.0),
                         row("premium/10k", D2, 12.0, 2, 1, 0, breach=1, marked=5.5)])
    lines = build(store, D2).splitlines()
    i = lines.index("premium  +$17.50")
    assert lines[i + 1:i + 5] == ["  2 trades · 1W 0L", "  of which open +$5.50",
                                  "  since Dec 3: +$9.50", "  ⚠ 1 cap breach"]


def test_no_rows_for_the_day():
    assert "no book days recorded" in build(BooksStore(":memory:"), D2)
