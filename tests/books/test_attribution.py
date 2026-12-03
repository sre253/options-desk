from dataclasses import replace

import pytest

from desk.books.account import DayRecord, EquityPoint
from desk.books.attribution import attribute, funnel, reconcile
from desk.books.followers import DecisionRow, DisciplinedBook, FollowBook
from desk.books.replay import BookResult
from desk.books.followers import TradeRecord
from tests.books.test_followers import BIG, DAY, ENTRY_A, at, ev, run, spread


def trade(key, pnl, closed=True, entry=5.0, exit=None):
    return TradeRecord(key, at(10, 0), entry, at(11, 0) if closed else None, exit,
                       "x" if closed else "open", pnl, False)


def result(name, trades, equity_end=None, open_marks=None, open_qty=None, decisions=()):
    eq = [EquityPoint(at(9, 30), 1000.0, False)]
    if equity_end is not None:
        eq.append(EquityPoint(at(16, 15), equity_end, False))
    return BookResult(name, trades, eq, list(decisions), DayRecord(DAY, 1000.0, 0, 0.0, 0.0, False),
                      open_marks or {}, open_qty or {})


def test_three_groups_sum_to_total():
    f = result("f", [trade("A", 200), trade("B", -300)])
    d = result("d", [trade("A", 120), trade("C", 90)])
    a = attribute(f, d)
    assert a.follower_only == -300
    assert a.disciplined_only == 90
    assert a.both_filled == -80
    assert a.follower_only * -1 + a.disciplined_only + a.both_filled == a.total_diff == 310


def test_unfilled_by_both_excluded():
    f = result("f", [trade("A", 10)])
    d = result("d", [trade("A", 5)])
    a = attribute(f, d)
    assert [r.key for r in a.per_alert] == ["A"]
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, ENTRY_A, at(10, 1))]
    fn = funnel(result("f", [], decisions=[]), events)
    assert fn.received == 2 and fn.filled == 0


def test_open_position_uses_cutoff_mark_and_commissions():
    # entry 5.00, last mark 3.00, commissions paid 2.50 -> own pnl 197.50
    f = result("f", [trade("A", 197.5, closed=False, exit=3.0)], open_marks={"A": 3.0})
    d = result("d", [])
    assert attribute(f, d).follower_only == pytest.approx(197.5)
    # explicit cutoff mark 4.00 -> (5 - 4) * 100 - 2.50
    assert attribute(f, d, {"A": 4.0}).follower_only == pytest.approx(97.5)
    # qty 2: (5 - 3) * 100 * 2 - 5.00
    f2 = result("f", [trade("A", 395.0, closed=False, exit=3.0)], open_marks={"A": 3.0},
                open_qty={"A": 2})
    assert attribute(f2, d).follower_only == pytest.approx(395.0)


def test_reconciliation_tolerates_float_noise():
    ps = [0.1, 0.2, 0.3, 0.7, 1.1, 2.3, 4.1]
    f = result("f", [trade(str(i), p) for i, p in enumerate(ps)], equity_end=1000.0 + sum(ps))
    d = result("d", [trade(str(i), p * 3) for i, p in enumerate(ps)],
               equity_end=1000.0 + sum(p * 3 for p in ps))
    a = attribute(f, d)
    eq, residual, ok = reconcile(f, d, a)
    assert ok and abs(residual) <= 0.01 * len(ps)
    bad = result("d", [trade("0", 1.0)], equity_end=1100.0)
    assert reconcile(f, bad, attribute(f, bad))[2] is False


def test_funnel_follow_and_disciplined():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.20, 7.40)
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, ENTRY_A, at(10, 0, 5), msg=1),
              ev(3, "Sell SPX 7410C n Buy 7430C collect $100 for 2/30", at(10, 0, 10))]
    res = run(events, quotes, [FollowBook("1k"), DisciplinedBook("10k", limits=BIG),
                               DisciplinedBook("1k")], settlements={"SPX": 7401.0})
    f = funnel(res["t1_follow/1k"], events)
    assert (f.received, f.supported) == (2, 1)
    assert f.affordable == 0 and f.filled == 0       # 20-wide needs $1270 collateral
    d = funnel(res["t1_disciplined/10k"], events)
    assert (d.received, d.supported, d.affordable, d.filled, d.closed) == (2, 1, 1, 1, 1)
    small = funnel(res["t1_disciplined/1k"], events)
    assert small.affordable == 0 and small.filled == 0


def test_report_cli_smoke(tmp_path):
    from datetime import timezone
    from desk.books.model import Quote
    from desk.books.report import main
    from desk.books.store import BooksStore
    from desk.channels import ChannelStore
    cdb, bdb = str(tmp_path / "channels.db"), str(tmp_path / "books.db")
    cs = ChannelStore(cdb)
    t = at(10, 0).astimezone(timezone.utc)
    secret = "collect $730 for today"
    cs.save_event("OptionT1", 1, "new", t, f"Sell SPX 7410C n Buy 7430C n {secret}",
                  read_at=t.isoformat())
    cs.conn.close()
    store = BooksStore(bdb)
    store.add_quotes(spread(7410, 7430, at(10, 0), at(10, 2), 7.20, 7.40), "schwab")
    store.add_settlement("SPX", DAY, 7401.0, "pm")
    store.conn.close()
    out = tmp_path / "rep" / "books-test.md"
    assert main(["--day", "2026-12-04", "--books-db", bdb, "--channels-db", cdb,
                 "--out", str(out)]) == 0
    text = out.read_text()
    assert "reproducible: yes" in text
    assert "differences are disciplined minus follower" in text
    assert "Sell SPX" not in text and secret not in text
    assert (tmp_path / "rep" / "books-test-t1_follow-10k-trades.csv").exists()
    assert (tmp_path / "rep" / "books-test-t1_disciplined-1k-equity.csv").exists()
