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
