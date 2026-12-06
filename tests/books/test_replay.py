from datetime import date, datetime, timedelta, timezone

import pytest

from desk.books.followers import DisciplinedBook, FollowBook
from desk.books.model import Quote
from desk.books.replay import (ListQuoteSource, ReplayInput, load_replay_input, run_replay,
                               settlement_time)
from desk.books.store import BooksStore
from desk.channels import ChannelStore
from tests.books.test_followers import (BIG, DAY, ENTRY_A, ENTRY_B, at, codes, ev, run, spread,
                                        sym)


def test_duplicate_alert_event_creates_one_position():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    events = [ev(1, ENTRY_A, at(10, 0), msg=50), ev(2, ENTRY_A, at(10, 0, 5), msg=50)]
    res = run(events, quotes, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    for name in ("t1_follow/unlimited", "t1_disciplined/10k"):
        assert len(res[name].trades) == 1
        assert ("T1:50:2:0", ("duplicate_ignored",)) in codes(res[name])


def test_later_edit_cannot_improve_original_fill():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 6.10, 6.20)
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $610 for today", at(10, 0), msg=7),
              ev(2, "Sell SPX 7410C n Buy 7430C n collect $700 for today", at(10, 30),
                 kind="edit", msg=7)]
    res = run(events, quotes, [FollowBook("unlimited")])
    follow = res["t1_follow/unlimited"]
    [t] = follow.trades
    assert t.key == "T1:7:1:0" and t.entry == pytest.approx(6.10)       # the posted credit
    assert ("T1:7:2:0", ("edit_ignored",)) in codes(follow)


def test_edit_of_expired_unfilled_entry_becomes_new_entry():
    quotes = spread(7410, 7430, at(10, 30), at(10, 31), 7.30, 7.40)
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $900 for today", at(10, 0), msg=7),
              ev(2, ENTRY_A, at(10, 30), kind="edit", msg=7)]
    res = run(events, quotes, [FollowBook("unlimited")])
    follow = res["t1_follow/unlimited"]
    [t] = follow.trades
    assert t.key == "T1:7:2:0" and t.entry == pytest.approx(7.30)       # the posted credit
    assert ("T1:7:1:0", ("entry_unfilled",)) in codes(follow)


def test_no_credit_alert_fills_at_mid_on_first_fresh_quotes():
    # both books price a no-credit alert at the mid
    quotes = spread(7410, 7430, at(10, 0, 5), at(10, 1), 2.00, 2.20)
    res = run([ev(1, "Sell SPX 7410C n Buy 7430C for today", at(10, 0))], quotes,
              [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    [t] = res["t1_disciplined/10k"].trades
    assert t.entry == pytest.approx(2.10)
    assert t.opened_at == at(10, 0, 5)
    [f] = res["t1_follow/unlimited"].trades
    assert f.entry == pytest.approx(2.10) and f.opened_at == at(10, 0, 5)


def test_unfilled_entry_cancelled_at_deadline():
    quotes = spread(7410, 7430, at(10, 0), at(10, 20), 7.40, 7.20)    # live but crossed
    res = run([ev(1, "Sell SPX 7410C n Buy 7430C n collect $900 for today", at(10, 0))],
              quotes, [FollowBook("unlimited")])
    follow = res["t1_follow/unlimited"]
    assert follow.trades == []
    unfilled = [d for d in follow.decisions if d.reasons == ("entry_unfilled",)]
    # follow: the 5 min wait, then no usable quote for the look within 60 s
    assert [(d.ts, d.key) for d in unfilled] == [(at(10, 6, 1), "T1:1:1:0")]


def test_follow_unaffordable_only_with_a_balance():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    res = run([ev(1, ENTRY_A, at(10, 0))], quotes, [FollowBook("1k"), FollowBook("unlimited")])
    assert codes(res["t1_follow/1k"]) == [("T1:1:1:0", ("unaffordable",))]
    assert len(res["t1_follow/unlimited"].trades) == 1


def _scenario():
    quotes = (spread(7410, 7430, at(10, 0), at(10, 2), 7.30, 7.40)
              + [Quote(sym("C", 7425), at(10, 0, s), 2.0, 2.1) for s in range(60)]
              + spread(7410, 7430, at(11, 0), at(11, 1), 4.30, 4.40))
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, ENTRY_B, at(10, 0, 10)),
              ev(3, ENTRY_A, at(10, 0, 20), msg=1),
              ev(4, "Close 7410/7430 bear calls", at(11, 0)),
              ev(5, "x", at(11, 30), kind="delete", msg=2)]
    inp = ReplayInput(DAY, events, ListQuoteSource(quotes), {"SPX": 7401.0}, {})

    def books():
        return [FollowBook("unlimited"), FollowBook("10k"),
                DisciplinedBook("10k", limits=BIG), DisciplinedBook("1k")]
    return inp, books


def test_reverse_book_order_identical():
    inp, books = _scenario()
    forward = run_replay(inp, books())
    backward = run_replay(inp, list(reversed(books())))
    assert sorted(forward) == sorted(backward)
    for name in forward:
        assert forward[name] == backward[name]
    assert len(forward["t1_follow/unlimited"].trades) == 2


def test_replay_is_reproducible():
    inp, books = _scenario()
    same = books()
    assert run_replay(inp, same) == run_replay(inp, same)


def test_settlement_time_honours_early_close():
    assert settlement_time(DAY) == at(16, 15)
    assert settlement_time(date(2026, 11, 27)).astimezone(at(0, 0).tzinfo).time().hour == 13


def test_load_replay_input_reads_day_window(tmp_path):
    cdb = str(tmp_path / "channels.db")
    cs = ChannelStore(cdb)
    prev_evening = datetime(2026, 12, 3, 21, 30, tzinfo=timezone.utc)   # 16:30 ET Dec 3
    too_old = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)         # 15:00 ET Dec 3
    in_day = at(10, 0).astimezone(timezone.utc)
    cs.save_event("OptionT1", 1, "new", too_old, "a", read_at=too_old.isoformat())
    cs.save_event("OptionT1", 2, "new", prev_evening, "b", read_at=prev_evening.isoformat())
    cs.save_event("OptionT1", 3, "new", in_day, "c", read_at=in_day.isoformat())
    cs.save_event("other", 4, "new", in_day, "d", read_at=in_day.isoformat())
    cs.conn.close()
    store = BooksStore(str(tmp_path / "books.db"))
    # quotes load from the earlier of 09:25 and the first alert's receipt (16:30 ET Dec 3, R43)
    before = datetime(2026, 12, 3, 21, 25, tzinfo=timezone.utc)         # 16:25 ET Dec 3
    store.add_quotes([Quote(sym("C", 7410), before, 1, 2),
                      Quote(sym("C", 7410), at(9, 20), 1, 2),
                      Quote(sym("C", 7410), at(10, 0), 1, 2)], "schwab")
    store.add_settlement("SPX", DAY, 7401.0, "pm")
    inp = load_replay_input(store, cdb, DAY)
    assert [e.message_id for e in inp.events] == [2, 3]
    assert inp.events[1].read_at == in_day
    assert inp.settlements == {"SPX": 7401.0}
    assert sorted(inp.quotes.times(before - timedelta(hours=1), at(17, 0))) == [at(9, 20),
                                                                            at(10, 0)]
    assert inp.quotes.latest([sym("C", 7410)], at(10, 5))[sym("C", 7410)].ts == at(10, 0)


def test_malformed_side_exit_expiry_is_unlinked_not_a_crash():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, "Book gains on SPX bear calls 2/30", at(11, 0))]
    res = run(events, quotes, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    for name in ("t1_follow/unlimited", "t1_disciplined/10k"):
        assert ("T1:2:2:0", ("exit_unlinked",)) in codes(res[name])
        assert len(res[name].trades) == 1


def test_exit_inside_an_edit_is_logged_and_ignored():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    events = [ev(1, ENTRY_A, at(10, 0), msg=7),
              ev(2, "Close 7410/7430 bear calls", at(10, 30), kind="edit", msg=7)]
    res = run(events, quotes, [FollowBook("unlimited")], settlements={"SPX": 7401.0})
    follow = res["t1_follow/unlimited"]
    assert ("T1:7:2:0", ("edit_exit_ignored",)) in codes(follow)
    [t] = follow.trades
    assert t.reason == "settled"


def test_edit_cannot_reopen_an_alert_the_channel_exited():
    quotes = spread(7410, 7430, at(10, 30), at(10, 31), 7.30, 7.40)
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $900 for today", at(10, 0), msg=7),
              ev(2, "Close 7410/7430 bear calls", at(10, 20)),
              ev(3, ENTRY_A, at(10, 30), kind="edit", msg=7)]
    res = run(events, quotes, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    for name in ("t1_follow/unlimited", "t1_disciplined/10k"):
        assert res[name].trades == []
        assert ("T1:7:3:0", ("edit_ignored",)) in codes(res[name])


def test_trade_pnl_and_equity_are_cent_rounded():
    inp, books = _scenario()
    for r in run_replay(inp, books()).values():
        for t in r.trades:
            assert t.pnl == round(t.pnl, 2)
        for p in r.equity:
            assert p.equity == round(p.equity, 2)
    [t] = run([ev(1, ENTRY_A, at(10, 0)), ev(2, "Close 7410/7430 bear calls", at(11, 0))],
              spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + spread(7410, 7430, at(11, 0), at(11, 1), 4.30, 4.40),
              [DisciplinedBook("10k", limits=BIG)])["t1_disciplined/10k"].trades
    assert t.pnl == 285.0                     # (7.30 - 4.40) x 100 - 5.00 commissions


def test_early_close_alert_is_owned_by_the_next_session(tmp_path):
    from desk.books.sim import ET
    cdb = str(tmp_path / "channels.db")
    cs = ChannelStore(cdb)
    t = datetime(2026, 12, 24, 13, 15, tzinfo=ET).astimezone(timezone.utc)
    cs.save_event("OptionT1", 1, "new", t, "Sell SPX 7410C n Buy 7430C n collect $730 for 12/28",
                  read_at=t.isoformat())
    cs.conn.close()
    store = BooksStore(str(tmp_path / "books.db"))
    assert [e.message_id for e in load_replay_input(store, cdb, date(2026, 12, 28)).events] == [1]
    inp = load_replay_input(store, cdb, date(2026, 12, 24))
    res = run_replay(inp, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    for r in res.values():
        assert codes(r) == [("OptionT1:1:1:0", ("entry_next_session",))]


# --- R51: a generic exit links only to spreads named in a nearby screenshot ---------------
def _screen_run(shot_at, received_at=None, exit_at=None):
    """Entry at 10:00, "Take gains" at exit_at (13:45), one screenshot of the spread received
    at received_at. The spread's close quotes: 5.00/5.10 13:45:00-13:46:01, 4.00/4.10
    13:46:02-13:46:59, 3.00/3.10 from 13:47."""
    from desk.books.screenshots import ScreenSpread
    exit_at = exit_at or at(13, 45)
    quotes = (spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
              + spread(7410, 7430, at(13, 45), at(13, 46, 1), 5.00, 5.10)
              + spread(7410, 7430, at(13, 46, 2), at(13, 46, 59), 4.00, 4.10)
              + spread(7410, 7430, at(13, 47), at(16, 20), 3.00, 3.10, step=30))
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, "Take gains", exit_at)]
    sp = [ScreenSpread("SPX", "C", 7410, 7430, None)]
    utc = shot_at.astimezone(timezone.utc)
    screens = {77: (utc, sp) if received_at is None
               else (utc, sp, received_at.astimezone(timezone.utc))}
    inp = ReplayInput(DAY, events, ListQuoteSource(quotes), {"SPX": 7401.0}, {}, screens=screens)
    return run_replay(inp, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])


def test_generic_exit_acts_at_the_screenshot_receipt():
    # C1: posted 13:46:00, received 13:46:02: the close prices on quotes from 13:46:02 on,
    # never on the 13:45-13:46:01 quote (5.00/5.10)
    res = _screen_run(at(13, 46), received_at=at(13, 46, 2))
    for name, price in (("t1_follow/unlimited", 4.10), ("t1_disciplined/10k", 4.10)):
        [t] = res[name].trades
        assert (t.key, t.reason, t.inferred_link) == ("T1:1:1:0", "channel_exit", True)
        assert t.exit == pytest.approx(price)
        assert t.closed_at > at(13, 46, 2)


def test_screenshot_receipt_falls_back_to_posted_at():
    res = _screen_run(at(13, 46))
    [t] = res["t1_follow/unlimited"].trades
    assert t.reason == "channel_exit" and t.closed_at > at(13, 46)
    assert t.exit == pytest.approx(5.10)     # the quote observed at 13:46:00 (market)


def test_generic_exit_waits_for_a_late_screenshot_receipt():
    res = _screen_run(at(13, 46), received_at=at(13, 47))
    [t] = res["t1_follow/unlimited"].trades
    assert (t.reason, t.exit) == ("channel_exit", pytest.approx(3.10))
    assert t.closed_at >= at(13, 47)


def test_screenshot_link_acting_after_the_replay_end_is_the_next_sessions():
    res = _screen_run(at(16, 14, 30), received_at=at(16, 20), exit_at=at(16, 14))
    for name in ("t1_follow/unlimited", "t1_disciplined/10k"):
        assert ("T1:2:2:0", ("exit_next_session",)) in codes(res[name])
        [t] = res[name].trades
        assert t.reason != "channel_exit"


def test_generic_exit_with_screenshot_over_120s_away_is_unlinked():
    res = _screen_run(at(13, 48))
    for name in ("t1_follow/unlimited", "t1_disciplined/10k"):
        assert ("T1:2:2:0", ("exit_unlinked",)) in codes(res[name])
        [t] = res[name].trades
        assert t.reason != "channel_exit"


ENTRY_C = "Sell SPX 7450C n Buy 7470C n collect $500 for today"


def test_entry_fill_screenshots_do_not_link_a_generic_exit():
    # I4: a fill screenshot of a new entry (in the entry message, or just after it) is not an
    # exit link; the older trade it doesn't show is not touched either
    from desk.books.screenshots import ScreenSpread
    quotes = (spread(7450, 7470, at(9, 50), at(9, 51), 5.20, 5.40)
              + spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40))
    sp = [ScreenSpread("SPX", "C", 7410, 7430, None)]
    for screens in ({3: (at(10, 0, 30).astimezone(timezone.utc), sp)},
                    {1: (at(10, 0).astimezone(timezone.utc), sp)}):
        events = [ev(5, ENTRY_C, at(9, 50), msg=5), ev(1, ENTRY_A, at(10, 0)),
                  ev(2, "Take gains", at(10, 1))]
        inp = ReplayInput(DAY, events, ListQuoteSource(quotes), {}, {}, screens=screens)
        res = run_replay(inp, [FollowBook("unlimited")])["t1_follow/unlimited"]
        assert ("T1:2:2:0", ("exit_unlinked",)) in codes(res)
        assert sorted(t.key for t in res.trades) == ["T1:1:1:0", "T1:5:5:0"]
        assert all(t.reason != "channel_exit" for t in res.trades)


def test_generic_exit_without_screenshot_is_unlinked():
    quotes = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, "Pl book gains", at(11, 0))]
    res = run(events, quotes, [FollowBook("unlimited")])
    assert ("T1:2:2:0", ("exit_unlinked",)) in codes(res["t1_follow/unlimited"])


def test_replay_input_screens_default_empty():
    inp = ReplayInput(DAY, [], ListQuoteSource([]), {}, {})
    assert inp.screens == {}


def test_load_replay_input_reads_channel_screens(tmp_path):
    from desk.books.screenshots import ScreenSpread, spreads_to_json
    cdb = str(tmp_path / "channels.db")
    ChannelStore(cdb).conn.close()
    store = BooksStore(str(tmp_path / "books.db"))
    shot = at(13, 46).astimezone(timezone.utc)
    sp = [ScreenSpread("SPX", "C", 7410.0, 7430.0, None)]
    got = at(13, 46, 2).astimezone(timezone.utc)
    claude = at(22, 0).astimezone(timezone.utc)     # a batch read hours later does not count
    store.put_screen_read("OptionT1", 5, "h1", shot.isoformat(), "m", "v", "ok",
                          spreads_to_json(sp), claude, media_read_at=got.isoformat())
    store.put_screen_read("OptionT1", 6, "h2", shot.isoformat(), "m", "v", "failed", "[]", shot)
    store.put_screen_read("other", 7, "h3", shot.isoformat(), "m", "v", "ok",
                          spreads_to_json(sp), shot)
    inp = load_replay_input(store, cdb, DAY)
    assert inp.screens == {5: (shot, sp, got)}


def test_load_replay_input_without_screen_reads_table(tmp_path):
    cdb = str(tmp_path / "channels.db")
    ChannelStore(cdb).conn.close()
    store = BooksStore(str(tmp_path / "books.db"))
    store.conn.execute("drop table screen_reads")
    assert load_replay_input(store, cdb, DAY).screens == {}


def test_pre_open_jump_waits_for_a_due_deferred_exit():
    # a held (R42) pre-open entry, a generic exit linked by a screenshot received a minute
    # later, and an unrelated message at 09:00: the exit fires at 08:11, not at the 09:00 jump
    from desk.books.screenshots import ScreenSpread
    events = [ev(1, ENTRY_A, at(8, 0)), ev(2, "Take gains", at(8, 10)), ev(3, "gm all", at(9, 0))]
    shot = at(8, 11).astimezone(timezone.utc)
    screens = {9: (shot, [ScreenSpread("SPX", "C", 7410, 7430, None)], shot)}
    inp = ReplayInput(DAY, events, ListQuoteSource([]), {}, {}, screens=screens)
    res = run_replay(inp, [DisciplinedBook("10k", limits=BIG)])["t1_disciplined/10k"]
    [row] = [d for d in res.decisions if d.reasons == ("exited_before_decision",)]
    assert (row.key, row.ts) == ("T1:1:1:0", at(8, 11))
    assert res.trades == []


# --- lazy quotes at chain scale -------------------------------------------------------------
from desk.books.replay import SqliteQuoteSource  # noqa: E402


def _src(tmp_path, quotes):
    store = BooksStore(str(tmp_path / "books.db"))
    store.add_quotes(quotes, "schwab")
    return store, SqliteQuoteSource(store.conn, at(9, 0), at(16, 30))


def test_sqlite_source_loads_only_requested_symbols(tmp_path):
    quotes = [Quote("A", at(10, 0), 1.0, 1.1), Quote("B", at(10, 0), 2.0, 2.1)]
    _, src = _src(tmp_path, quotes)
    assert src.loaded() == set()
    assert src.latest(["A"], at(10, 1))["A"].bid == 1.0
    assert src.loaded() == {"A"}


def test_sqlite_source_matches_list_source(tmp_path):
    quotes = (spread(7410, 7430, at(10, 0), at(10, 2), 7.30, 7.40, step=7)
              + [Quote(sym("C", 7425), at(10, 0, 3), 2.0, 2.1, seen_first=at(10, 0, 3),
                       seen_last=at(10, 1, 0))])
    _, src = _src(tmp_path, quotes)
    ref = ListQuoteSource(quotes)
    syms = [sym("C", 7410), sym("C", 7430), sym("C", 7425), "NONE"]
    def norm(d):    # the db stores observation times explicitly, in UTC
        return {s: (q.ts, q.bid, q.ask, q.last, q.first_seen, q.last_seen) for s, q in d.items()}
    t = at(9, 59, 58)
    while t <= at(10, 2, 5):
        assert norm(src.latest(syms, t)) == norm(ref.latest(syms, t))
        t += timedelta(seconds=1)
    assert src.times(at(9, 0), at(17, 0)) == ref.times(at(9, 0), at(17, 0))


def test_sqlite_source_index_rows_read_last_as_bid_and_ask(tmp_path):
    _, src = _src(tmp_path, [Quote("$XSP", at(10, 0), None, None, 680.25)])
    q = src.latest(["$XSP"], at(10, 0, 1))["$XSP"]
    assert (q.bid, q.ask, q.last) == (680.25, 680.25, 680.25)


def test_naive_until_is_rejected():
    inp, books = _scenario()
    with pytest.raises(ValueError, match="timezone-aware"):
        run_replay(inp, books(), until=datetime(2026, 12, 4, 10, 0))


def test_until_replay_equals_the_full_replay_up_to_until():
    inp, books = _scenario()
    full = run_replay(inp, books())
    for t in (at(10, 0, 5), at(10, 0, 15), at(11, 0, 1), at(12, 0)):
        part = run_replay(inp, books(), until=t)
        for name, r in full.items():
            assert part[name].decisions == [d for d in r.decisions if d.ts <= t], (name, t)
            assert ([x.key for x in part[name].trades]
                    == [x.key for x in r.trades if x.opened_at <= t])


def test_until_cuts_a_deferred_exit_due_after_until():
    from desk.books.screenshots import ScreenSpread
    quotes = (spread(7410, 7430, at(10, 0), at(10, 5, 59), 7.30, 7.40)
              + spread(7410, 7430, at(10, 6), at(10, 10), 7.00, 7.10))     # +$20: market exit
    events = [ev(1, ENTRY_A, at(10, 0)), ev(2, "Take gains", at(10, 5))]
    sp = [ScreenSpread("SPX", "C", 7410, 7430, None)]
    # posted 10:05:30, received 10:06: the exit acts at 10:06
    screens = {9: (at(10, 5, 30).astimezone(timezone.utc), sp, at(10, 6).astimezone(timezone.utc))}
    inp = ReplayInput(DAY, events, ListQuoteSource(quotes), {}, {}, screens=screens)
    full = run_replay(inp, [FollowBook("unlimited")])["t1_follow/unlimited"]
    [t] = full.trades
    assert t.reason == "channel_exit" and t.closed_at > at(10, 6)
    part = run_replay(inp, [FollowBook("unlimited")], until=at(10, 5, 50))["t1_follow/unlimited"]
    [p] = part.trades
    assert p.closed_at is None
    assert part.decisions == [d for d in full.decisions if d.ts <= at(10, 5, 50)]


def _chain_db(path, n_chain=1400, chain_rows=400_000):
    """A books.db with chain_rows rows over n_chain unwatched symbols plus 10 alerted 5-wide
    spreads (20 watched symbols) quoted every 4 s, and the channels.db with their alerts."""
    import sqlite3
    store = BooksStore(str(path / "books.db"))
    store.conn.close()
    conn = sqlite3.connect(str(path / "books.db"))
    t0 = at(9, 25).astimezone(timezone.utc)
    span = int((at(16, 15) - at(9, 25)).total_seconds())

    def iso(s):
        return (t0 + timedelta(seconds=s)).isoformat()

    per = chain_rows // n_chain
    step = span // per
    chain = [occ_s for k in range(n_chain // 2)
             for occ_s in (sym("C", 5000 + k), sym("P", 5000 + k))]

    def chain_rows_gen():
        for s in chain:
            for i in range(per):
                ts = iso(i * step)
                yield (s, ts, 1.0, 1.1, None, "schwab", ts, iso(i * step + step - 1))
    conn.executemany("insert into quotes values (?, ?, ?, ?, ?, ?, ?, ?)", chain_rows_gen())

    def watched_gen():
        for k in range(10):
            short, long = 7400 + 10 * k, 7405 + 10 * k
            for i in range(0, span, 4):
                a, b = iso(i), iso(i + 3)
                yield (sym("C", short), a, 2.40, 2.50, None, "schwab", a, b)
                yield (sym("C", long), a, 1.00, 1.05, None, "schwab", a, b)
    conn.executemany("insert into quotes values (?, ?, ?, ?, ?, ?, ?, ?)", watched_gen())
    conn.commit()
    conn.close()
    cs = ChannelStore(str(path / "channels.db"))
    for k in range(10):
        t = at(10 + k // 3, 7 * (k % 3) + 1).astimezone(timezone.utc)
        cs.save_event("OptionT1", k + 1, "new", t,
                      f"Sell SPX {7400 + 10 * k}C n Buy {7405 + 10 * k}C n collect $140 for today",
                      read_at=t.isoformat())
    cs.conn.close()
    return n_chain * per


def test_chain_scale_replay_loads_few_symbols_in_bounded_memory(tmp_path):
    import time as _time
    import tracemalloc
    rows = _chain_db(tmp_path)
    assert rows >= 399_000
    store = BooksStore(str(tmp_path / "books.db"))
    tracemalloc.start()
    t0 = _time.perf_counter()
    try:
        inp = load_replay_input(store, str(tmp_path / "channels.db"), DAY)
        res = run_replay(inp, [FollowBook("unlimited"), FollowBook("10k"), FollowBook("1k")])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    elapsed = _time.perf_counter() - t0
    print(f"chain replay: peak {peak / 2**20:.1f} MB, {elapsed:.1f} s, "
          f"{len(inp.quotes.loaded())} symbols loaded")
    assert len(res["t1_follow/unlimited"].trades) == 10
    assert len(inp.quotes.loaded()) <= 40
    assert peak < 100 * 2**20


def test_quote_loader_uses_the_symbol_seen_last_index_when_present(tmp_path):
    from desk.books.store import QUOTE_INDEX, QUOTE_INDEX_SQL
    store = BooksStore(tmp_path / "b.db")
    qs = spread(7410, 7430, at(10, 0), at(10, 0, 5), 7.30, 7.40)
    store.add_quotes(qs, "schwab")
    lo, hi = at(9, 25), at(16, 15)

    def load():
        src = SqliteQuoteSource(store.conn, lo, hi)
        return src.latest([qs[0].symbol], at(10, 0, 3))
    without = load()                                    # no index: works, just slower
    assert without
    store.conn.execute(QUOTE_INDEX_SQL)
    assert load() == without
    plan = " ".join(str(tuple(r)) for r in store.conn.execute(
        "explain query plan select symbol from quotes where symbol = ? and seen_last >= ?"
        " and seen_first <= ?", ("x", "a", "b")))
    assert QUOTE_INDEX in plan
