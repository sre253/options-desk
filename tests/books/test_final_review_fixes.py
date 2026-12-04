"""Final whole-branch review fixes (C1, I1-I6 and minors). Synthetic strings only."""
from datetime import date, datetime, timedelta, timezone

import pytest

from desk.books.followers import DisciplinedBook, FollowBook
from desk.books.model import Quote
from desk.books.replay import ChannelEventRow, ListQuoteSource, ReplayInput, run_replay
from desk.books.schwab import occ_schwab
from desk.books.sim import ET
from tests.books.test_followers import BIG, CH, codes


def et(y, m, d, hh, mm, ss=0):
    return datetime(y, m, d, hh, mm, ss, tzinfo=ET)


def row(eid, text, posted, read, kind="new", msg=None):
    return ChannelEventRow(eid, CH, eid if msg is None else msg, kind,
                           posted.astimezone(timezone.utc), text, read.astimezone(timezone.utc))


def replay(day, events, quotes=(), books=None, settlements=None):
    books = books or [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)]
    return run_replay(ReplayInput(day, events, ListQuoteSource(list(quotes)), settlements or {}, {}),
                      books)


# --- C1 / I2: one expiry clock (posted_at); unknown or expired-at-receipt is unresolvable ---

def test_today_posted_before_close_read_next_morning_is_unresolvable():
    thu = date(2026, 12, 3)
    ev = row(1, "Sell SPX 7410C n Buy 7430C n collect $730 for today",
             et(2026, 12, 2, 15, 59), et(2026, 12, 3, 9, 31))
    res = replay(thu, [ev])
    for r in res.values():
        assert ("T1:1:1:0", ("unresolvable",)) in codes(r)
        assert r.trades == []


def test_unknown_expiry_token_is_unresolvable_in_books():
    ev = row(1, "Sell SPX 7410C n Buy 7430C for next friday, collect $730",
             et(2026, 12, 3, 10, 0), et(2026, 12, 3, 10, 0))
    res = replay(date(2026, 12, 3), [ev])
    for r in res.values():
        assert ("T1:1:1:0", ("unresolvable",)) in codes(r)


def test_recorder_and_followers_resolve_the_same_contract(tmp_path):
    from tests.books.test_recorder import make, watched
    # posted late Wednesday, read just after midnight: "tomorrow" is Thursday from the post
    text = "Sell SPX 7410C n Buy 7430C n collect $730 for tomorrow"
    posted, read = et(2026, 12, 2, 23, 59), et(2026, 12, 3, 0, 1)
    rec, ch, store, _ = make(tmp_path)
    ch.save_event("OptionT1", 1, "new", posted, text, read_at=read.astimezone(timezone.utc).isoformat())
    rec.tick(et(2026, 12, 3, 0, 5))
    thu = date(2026, 12, 3)
    assert occ_schwab("SPXW", thu, "C", 7410) in watched(store)
    assert not any("261204" in s for s in watched(store))

    legs = [occ_schwab("SPXW", thu, "C", 7410), occ_schwab("SPXW", thu, "C", 7430)]
    quotes = [Quote(legs[0], et(2026, 12, 3, 9, 30, s), 8.20, 8.45) for s in range(5, 35)]
    quotes += [Quote(legs[1], et(2026, 12, 3, 9, 30, s), 1.00, 1.05) for s in range(5, 35)]
    res = replay(thu, [row(1, text, posted, read)], quotes, [FollowBook("unlimited")])
    [t] = res["t1_follow/unlimited"].trades
    assert t.key == "T1:1:1:0"


def test_recorder_skips_unresolvable_entry_and_watches_the_rest(tmp_path):
    from tests.books.test_recorder import make, watched
    rec, ch, store, _ = make(tmp_path)
    text = ("Sell SPX 7400C n Buy 7415C for next friday, collect $300. "
            "Sell SPX 7500C n Buy 7515C n collect $750 for 12/4")
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 2, 16, 25), text)
    rec.tick(et(2026, 12, 2, 16, 25))
    w = watched(store)
    assert "SPXW  261204C07500000" in w and not any("C07400000" in s for s in w)
    [e] = store.events("unresolvable")
    assert e["detail"] == "event 1"
    assert store.events("alert_error") == []


def test_funnel_counts_only_resolvable_entries():
    from desk.books.attribution import funnel
    evs = [row(1, "Sell SPX 7410C n Buy 7430C n collect $730 for today",
               et(2026, 12, 2, 15, 59), et(2026, 12, 3, 9, 31)),
           row(2, "Sell SPX 7410C n Buy 7430C for next friday, collect $730",
               et(2026, 12, 3, 10, 0), et(2026, 12, 3, 10, 0)),
           row(3, "Sell SPX 7410C n Buy 7430C n collect $730 for today",
               et(2026, 12, 3, 10, 0), et(2026, 12, 3, 10, 0))]
    res = replay(date(2026, 12, 3), evs)
    f = funnel(res["t1_follow/unlimited"], evs)
    assert (f.received, f.supported) == (3, 1)


# --- I1: exchange quoteTime kept; observation time (seen_first/seen_last) drives freshness --

def test_store_dedupe_updates_seen_last(tmp_path):
    from desk.books.store import BooksStore
    s = BooksStore(tmp_path / "b.db")
    qt = et(2026, 12, 4, 9, 0)                   # exchange quoteTime: last change
    q = Quote("SPXW  261204C07430000", qt, 1.00, 1.05)
    t1, t2 = et(2026, 12, 4, 10, 0), et(2026, 12, 4, 10, 0, 3)
    assert s.add_quotes([q], "schwab", seen_at=t1) == 1
    assert s.add_quotes([q], "schwab", seen_at=t2) == 0
    rows = [dict(r) for r in s.conn.execute("select * from quotes")]
    assert len(rows) == 1
    utc = lambda t: t.astimezone(timezone.utc).isoformat()
    assert (rows[0]["ts"], rows[0]["seen_first"], rows[0]["seen_last"]) == (utc(qt), utc(t1), utc(t2))
    # a changed quote with the same quoteTime is a new row
    assert s.add_quotes([Quote(q.symbol, qt, 1.00, 1.10)], "schwab", seen_at=t2) == 1
    # a null last price still dedupes
    assert s.add_quotes([q], "schwab", seen_at=et(2026, 12, 4, 10, 0, 6)) == 0


def test_store_migrates_old_quotes_table(tmp_path):
    import sqlite3
    from desk.books.store import BooksStore
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("create table quotes (symbol text not null, ts text not null, bid real, ask real,"
              " last real, source text not null, primary key (symbol, ts))")
    c.execute("insert into quotes values ('A', '2026-12-04T15:00:00+00:00', 1, 2, null, 'schwab')")
    c.commit()
    c.close()
    s = BooksStore(p)
    r = dict(s.conn.execute("select * from quotes").fetchone())
    assert r["seen_first"] == r["seen_last"] == "2026-12-04T15:00:00+00:00"
    assert s.add_quotes([Quote("A", datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc), 1, 2)],
                        "schwab", seen_at=datetime(2026, 12, 4, 15, 0, 9, tzinfo=timezone.utc)) == 0


def test_quiet_leg_reobserved_every_poll_fills():
    from tests.books.test_followers import DAY, at, ev, run, sym
    # the long leg's quote last changed at 09:00 but is seen again on every poll
    quiet = Quote(sym("C", 7430), at(9, 0), 1.00, 1.05, seen_first=at(9, 30), seen_last=at(10, 1))
    active = [Quote(sym("C", 7410), at(10, 0, s), 8.20, 8.45) for s in range(60)]
    res = run([ev(1, "Sell SPX 7410C n Buy 7430C n collect $730 for today", at(10, 0))],
              active + [quiet], [FollowBook("unlimited")])
    [t] = res["t1_follow/unlimited"].trades
    assert t.opened_at == at(10, 0, 2)


def test_symbol_not_seen_for_over_5s_is_stale():
    from desk.books.sim import Leg, Order, mark_to_close, try_fill
    t0 = et(2026, 12, 3, 10, 0)
    q = Quote("S", t0 - timedelta(minutes=30), 0.80, 1.20, seen_first=t0, seen_last=t0)
    legs = [Leg("S", "sell")]
    assert mark_to_close(legs, {"S": q}, t0 + timedelta(seconds=5)) == (1.20, False)
    assert mark_to_close(legs, {"S": q}, t0 + timedelta(seconds=6)) == (1.20, True)
    o = Order("o", "a", legs, 0.80, True, t0 - timedelta(seconds=10), t0 + timedelta(minutes=9),
              "open", "r")
    assert try_fill(o, t0 + timedelta(seconds=5), {"S": q}, f=0) == 0.80
    assert try_fill(o, t0 + timedelta(seconds=6), {"S": q}, f=0) is None
    # seen only before receipt + 2 s: not eligible even if the quoteTime is fresh
    o2 = Order("o", "a", legs, 0.80, True, t0, t0 + timedelta(minutes=9), "open", "r")
    q2 = Quote("S", t0, 0.80, 1.20, seen_first=t0, seen_last=t0 + timedelta(seconds=1))
    assert try_fill(o2, t0 + timedelta(seconds=3), {"S": q2}, f=0) is None
    # not yet observed at t: never used
    from desk.books.replay import ListQuoteSource
    src = ListQuoteSource([Quote("S", t0 - timedelta(hours=1), 0.8, 1.2, seen_first=t0, seen_last=t0)])
    assert src.latest(["S"], t0 - timedelta(seconds=1)) == {}
    assert src.latest(["S"], t0)["S"].bid == 0.8


def test_load_replay_input_uses_observation_window(tmp_path):
    from desk.books.replay import load_replay_input
    from desk.books.store import BooksStore
    from desk.channels import ChannelStore
    from tests.books.test_followers import DAY, at, sym
    cdb = str(tmp_path / "channels.db")
    ChannelStore(cdb).conn.close()
    store = BooksStore(str(tmp_path / "books.db"))
    s = sym("C", 7430)
    store.add_quotes([Quote(s, at(9, 0), 1.0, 1.05)], "schwab", seen_at=at(9, 40))
    store.add_quotes([Quote(s, at(9, 0), 1.0, 1.05)], "schwab", seen_at=at(10, 0))
    inp = load_replay_input(store, cdb, DAY)
    q = inp.quotes.latest([s], at(10, 0))[s]
    assert (q.ts, q.seen_first, q.seen_last) == (at(9, 0), at(9, 40), at(10, 0))


def test_recorder_records_poll_time_as_observation(tmp_path):
    from tests.books.test_recorder import FakeSchwab, make
    sc = FakeSchwab()
    sc.ts = et(2026, 12, 3, 9, 0)              # quoteTime long before the polls
    rec, ch, store, _ = make(tmp_path, schwab=sc)
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0),
                  "Sell SPX 7400C n Buy 7415C n collect $750 for Friday")
    rec.tick(et(2026, 12, 3, 10, 0, 5))
    rec.tick(et(2026, 12, 3, 10, 0, 8))
    r = dict(store.conn.execute("select * from quotes where symbol = '$SPX'").fetchone())
    utc = lambda t: t.astimezone(timezone.utc).isoformat()
    assert (r["ts"], r["seen_first"], r["seen_last"]) == (
        utc(sc.ts), utc(et(2026, 12, 3, 10, 0, 5)), utc(et(2026, 12, 3, 10, 0, 8)))
    assert store.conn.execute("select count(*) from quotes where symbol = '$SPX'").fetchone()[0] == 1


# --- I3: cosmetic edits never re-open an alert ---------------------------------------------

def test_identical_edit_of_governor_rejection_is_ignored():
    # (was a first_15_min rejection; since R42 a 09:35 alert is held to 09:45, so the governor
    # rejection used here is 0dte_after_1500)
    from tests.books.test_followers import at, ev, run, spread
    text = "Sell SPX 7410C n Buy 7430C n collect $730 for today"
    quotes = spread(7410, 7430, at(15, 30), at(15, 32), 7.20, 7.40)
    events = [ev(1, text, at(15, 5), msg=7), ev(2, text, at(15, 30), kind="edit", msg=7)]
    res = run(events, quotes, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert ("T1:7:1:0", ("0dte_after_1500",)) in codes(d)
    assert ("T1:7:2:0", ("edit_ignored",)) in codes(d)
    assert d.trades == []
    f = res["t1_follow/unlimited"]             # its 15:05 entry went unfilled: not revived
    assert f.trades == [] and ("T1:7:2:0", ("edit_ignored",)) in codes(f)


def test_identical_edit_of_held_entry_that_went_unfilled_is_ignored():
    from tests.books.test_followers import at, ev, run, spread
    text = "Sell SPX 7410C n Buy 7430C n collect $730 for today"
    quotes = spread(7410, 7430, at(10, 30), at(10, 32), 7.20, 7.40)
    events = [ev(1, text, at(9, 35), msg=7), ev(2, text, at(10, 30), kind="edit", msg=7)]
    res = run(events, quotes, [DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert ("T1:7:1:0", ("held_until_0945",)) in codes(d)
    assert any(r.key == "T1:7:1:0" and r.accepted and r.ts == at(9, 45) for r in d.decisions)
    assert ("T1:7:1:0", ("entry_unfilled",)) in codes(d)
    assert ("T1:7:2:0", ("edit_ignored",)) in codes(d) and d.trades == []


def test_edit_changing_credit_is_re_evaluated():
    from tests.books.test_followers import at, ev, run, spread
    quotes = spread(7410, 7430, at(10, 30), at(10, 32), 7.20, 7.40)
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $730 for today", at(9, 35), msg=7),
              ev(2, "Sell SPX 7410C n Buy 7430C n collect $725 for today", at(10, 30),
                 kind="edit", msg=7)]
    res = run(events, quotes, [DisciplinedBook("10k", limits=BIG)])
    d = res["t1_disciplined/10k"]
    assert any(r.key == "T1:7:2:0" and r.accepted for r in d.decisions)
    [t] = d.trades
    assert t.key == "T1:7:2:0"


def test_flag_only_edit_is_cosmetic():
    from tests.books.test_followers import at, ev, run
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $730 for today", at(9, 35), msg=7),
              ev(2, "Sell SPX 7410C n Buy 7430C n collect $730 for today. Double size", at(10, 30),
                 kind="edit", msg=7)]
    res = run(events, [], [DisciplinedBook("10k", limits=BIG)])
    assert ("T1:7:2:0", ("edit_ignored",)) in codes(res["t1_disciplined/10k"])


# --- I4: implausible credit is logged; the book falls back to mid --------------------------

def test_implausible_credit_entry_is_skipped_by_both_books():
    from desk.books.attribution import funnel
    from tests.books.test_followers import at, ev, run, spread
    quotes = spread(7410, 7430, at(10, 0, 3), at(10, 1), 2.00, 2.20)
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $5 for today", at(10, 0))]
    res = run(events, quotes, [FollowBook("unlimited"), DisciplinedBook("10k", limits=BIG)])
    for r in res.values():
        assert ("T1:1:1:0", ("credit_implausible",)) in codes(r)
        assert r.trades == [] and not any(d.accepted for d in r.decisions)
        f = funnel(r, events)
        assert (f.received, f.supported) == (1, 0)


# --- I5: SPX third Friday trades SPXW (PM) unless the alert says AM / monthly -----------------

def test_option_root_third_friday_is_spxw_unless_am():
    from desk.books.schwab import option_root
    third = date(2026, 12, 18)
    assert option_root("SPX", third) == ("SPXW", "PM")
    assert option_root("SPX", third, am=True) == ("SPX", "AM")
    assert option_root("SPX", date(2026, 12, 11), am=True) == ("SPXW", "PM")   # no AM series


def _third_friday_run(text, settlements):
    third = date(2026, 12, 18)
    root = "SPX" if "monthly" in text else "SPXW"
    legs = [occ_schwab(root, third, "C", 7410), occ_schwab(root, third, "C", 7430)]
    t = lambda s: et(2026, 12, 18, 10, 0, s)
    quotes = [Quote(legs[0], t(s), 8.20, 8.45) for s in range(3, 30)]
    quotes += [Quote(legs[1], t(s), 1.00, 1.05) for s in range(3, 30)]
    return replay(third, [row(1, text, t(0), t(0))], quotes, [FollowBook("unlimited")],
                  settlements)["t1_follow/unlimited"]


def test_third_friday_books_use_spxw_and_pm_settlement():
    r = _third_friday_run("Sell SPX 7410C n Buy 7430C n collect $730 for today", {"SPX": 7400.0})
    [t] = r.trades
    assert t.reason == "settled" and t.exit == pytest.approx(0.0)


def test_am_flagged_position_is_not_settled_on_the_pm_value():
    r = _third_friday_run("Sell SPX 7410C n Buy 7430C n collect $730 for today, monthly",
                          {"SPX": 7400.0})
    [t] = r.trades
    assert t.reason == "unsettled"


# --- I6: event exit with no live spot is due (fail safe) -----------------------------------

def test_event_exit_due_when_spot_unknown():
    from desk.books.calendar import Event
    from datetime import time
    thu, fri = date(2026, 12, 3), date(2026, 12, 4)
    legs = [occ_schwab("SPXW", fri, "C", 7410), occ_schwab("SPXW", fri, "C", 7430)]
    t0 = et(2026, 12, 3, 15, 40)
    quotes = []
    for s in range(0, 600):
        t = t0 + timedelta(seconds=s)
        quotes += [Quote(legs[0], t, 8.20, 8.45), Quote(legs[1], t, 1.00, 1.05)]
    ev = row(1, "Sell SPX 7410C n Buy 7430C n collect $730 for Friday", t0, t0)
    inp = ReplayInput(thu, [ev], ListQuoteSource(quotes), {}, {},
                      (Event(fri, time(8, 30), "NFP"),))       # no $SPX quotes at all
    r = run_replay(inp, [DisciplinedBook("10k", limits=BIG)])["t1_disciplined/10k"]
    [t] = r.trades
    assert t.reason == "event_exit" and t.closed_at >= et(2026, 12, 3, 15, 45)


# --- minors: recorder exit 3 on repeated auth failure; ETF close settlement ----------------

def test_recorder_exits_3_after_5_consecutive_auth_failures(tmp_path):
    from desk.books.recorder import AUTH_FAIL_LIMIT, main
    from desk.books.settings import BooksSettings
    from desk.channels import ChannelStore
    from tests.books.test_recorder import FakeSchwab
    assert AUTH_FAIL_LIMIT == 5
    tok = tmp_path / "tok.json"
    tok.write_text("{}")
    s = BooksSettings(_env_file=None, SCHWAB_APP_KEY="k", SCHWAB_APP_SECRET="s",
                      SCHWAB_TOKEN_PATH=str(tok), BOOKS_DB_PATH=str(tmp_path / "b.db"),
                      CHANNELS_DB_PATH=str(tmp_path / "c.db"))
    ChannelStore(s.CHANNELS_DB_PATH).save_event(
        "OptionT1", 1, "new", et(2026, 12, 3, 10, 0),
        "Sell SPX 7400C n Buy 7415C n collect $750 for Friday")
    sc = FakeSchwab(None)
    sc.last_error = "AuthFailed"
    sleeps = []
    clock = iter([et(2026, 12, 3, 10, 0, 3 * i) for i in range(20)])
    assert main(settings=s, schwab=sc, sleep=sleeps.append, clock=lambda: next(clock)) == 3
    assert len(sc.calls) == 5
    # a non-auth failure (network) never exits: the gap is recorded and polling continues
    sc2 = FakeSchwab(None)
    sc2.last_error = "ConnectionError"
    clock = iter([et(2026, 12, 3, 10, 0, 3 * i) for i in range(8)])

    def stop(x):
        if len(sc2.calls) >= 7:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        main(settings=s, schwab=sc2, sleep=stop, clock=lambda: next(clock))


def test_etf_settlement_uses_regular_market_close(tmp_path):
    from tests.books.test_recorder import FakeSchwab, make
    class Closing(FakeSchwab):
        def quotes(self, symbols):
            self.calls.append(list(symbols))
            return {x: Quote(x, et(2026, 12, 4, 16, 0, 3), 1.0, 1.2, 601.5,
                             close=601.0 if x == "SPY" else None) for x in symbols}
    rec, ch, store, _ = make(tmp_path, schwab=Closing())
    ch.save_event("OptionT1", 1, "new", et(2026, 12, 3, 10, 0),
                  "Sell SPY 600C n Buy 601C n collect $50 for 12/4. "
                  "Sell QQQ 600C n Buy 601C n collect $50 for 12/4")
    rec.tick(et(2026, 12, 4, 16, 0, 5))
    got = {r[0]: r[1] for r in store.conn.execute("select underlying, value from settlements")}
    assert got == {"SPY": 601.0, "QQQ": 601.5}


def test_books_service_is_hardened_and_token_under_data():
    from pathlib import Path
    from desk.books.settings import BooksSettings
    unit = (Path(__file__).parents[2] / "deploy" / "options-desk-books.service").read_text()
    for line in ("NoNewPrivileges=yes", "ProtectSystem=strict",
                 "ReadWritePaths=/opt/options-desk/data", "ProtectHome=yes", "PrivateTmp=yes",
                 "RestartPreventExitStatus=2 3"):
        assert line in unit.splitlines(), line
    f = BooksSettings.model_fields
    for name in ("SCHWAB_TOKEN_PATH", "BOOKS_DB_PATH", "CHANNELS_DB_PATH"):
        assert f[name].default.startswith("data/"), name


def test_report_notes_rulings_placeholder_and_data_quality_counts():
    from desk.books.report import build_report
    from tests.books.test_followers import DAY, at, ev, run, spread
    # quotes stop at 10:02: the open trade is marked stale from then on and left unsettled
    quotes = spread(7410, 7430, at(10, 0), at(10, 2), 7.20, 7.40)
    events = [ev(1, "Sell SPX 7410C n Buy 7430C n collect $730 for today", at(10, 0))]
    res = run(events, quotes, [FollowBook("unlimited")])
    inp = ReplayInput(DAY, events, ListQuoteSource(quotes), {}, {})
    text = build_report(DAY, inp, res, True)
    assert "R42" in text and "R43" in text and "09:45" in text and "R24" not in text
    assert "positions are not carried across days" in text
    assert "EM_FRACTION" in text and "1% of spot" in text and "not the ATM straddle" in text
    r = res["t1_follow/unlimited"]
    stale = sum(1 for p in r.equity if p.stale)
    assert stale > 300
    assert f"| t1_follow/unlimited | 1 | {stale} | {len(r.equity)} | 0 |" in text


def test_store_migration_is_atomic(tmp_path, monkeypatch):
    import sqlite3
    from desk.books import store as st
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("create table quotes (symbol text not null, ts text not null, bid real, ask real,"
              " last real, source text not null, primary key (symbol, ts))")
    c.execute("insert into quotes values ('A', '2026-12-04T15:00:00+00:00', 1, 2, null, 'schwab')")
    c.commit()
    c.close()
    # the index statement fails after the rename and the new table: all of it must roll back
    monkeypatch.setattr(st, "SCHEMA", st.SCHEMA.replace("quotes_key on quotes (symbol,",
                                                        "quotes_key on quotes (nosuchcol,"))
    with pytest.raises(sqlite3.Error):
        st.BooksStore(p)
    c = sqlite3.connect(p)
    assert [r[1] for r in c.execute("pragma table_info(quotes)")] == [
        "symbol", "ts", "bid", "ask", "last", "source"]
    assert c.execute("select count(*) from quotes").fetchone()[0] == 1
