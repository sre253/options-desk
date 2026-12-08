from datetime import date, datetime, timedelta, timezone

import pytest

from desk.books.account import Limits
from desk.books.followers import DisciplinedBook, FollowBook
from desk.books.model import Quote
from desk.books.replay import ChannelEventRow, ListQuoteSource, ReplayInput, run_replay
from desk.books.schwab import occ_schwab
from desk.books.sim import ET

DAY = date(2026, 12, 4)                    # Friday, not the third Friday: SPXW PM root
BIG = Limits(100000, 5000, 5000, 20000)    # test-only limits so a 20-wide SPX spread passes
CH = "T1"
LONG_BID, LONG_ASK = 1.00, 1.05


def at(h, m, s=0):
    return datetime(2026, 12, 4, h, m, s, tzinfo=ET)


def sym(right, strike):
    return occ_schwab("SPXW", DAY, right, strike)


def ev(eid, text, t, kind="new", msg=None):
    utc = t.astimezone(timezone.utc)
    return ChannelEventRow(eid, CH, eid if msg is None else msg, kind, utc, text, utc)


def spread(short, long, t0, t1, bid, ask, right="C", step=1):
    """Leg quotes every `step` seconds over [t0, t1] whose spread combo is (bid, ask) in both
    the credit (open) and debit (close) orientation."""
    out, t = [], t0
    while t <= t1:
        out.append(Quote(sym(right, short), t, bid + LONG_ASK, ask + LONG_BID))
        out.append(Quote(sym(right, long), t, LONG_BID, LONG_ASK))
        t += timedelta(seconds=step)
    return out


def run(events, quotes, books, settlements=None):
    inp = ReplayInput(DAY, events, ListQuoteSource(quotes), settlements or {}, {})
    return run_replay(inp, books)


def codes(result):
    return [(d.key, d.reasons) for d in result.decisions if not d.accepted]


ENTRY_A = "Sell SPX 7410C n Buy 7430C n collect $730 for today"
ENTRY_B = "Sell SPX 7410C n Buy 7425C n collect $500 for today"


def test_follow_takes_overlap_literally():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + [Quote(sym("C", 7425), at(10, 0, s), 2.0, 2.1) for s in range(60)])
    # 7410/7425 combo credit: (8.25 - 2.1, 8.40 - 2.0) = (6.15, 6.40) -> 5.00 fills
    events = [ev(1, ENTRY_A, at(10, 0, 0)), ev(2, ENTRY_B, at(10, 0, 10))]
    res = run(events, quotes, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    follow = res["t1_follow/unlimited"]
    assert [t.key for t in follow.trades] == ["T1:1:1:0", "T1:2:2:0"]
    disc = res["t1_disciplined/10k"]
    assert [t.key for t in disc.trades] == ["T1:1:1:0"]
    assert ("T1:2:2:0", ("overlap_short_strike",)) in codes(disc)


def test_disciplined_10k_rejects_20_wide_spx_with_per_trade_cap():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [DisciplinedBook("10k")])
    disc = res["t1_disciplined/10k"]
    assert disc.trades == []
    [row] = disc.decisions
    assert row.accepted is False and "per_trade_cap" in row.reasons


def test_follow_holds_to_settlement_without_exit():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("unlimited")],
              settlements={"SPX": 7401.0})
    [t] = res["t1_follow/unlimited"].trades
    assert t.entry == pytest.approx(7.30)           # the posted credit
    assert t.reason == "settled"
    assert t.closed_at == at(16, 15)
    assert t.pnl == pytest.approx(730 - 2.50)       # open commission 2 legs x 1.25


def test_missing_settlement_leaves_trade_unsettled():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("unlimited")])
    [t] = res["t1_follow/unlimited"].trades
    assert t.reason == "unsettled"
    assert t.closed_at is None


def test_disciplined_take_profit_at_60pct():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + spread(7410, 7430, at(10, 5), at(10, 5, 30), 5.00, 5.10)
              + spread(7410, 7430, at(10, 5, 31), at(10, 6), 4.30, 4.40))
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [DisciplinedBook("10k", limits=BIG)])
    [t] = res["t1_disciplined/10k"].trades
    assert t.reason == "take_profit"
    assert t.exit == pytest.approx(4.35)               # limit = exec 4.35 <= 0.60 x 7.30
    assert t.closed_at == at(10, 5, 33)                 # placed 10:05:31, fills after 2 s delay


def test_disciplined_stop_2x():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + spread(7410, 7430, at(10, 5), at(10, 5, 10), 14.50, 14.70))
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [DisciplinedBook("10k", limits=BIG)])
    [t] = res["t1_disciplined/10k"].trades
    assert t.reason == "stop"
    assert t.exit == pytest.approx(14.70)               # natural ask
    assert t.pnl < 0


def test_disciplined_time_exit_at_1545():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + spread(7410, 7430, at(15, 44), at(15, 46), 5.00, 5.10))
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [DisciplinedBook("10k", limits=BIG)],
              settlements={"SPX": 7401.0})
    [t] = res["t1_disciplined/10k"].trades
    assert t.reason == "time_exit"
    assert t.exit == pytest.approx(5.10)
    assert t.closed_at == at(15, 45, 2)


def test_channel_exit_after_own_take_profit_is_ignored():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + spread(7410, 7430, at(10, 5), at(10, 6), 4.30, 4.40)
              + spread(7410, 7430, at(11, 0), at(11, 1), 4.30, 4.40))
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, "Close 7410/7430 bear calls", at(11, 0))]
    res = run(events, quotes, [DisciplinedBook("10k", limits=BIG), FollowBook("unlimited")])
    disc = res["t1_disciplined/10k"]
    [t] = disc.trades
    assert t.reason == "take_profit"
    assert ("T1:1:1:0", ("exit_after_close_ignored",)) in codes(disc)
    [f] = res["t1_follow/unlimited"].trades
    assert f.reason == "channel_exit" and f.exit == pytest.approx(4.40)  # market: the ask


def test_generic_exit_links_identically_for_both_books():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + spread(7410, 7430, at(11, 0), at(11, 1), 5.00, 5.10))
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, "Pl book gains", at(11, 0))]
    # R51: a generic exit links only through a screenshot naming the spread
    from desk.books.screenshots import ScreenSpread
    screens = {2: (at(11, 0).astimezone(timezone.utc), [ScreenSpread("SPX", "C", 7410, 7430, None)])}
    inp = ReplayInput(DAY, events, ListQuoteSource(quotes), {}, {}, screens=screens)
    res = run_replay(inp, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    [f] = res["t1_follow/unlimited"].trades
    [d] = res["t1_disciplined/10k"].trades
    assert (f.key, f.reason, f.inferred_link) == ("T1:1:1:0", "channel_exit", True)
    assert (d.key, d.reason, d.inferred_link) == ("T1:1:1:0", "channel_exit", True)
    assert f.exit == pytest.approx(5.10)                # follow: market (profit > $10)
    assert d.exit == pytest.approx(5.10)                # disciplined: natural


def test_disciplined_event_exit_on_fomc_day_at_1400():
    from desk.books.calendar import Event
    from datetime import time
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + spread(7410, 7430, at(13, 59, 50), at(14, 0, 5), 5.00, 5.10))
    inp = ReplayInput(DAY, [ev(1, ENTRY_A, at(10, 0))], ListQuoteSource(quotes), {}, {},
                      (Event(DAY, time(14, 0), "FOMC"),))
    [t] = run_replay(inp, [DisciplinedBook("10k", limits=BIG)])["t1_disciplined/10k"].trades
    assert t.reason == "event_exit"
    assert t.exit == pytest.approx(5.10)
    assert t.closed_at == at(14, 0, 2)


def test_unsupported_underlying_entry_logged_and_rest_of_message_entered():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    text = "Stock first, NVDA Sell 180P then Buy 175P (small). Then index: " + ENTRY_A
    res = run([ev(1, text, at(10, 0))], quotes, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    for name in ("t1_follow/unlimited", "t1_disciplined/10k"):
        assert ("T1:1:1:0", ("unsupported_underlying",)) in codes(res[name])
        assert [t.key for t in res[name].trades] == ["T1:1:1:1"]


# --- R43: t1_follow fills at any hour; R42: t1_disciplined decides pre-09:45 alerts at 09:45 --

def thu(h, m, s=0):
    return datetime(2026, 12, 3, h, m, s, tzinfo=ET)


ENTRY_FRI = "Sell SPX 7410C n Buy 7430C n collect $730 for 12/4"
CLOSE_FRI = "Close 7410/7430 bear calls"


def decided(result, key):
    return [d.ts for d in result.decisions if d.key == key and d.accepted]


def test_follow_alert_at_2030_fills_at_receipt_on_live_quotes():
    quotes = spread(7410, 7430, thu(20, 30), thu(20, 31), 7.30, 7.40)
    res = run([ev(1, ENTRY_FRI, thu(20, 30))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    [t] = f.trades
    assert t.opened_at == thu(20, 30, 2) and t.entry == pytest.approx(7.30)
    assert ("T1:1:1:0", ("filled_receipt_window",)) in codes(f)


def test_follow_alert_at_2030_with_no_quotes_fills_in_the_open_window():
    quotes = spread(7410, 7430, at(9, 30), at(9, 31), 7.30, 7.40)
    res = run([ev(1, ENTRY_FRI, thu(20, 30))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    [t] = f.trades
    assert at(9, 30, 2) <= t.opened_at <= at(9, 40)
    assert ("T1:1:1:0", ("entry_second_window",)) in codes(f)
    assert ("T1:1:1:0", ("filled_open_window",)) in codes(f)


def test_follow_live_but_unfillable_at_night_gets_no_second_window():
    quotes = (spread(7410, 7430, thu(20, 30), thu(20, 45), 6.20, 6.00)    # live but crossed
              + spread(7410, 7430, at(9, 30), at(9, 31), 7.30, 7.40))
    res = run([ev(1, ENTRY_FRI, thu(20, 30))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    assert f.trades == []
    assert [(d.ts, d.key) for d in f.decisions if d.reasons == ("entry_unfilled",)] \
        == [(thu(20, 36, 1), "T1:1:1:0")]     # 5 min wait, then 60 s with no usable quote
    assert ("T1:1:1:0", ("entry_second_window",)) not in codes(f)


def test_follow_channel_exit_at_night_fills_at_night():
    quotes = (spread(7410, 7430, thu(20, 30), thu(20, 31), 7.30, 7.40)
              + spread(7410, 7430, thu(21, 0), thu(21, 1), 4.30, 4.40))
    res = run([ev(1, ENTRY_FRI, thu(20, 30)), ev(2, CLOSE_FRI, thu(21, 0))], quotes,
              [FollowBook("unlimited")])
    [t] = res["t1_follow/unlimited"].trades
    assert t.reason == "channel_exit" and thu(21, 0, 2) <= t.closed_at <= thu(21, 1)


def test_disciplined_alert_at_2030_does_not_fill_at_night():
    quotes = (spread(7410, 7430, thu(20, 30), thu(20, 45), 7.30, 7.40)
              + spread(7410, 7430, at(9, 30), at(9, 31), 7.30, 7.40))
    res = run([ev(1, ENTRY_FRI, thu(20, 30))], quotes, [DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert ("T1:1:1:0", ("held_until_open",)) in codes(d)
    assert decided(d, "T1:1:1:0") == [at(9, 30)]
    [t] = d.trades
    assert t.opened_at == at(9, 30, 2)


def test_disciplined_0850_alert_decided_at_the_open_and_fills_0930_02():
    quotes = spread(7410, 7430, at(9, 30), at(9, 50), 7.30, 7.40)
    res = run([ev(1, ENTRY_A, at(8, 50))], quotes,
              [DisciplinedBook("10k", limits=BIG), FollowBook("unlimited")])
    d = res["t1_disciplined/10k"]
    assert decided(d, "T1:1:1:0") == [at(9, 30)]
    assert all("first_15_min" not in r.reasons for r in d.decisions)
    [t] = d.trades
    assert t.opened_at == at(9, 30, 2)
    [ft] = res["t1_follow/unlimited"].trades        # the follower took it at the open
    assert ft.opened_at == at(9, 30, 2)


def test_disciplined_0935_alert_decided_immediately():
    """Owner 2026-12-08: no 09:30-09:45 block, no hold after the open."""
    quotes = spread(7410, 7430, at(9, 35), at(9, 50), 7.30, 7.40)
    res = run([ev(1, ENTRY_A, at(9, 35))], quotes, [DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert decided(d, "T1:1:1:0") == [at(9, 35)]
    assert ("T1:1:1:0", ("held_until_open",)) not in codes(d)
    [t] = d.trades
    assert t.opened_at == at(9, 35, 2)


def test_disciplined_0950_alert_decided_immediately():
    quotes = spread(7410, 7430, at(9, 50), at(9, 51), 7.30, 7.40)
    res = run([ev(1, ENTRY_A, at(9, 50))], quotes, [DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert decided(d, "T1:1:1:0") == [at(9, 50)]
    assert ("T1:1:1:0", ("held_until_open",)) not in codes(d)
    [t] = d.trades
    assert t.opened_at == at(9, 50, 2)


def test_held_entry_deadline_is_0940():
    quotes = spread(7410, 7430, at(9, 40, 1), at(9, 42), 7.30, 7.40)
    res = run([ev(1, ENTRY_A, at(9, 0))], quotes, [DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert d.trades == []
    assert [(r.ts, r.key) for r in d.decisions if r.reasons == ("entry_unfilled",)] \
        == [(at(9, 40, 1), "T1:1:1:0")]


def test_held_entry_exited_before_the_open_never_enters():
    quotes = spread(7410, 7430, at(9, 30), at(9, 50), 7.30, 7.40)
    events = [ev(1, ENTRY_A, at(9, 10)), ev(2, CLOSE_FRI, at(9, 25))]
    res = run(events, quotes, [DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert d.trades == []
    assert ("T1:1:1:0", ("exited_before_decision",)) in codes(d)
    assert decided(d, "T1:1:1:0") == []


def test_material_edit_replaces_a_held_entry():
    quotes = spread(7410, 7430, at(9, 30), at(9, 31), 7.30, 7.40)
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $900 for today", at(9, 0), msg=7),
              ev(2, ENTRY_A, at(9, 20), kind="edit", msg=7)]
    res = run(events, quotes, [DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert decided(d, "T1:7:1:0") == [] and decided(d, "T1:7:2:0") == [at(9, 30)]
    [t] = d.trades
    assert t.key == "T1:7:2:0" and t.entry == pytest.approx(7.30)


# --- Fix round 1: an entry read at or after D's close belongs to the next session -----------

def test_entry_read_after_close_fills_only_in_next_session_replay():
    quotes = spread(7410, 7430, thu(16, 5), thu(16, 7), 7.30, 7.40)
    events = [ev(1, ENTRY_FRI, thu(16, 5))]
    books = lambda: [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)]
    d = run_replay(ReplayInput(date(2026, 12, 3), events, ListQuoteSource(quotes), {}, {}),
                   books())
    for r in d.values():
        assert r.trades == []
        assert codes(r) == [("T1:1:1:0", ("entry_next_session",))]
    n = run_replay(ReplayInput(DAY, events, ListQuoteSource(quotes), {}, {}), books())
    [t] = n["t1_follow/unlimited"].trades
    assert t.opened_at == thu(16, 5, 2)
    assert ("T1:1:1:0", ("held_until_open",)) in codes(n["t1_disciplined/10k"])
    assert decided(n["t1_disciplined/10k"], "T1:1:1:0") == [at(9, 30)]


def _two_days(events, quotes):
    thu_res = run_replay(ReplayInput(date(2026, 12, 3), events, ListQuoteSource(quotes), {}, {}),
                         [FollowBook("unlimited")])["t1_follow/unlimited"]
    # Dec 4's loaded input starts at Dec 3's close
    fri_events = [e for e in events if e.read_at >= thu(16, 0)]
    fri_res = run(fri_events, quotes, [FollowBook("unlimited")])["t1_follow/unlimited"]
    return thu_res, fri_res


def test_after_close_entry_and_its_1610_exit_both_belong_to_the_next_session():
    quotes = (spread(7410, 7430, thu(16, 5), thu(16, 7), 7.30, 7.40)
              + spread(7410, 7430, thu(16, 10), thu(16, 12), 4.30, 4.40))
    events = [ev(1, ENTRY_FRI, thu(16, 5)), ev(2, CLOSE_FRI, thu(16, 10))]
    d, n = _two_days(events, quotes)
    assert d.trades == []
    assert ("T1:1:1:0", ("entry_next_session",)) in codes(d)
    assert ("T1:2:2:0", ("exit_next_session",)) in codes(d)
    assert not any(c[1] == ("exit_no_position",) for c in codes(d))
    [t] = n.trades
    assert t.opened_at == thu(16, 5, 2) and t.reason == "channel_exit"
    assert thu(16, 10, 2) <= t.closed_at <= thu(16, 12)


def test_day_entry_with_a_1610_exit_closes_in_that_day_only():
    quotes = (spread(7410, 7430, thu(10, 0), thu(10, 1), 7.30, 7.40)
              + spread(7410, 7430, thu(16, 10), thu(16, 12), 4.30, 4.40))
    events = [ev(1, ENTRY_FRI, thu(10, 0)), ev(2, CLOSE_FRI, thu(16, 10))]
    d, n = _two_days(events, quotes)
    [t] = d.trades
    assert t.reason == "channel_exit" and thu(16, 10, 2) <= t.closed_at <= thu(16, 12)
    assert n.trades == [] and codes(n) == [("T1:2:2:0", ("exit_prev_session",))]
    # given both events, Dec 4 still leaves the entry and its exit to Dec 3
    both = run(events, quotes, [FollowBook("unlimited")])["t1_follow/unlimited"]
    assert both.trades == []
    assert codes(both) == [("T1:1:1:0", ("entry_prev_session",)),
                           ("T1:2:2:0", ("exit_prev_session",))]


def test_pre_open_marks_stay_out_of_the_day_record_and_ledger():
    quotes = (spread(7410, 7430, thu(20, 30), thu(20, 31), 7.30, 7.40)
              + spread(7410, 7430, at(8, 0), at(8, 5), 12.00, 12.20)     # adverse pre-open
              + spread(7410, 7430, at(9, 30), at(9, 31), 7.30, 7.40))
    r = run([ev(1, ENTRY_FRI, thu(20, 30))], quotes, [FollowBook("unlimited")])
    f = r["t1_follow/unlimited"]
    assert f.equity[0].ts == at(9, 30)
    assert f.day.worst_marked_loss < 100            # the 08:00 ~$480 mark is not counted


# --- Fix round 3: an edit belongs to the replay owning the original message (its posted_at) --

def edit_of(eid, text, posted, read, msg):
    return ChannelEventRow(eid, CH, msg, "edit", posted.astimezone(timezone.utc), text,
                           read.astimezone(timezone.utc))


def test_after_close_edit_of_a_day_entry_changes_nothing_either_day():
    quotes = (spread(7410, 7430, thu(10, 0), thu(10, 1), 7.30, 7.40)
              + spread(7410, 7430, thu(18, 0), thu(18, 1), 7.30, 7.40))
    # the 16:10 edit is inside Dec 3's replay (to 16:15); the 18:00 one is only in Dec 4's input
    events = [ev(1, ENTRY_FRI, thu(10, 0), msg=7),
              edit_of(2, ENTRY_FRI.replace("$730", "$725") + " filled", thu(10, 0), thu(16, 10), 7),
              edit_of(3, ENTRY_FRI.replace("$730", "$720") + " filled", thu(10, 0), thu(18, 0), 7)]
    books = lambda: [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)]
    d = run_replay(ReplayInput(date(2026, 12, 3), events, ListQuoteSource(quotes), {}, {}),
                   books())
    for name, r in d.items():
        [t] = r.trades
        assert t.key == "T1:7:1:0"
        assert t.entry == pytest.approx(7.30)       # both at the posted credit
        assert ("T1:7:2:0", ("edit_after_close",)) in codes(r)
    n = run_replay(ReplayInput(DAY, events[1:], ListQuoteSource(quotes), {}, {}), books())
    for r in n.values():
        assert r.trades == []
        assert codes(r) == [("T1:7:2:0", ("edit_prev_session",)),
                            ("T1:7:3:0", ("edit_prev_session",))]


def test_edit_of_an_after_close_entry_is_a_normal_edit_in_the_next_session():
    # live but crossed (unfillable) until the deadline and the look; the edit follows at 16:20
    first = "Sell SPX 7410C n Buy 7430C n collect $900 for 12/4"
    quotes = (spread(7410, 7430, thu(16, 5), thu(16, 19, 59), 7.40, 7.20)
              + spread(7410, 7430, thu(16, 20), thu(16, 21), 7.30, 7.40))
    events = [ev(1, first, thu(16, 5), msg=7),
              edit_of(2, first, thu(16, 5), thu(16, 8), 7),      # cosmetic, still working: ignored
              edit_of(3, ENTRY_FRI, thu(16, 5), thu(16, 20), 7)]
    d = run_replay(ReplayInput(date(2026, 12, 3), events, ListQuoteSource(quotes), {}, {}),
                   [FollowBook("unlimited")])["t1_follow/unlimited"]
    assert d.trades == []
    assert ("T1:7:2:0", ("edit_next_session",)) in codes(d)
    n = run(events, quotes, [FollowBook("unlimited")])["t1_follow/unlimited"]
    assert ("T1:7:2:0", ("edit_ignored",)) in codes(n)
    assert ("T1:7:1:0", ("entry_unfilled",)) in codes(n)
    [t] = n.trades
    assert t.key == "T1:7:3:0" and t.entry == pytest.approx(7.30)
    assert t.opened_at == thu(16, 20, 2)




# --- Owner ruling 2026-12-06: follow entries work a limit at the posted credit -----------------

def rows(result, code):
    return [d for d in result.decisions if d.reasons == (code,)]


def test_follow_limit_fills_when_the_mid_reaches_the_posted_credit():
    # mid 7.25 (natural 7.10) for 90 s, then mid 7.35: the limit fills there at the posted 7.30
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1, 29), 7.10, 7.40)
              + spread(7410, 7430, at(10, 1, 30), at(10, 2), 7.30, 7.40))
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    [t] = f.trades
    assert t.entry == pytest.approx(7.30) and t.alert_price == pytest.approx(7.30)
    assert t.opened_at == at(10, 1, 30)
    [d] = [d for d in f.decisions if d.accepted]
    assert d.price == pytest.approx(7.30) and len(d.legs) == 2      # working at the posted credit
    assert rows(f, "filled_at_market_after_wait") == []


def test_follow_entry_fills_at_the_limit_when_the_mid_reaches_it_and_the_natural_does_not():
    # owner ruling 2026-12-06: follow limits fill at the midpoint
    quotes = spread(7410, 7430, at(10, 0), at(10, 4, 50), 7.20, 7.50)     # mid 7.35 >= 7.30
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    [t] = f.trades
    assert t.entry == pytest.approx(7.30) and t.opened_at == at(10, 0, 2)
    assert rows(f, "filled_at_market_after_wait") == [] and rows(f, "entry_unfilled") == []


def test_follow_mid_below_the_limit_does_not_fill():
    quotes = spread(7410, 7430, at(10, 0), at(10, 4, 50), 7.20, 7.38)     # mid 7.29 < 7.30
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    assert f.trades == []
    # no live quote at the 10:05 look, none within the next 60 s: given up
    assert [(d.ts, d.key) for d in rows(f, "entry_unfilled")] == [(at(10, 6, 1), "T1:1:1:0")]


def test_follow_unfilled_after_5_min_within_tolerance_fills_at_the_market():
    quotes = spread(7410, 7430, at(10, 0), at(10, 6), 7.10, 7.40)         # posted - 0.20
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    [t] = f.trades
    assert t.entry == pytest.approx(7.10) and t.alert_price == pytest.approx(7.30)
    assert t.opened_at == at(10, 5)
    [d] = rows(f, "filled_at_market_after_wait")
    assert (d.ts, d.price, d.posted) == (at(10, 5), pytest.approx(7.10), pytest.approx(7.30))


def test_follow_unfilled_after_5_min_beyond_tolerance_is_skipped_as_price_ran():
    quotes = spread(7410, 7430, at(10, 0), at(10, 6), 7.00, 7.40)         # posted - 0.30
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    assert f.trades == []
    [d] = rows(f, "entry_price_ran")
    assert (d.ts, d.key, d.price, d.posted) == (at(10, 5), "T1:1:1:0", pytest.approx(7.00),
                                                pytest.approx(7.30))
    assert rows(f, "entry_unfilled") == []


def test_follow_look_waits_for_the_first_live_quote_after_the_deadline():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.00, 7.40)
              + spread(7410, 7430, at(10, 5, 40), at(10, 6), 7.15, 7.40))
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("unlimited")])
    [t] = res["t1_follow/unlimited"].trades
    assert t.opened_at == at(10, 5, 40) and t.entry == pytest.approx(7.15)


def test_follow_entry_without_a_live_quote_is_unfilled():
    res = run([ev(1, ENTRY_A, at(13, 19, 18))], [], [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    assert f.trades == []
    assert [(d.ts, d.key) for d in rows(f, "entry_unfilled")] == [(at(13, 25, 19), "T1:1:1:0")]


def test_disciplined_trade_records_the_alert_price_too():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.20, 7.40)
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [DisciplinedBook("10k", limits=BIG)])
    [t] = res["t1_disciplined/10k"].trades
    assert t.entry == pytest.approx(7.30) and t.alert_price == pytest.approx(7.30)


def test_follow_second_window_at_the_open_works_a_limit_then_looks():
    # R43: received 20:30 with no quotes overnight: window 2 is 09:30-09:35, then one look
    quotes = spread(7410, 7430, at(9, 30), at(9, 36), 7.10, 7.40)
    res = run([ev(1, ENTRY_FRI, thu(20, 30))], quotes, [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    [t] = f.trades
    assert t.entry == pytest.approx(7.10) and t.alert_price == pytest.approx(7.30)
    assert t.opened_at == at(9, 35)
    assert ("T1:1:1:0", ("entry_second_window",)) in codes(f)
    assert ("T1:1:1:0", ("filled_at_market_after_wait",)) in codes(f)
    assert ("T1:1:1:0", ("filled_open_window",)) in codes(f)


def test_follow_market_fill_after_the_wait_that_no_longer_fits_is_unaffordable_at_fill():
    # 15 wide on 1k: the alert's 5.00 reserves $1,000 (fits); at the 4.80 market after the
    # wait the position would need $1,020 + fees: no fill, and the cash never goes negative
    quotes = spread(7410, 7425, at(10, 0), at(10, 6), 4.80, 5.10)
    res = run([ev(1, "Sell SPX 7410C n Buy 7425C n collect $500 for today", at(10, 0))],
              quotes, [FollowBook("1k"), FollowBook("10k"), FollowBook("unlimited")])
    small = res["t1_follow/1k"]
    assert small.trades == []
    assert codes(small) == [("T1:1:1:0", ("unaffordable_at_fill",))]
    assert all(p.equity >= 0 for p in small.equity)
    for name in ("t1_follow/10k", "t1_follow/unlimited"):     # fits / no balance: fills
        [t] = res[name].trades
        assert t.entry == pytest.approx(4.80) and t.alert_price == pytest.approx(5.00)
        assert ("T1:1:1:0", ("unaffordable_at_fill",)) not in codes(res[name])


def test_follow_affordability_without_credit_uses_the_mid():
    ok = spread(7410, 7425, at(10, 0), at(10, 1), 5.10, 5.20)        # mid 5.15: affordable
    res = run([ev(1, "Sell SPX 7410C n Buy 7425C for today", at(10, 0))], ok, [FollowBook("1k")])
    [t] = res["t1_follow/1k"].trades
    assert t.entry == pytest.approx(5.15) and t.alert_price is None   # filled at the mid
    low = spread(7410, 7425, at(10, 0), at(10, 1), 4.80, 5.00)       # mid 4.90: 1010 > 1000
    res = run([ev(1, "Sell SPX 7410C n Buy 7425C for today", at(10, 0))], low, [FollowBook("1k")])
    assert codes(res["t1_follow/1k"]) == [("T1:1:1:0", ("unaffordable",))]


def test_follow_no_credit_alert_never_live_looks_against_the_mid_at_placement():
    # quotes stale at the 10:00 decision (mid 5.15), none live in the wait, then 4.95 just
    # after the 10:05 deadline: 4.95 >= 5.15 - 0.25: filled at the market
    quotes = (spread(7410, 7425, at(9, 59), at(9, 59, 30), 5.10, 5.20)
              + spread(7410, 7425, at(10, 5, 1), at(10, 6), 4.95, 5.20))
    res = run([ev(1, "Sell SPX 7410C n Buy 7425C for today", at(10, 0))], quotes,
              [FollowBook("unlimited")])
    f = res["t1_follow/unlimited"]
    [d] = rows(f, "filled_at_market_after_wait")
    assert d.posted == pytest.approx(5.15)
    [t] = f.trades
    assert t.entry == pytest.approx(4.95) and t.opened_at == at(10, 5, 1)


# --- edits amend a still-working entry ---------------------------------------------------------

MON = date(2026, 12, 7)


def mon_spread(t0, t1, bid, ask):
    out, t = [], t0
    while t <= t1:
        out.append(Quote(occ_schwab("SPXW", MON, "C", 7410), t, bid + LONG_ASK, ask + LONG_BID))
        out.append(Quote(occ_schwab("SPXW", MON, "C", 7430), t, LONG_BID, LONG_ASK))
        t += timedelta(seconds=1)
    return out


ENTRY_12_4 = "Sell SPX 7410C n Buy 7430C n collect $730 for 12/4"
ENTRY_12_7 = "Sell SPX 7410C n Buy 7430C n collect $730 for 12/7"


@pytest.mark.parametrize("book", [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
def test_material_edit_of_a_working_entry_replaces_it(book):
    # the 12/4 legs stay below the posted credit for 10 s; once replaced they would fill
    quotes = (spread(7410, 7430, at(10, 0), at(10, 0, 20), 7.00, 7.20)
              + spread(7410, 7430, at(10, 0, 21), at(10, 2), 7.30, 7.40)
              + mon_spread(at(10, 0, 10), at(10, 2), 7.30, 7.40))
    events = [ev(1, ENTRY_12_4, at(10, 0), msg=7),
              ev(2, ENTRY_12_7, at(10, 0, 10), kind="edit", msg=7)]
    r = run(events, quotes, [book])[book.account_name]
    assert ("T1:7:1:0", ("edit_replaced_working",)) in codes(r)
    [t] = r.trades
    assert t.key == "T1:7:2:0" and t.entry == pytest.approx(7.30)
    assert t.opened_at == at(10, 0, 12)
    assert all("261207" in sym for sym, _, _ in t.legs)
    assert decided(r, "T1:7:2:0") == [at(10, 0, 10)]


def test_replaced_entry_gets_a_fresh_wait_from_the_edit():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 7), 7.00, 7.20)
              + mon_spread(at(10, 3), at(10, 9), 7.10, 7.40))
    events = [ev(1, ENTRY_12_4, at(10, 0), msg=7),
              ev(2, ENTRY_12_7, at(10, 3), kind="edit", msg=7)]
    r = run(events, quotes, [FollowBook("unlimited")])["t1_follow/unlimited"]
    [t] = r.trades
    assert t.key == "T1:7:2:0" and t.opened_at == at(10, 8)    # 10:03 + 5 min, then the look
    assert t.entry == pytest.approx(7.10)
    assert rows(r, "entry_price_ran") == [] and rows(r, "entry_unfilled") == []


def test_cosmetic_edit_keeps_the_working_entry():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 0, 20), 7.00, 7.20)
              + spread(7410, 7430, at(10, 0, 21), at(10, 1), 7.30, 7.40))
    events = [ev(1, ENTRY_12_4, at(10, 0), msg=7),
              ev(2, ENTRY_12_4 + " filled", at(10, 0, 10), kind="edit", msg=7)]
    r = run(events, quotes, [FollowBook("unlimited")])["t1_follow/unlimited"]
    assert ("T1:7:2:0", ("edit_ignored",)) in codes(r)
    [t] = r.trades
    assert t.key == "T1:7:1:0" and t.opened_at == at(10, 0, 21)


def test_edit_after_the_fill_is_ignored():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40) + mon_spread(
        at(10, 0), at(10, 1), 7.30, 7.40)
    events = [ev(1, ENTRY_12_4, at(10, 0), msg=7),
              ev(2, ENTRY_12_7, at(10, 0, 10), kind="edit", msg=7)]
    r = run(events, quotes, [FollowBook("unlimited")])["t1_follow/unlimited"]
    assert ("T1:7:2:0", ("edit_ignored",)) in codes(r)
    [t] = r.trades
    assert t.key == "T1:7:1:0" and t.opened_at == at(10, 0, 2)


# --- follow exits: at the market above +$10, else a limit at entry - 0.10 -----------------------

ENTRY_QUOTES = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)     # fills 7.30 at 10:00:02
EXIT = "Close 7410/7430 bear calls"


def follow_exit(quotes, settlements=None, exit_at=at(11, 0)):
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, EXIT, exit_at)]
    return run(events, ENTRY_QUOTES + quotes, [FollowBook("unlimited")],
               settlements)["t1_follow/unlimited"]


def test_follow_exit_with_15_dollars_profit_closes_at_the_market():
    f = follow_exit(spread(7410, 7430, at(11, 0), at(11, 1), 7.10, 7.15))
    [t] = f.trades
    assert (t.reason, t.closed_at) == ("channel_exit", at(11, 0, 2))
    assert t.exit == pytest.approx(7.15)                  # the natural debit
    [d] = rows(f, "exit_at_market")
    assert d.price == pytest.approx(7.15) and d.posted == pytest.approx(7.30)


def test_follow_exit_market_close_reprices_to_the_natural():
    # the 11:00 market close at 7.15 cannot fill on crossed quotes; repriced every 10 s
    quotes = (spread(7410, 7430, at(11, 0), at(11, 0, 5), 7.10, 7.15)
              + spread(7410, 7430, at(11, 0, 6), at(11, 0, 9), 7.20, 7.10)
              + spread(7410, 7430, at(11, 0, 10), at(11, 1), 6.95, 7.00))
    f = follow_exit(quotes, exit_at=at(11, 0, 4))
    [t] = f.trades
    assert t.reason == "channel_exit"
    assert t.exit == pytest.approx(7.15)        # the 7.15 limit fills on the 6.95/7.00 quote


def test_follow_exit_with_5_dollars_profit_works_a_limit_that_fills_when_the_ask_drops():
    quotes = (spread(7410, 7430, at(11, 0), at(11, 10), 7.20, 7.25)       # +$5 at the market
              + spread(7410, 7430, at(11, 10, 1), at(11, 11), 7.10, 7.20))
    f = follow_exit(quotes)
    [d] = rows(f, "exit_limit_working")
    assert d.price == pytest.approx(7.20) and d.ts == at(11, 0)
    [t] = f.trades
    assert (t.reason, t.closed_at) == ("channel_exit_limit", at(11, 10, 1))
    assert t.exit == pytest.approx(7.20)
    assert rows(f, "exit_at_market") == []


def test_follow_exit_limit_fills_when_the_mid_reaches_it_and_the_natural_does_not():
    quotes = spread(7410, 7430, at(11, 0), at(11, 1), 7.10, 7.25)   # natural +$5, mid 7.175
    f = follow_exit(quotes)
    [d] = rows(f, "exit_limit_working")
    assert d.price == pytest.approx(7.20)
    [t] = f.trades
    assert (t.reason, t.exit, t.closed_at) == ("channel_exit_limit", 7.20, at(11, 0, 2))


def test_follow_exit_limit_never_filled_is_cancelled_at_settlement():
    f = follow_exit(spread(7410, 7430, at(11, 0), at(16, 0), 7.20, 7.25),
                    settlements={"SPX": 7401.0})
    [t] = f.trades
    assert (t.reason, t.closed_at) == ("settled", at(16, 15))
    assert [(d.ts, d.key) for d in rows(f, "exit_limit_cancelled")] == [(at(16, 15), "T1:1:1:0")]


def test_follow_exit_limit_rounds_down_to_the_cent():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.255, 7.40)
              + spread(7410, 7430, at(11, 0), at(11, 1), 7.20, 7.25))
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $725 for today", at(10, 0)),
              ev(2, EXIT, at(11, 0))]
    f = run(events, quotes, [FollowBook("unlimited")])["t1_follow/unlimited"]
    [d] = rows(f, "exit_limit_working")
    assert d.price == pytest.approx(7.15)       # 7.25 - 0.10


def test_follow_exit_without_a_fresh_quote_turns_market_on_a_later_profitable_quote():
    # no quote at 11:00; at 11:00:20 the market shows +$30: the limit becomes a market close
    f = follow_exit(spread(7410, 7430, at(11, 0, 20), at(11, 1), 6.95, 7.00))
    [lim] = rows(f, "exit_limit_working")
    assert lim.ts == at(11, 0)
    [mkt] = rows(f, "exit_at_market")
    assert mkt.ts == at(11, 0, 20) and mkt.price == pytest.approx(7.00)
    [t] = f.trades
    assert (t.reason, t.closed_at) == ("channel_exit", at(11, 0, 22))
    assert t.exit == pytest.approx(7.00)


def test_follow_exit_without_a_fresh_quote_keeps_the_limit_after_60_s():
    # the first quote comes 70 s after the exit: the limit stays and fills there
    f = follow_exit(spread(7410, 7430, at(11, 1, 10), at(11, 2), 6.95, 7.00))
    assert rows(f, "exit_at_market") == []
    [t] = f.trades
    assert (t.reason, t.exit) == ("channel_exit_limit", pytest.approx(7.20))


# --- 2026-12-08: a picture posted with no text, the alert text added by an edit ---------------
def caption_edit(eid, text, posted, read, msg):
    return ChannelEventRow(eid, CH, msg, "edit", posted.astimezone(timezone.utc), text,
                           read.astimezone(timezone.utc))


def test_edit_giving_a_textless_post_its_alert_is_entered_as_new():
    quotes = spread(7410, 7430, at(10, 0), at(10, 10), 7.30, 7.40)
    events = [caption_edit(5, ENTRY_A, at(10, 0), at(10, 0, 20), msg=9)]
    res = run(events, quotes, [FollowBook("10k")])
    [t] = res["t1_follow/10k"].trades
    assert t.key == "T1:9:5:0" and t.entry == pytest.approx(7.30)


def test_a_late_edit_of_an_unseen_post_is_still_ignored():
    quotes = spread(7410, 7430, at(10, 0), at(10, 30), 7.30, 7.40)
    events = [caption_edit(5, ENTRY_A, at(10, 0), at(10, 5, 1), msg=9)]    # > 5 min after
    res = run(events, quotes, [FollowBook("10k")])
    assert res["t1_follow/10k"].trades == []
    assert ("T1:9:5:0", ("edit_ignored",)) in codes(res["t1_follow/10k"])


def test_only_the_first_caption_edit_is_new_later_edits_amend_it():
    from desk.books.replay import caption_edits_as_new
    evs = [caption_edit(5, ENTRY_A, at(10, 0), at(10, 0, 20), msg=9),
           caption_edit(6, ENTRY_B, at(10, 0), at(10, 1), msg=9),
           ev(7, ENTRY_A, at(10, 2), msg=11), caption_edit(8, ENTRY_B, at(10, 2), at(10, 3), msg=11)]
    assert [e.kind for e in caption_edits_as_new(evs)] == ["new", "edit", "new", "edit"]
