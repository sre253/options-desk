from datetime import date

from desk.books.scorecard import build
from desk.books.store import BooksStore

D1, D2 = date(2026, 12, 3), date(2026, 12, 4)


def row(account, day, realised, trades, wins=0, losses=0, worst=0.0, breach=0, marked=0.0):
    return dict(account=account, day=day, pnl=round(realised + marked, 2), realised=realised,
                marked=marked, trades=trades, wins=wins, losses=losses, worst_loss=worst,
                breach=breach)


def test_two_days_give_cumulative_pnl_and_trade_counts():
    store = BooksStore(":memory:")
    store.put_book_days([
        row("t1_follow/10k", D1, 100.0, 2, 1, 1, -50.0),
        row("rc_fade/10k", D1, -20.0, 1, 0, 1, -20.0, 1),
        row("t1_follow/10k", D2, 40.5, 1, 1, 0),
        row("rc_fade/10k", D2, 30.0, 2, 2, 0),
        row("rc_follow/10k", D2, -10.0, 1, 0, 1, -10.0),
    ])
    # upsert: a re-written day replaces its row
    store.put_book_days([row("rc_fade/10k", D2, 35.0, 2, 2, 0)])
    lines = build(store, D2).splitlines()
    assert lines[0] == "options-desk books scorecard 2026-12-04"
    assert ("t1_follow/10k: +$40.50 · marked +$0.00 | +$140.50 (marked +$0.00) since 2026-12-03 "
            "| 1 (3) | 1/0 | 0") in lines
    assert ("rc_fade/10k: +$35.00 · marked +$0.00 | +$15.00 (marked +$0.00) since 2026-12-03 "
            "| 2 (3) | 2/0 | 1") in lines
    assert ("rc_follow/10k: -$10.00 · marked +$0.00 | -$10.00 (marked +$0.00) since "
            "2026-12-04 | 1 (1) | 0/1 | 0") in lines
    assert ("rc_fade/10k: +$35.00 (marked +$0.00) | t1_follow/10k +$40.50 (diff -$5.50) | "
            "rc_follow/10k -$10.00 (diff +$45.00)") in lines
    # the first day's scorecard ignores later rows
    assert ("t1_follow/10k: +$100.00 · marked +$0.00 | +$100.00 (marked +$0.00) since "
            "2026-12-03 | 2 (2) | 1/1 | 0") in build(store, D1).splitlines()


def test_marked_pnl_is_separate_and_not_in_cumulative_realised():
    store = BooksStore(":memory:")
    store.put_book_days([row("premium/1k", D1, 0.0, 1, marked=-8.0),
                         row("premium/1k", D2, 12.0, 2, 1, 0, marked=5.5)])
    lines = build(store, D2).splitlines()
    assert ("premium/1k: +$12.00 · marked +$5.50 | +$12.00 (marked -$2.50) since 2026-12-03 "
            "| 2 (3) | 1/0 | 0") in lines
    assert any(line.startswith("premium/1k: +$12.00 (marked +$5.50) | t1_follow/10k n/a")
               for line in lines)


def test_no_rows_for_the_day():
    assert "no book days recorded" in build(BooksStore(":memory:"), D2)
