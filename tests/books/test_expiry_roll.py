"""X5: a dated expiry on a weekend or holiday rolls to the next session (books only), and every
skipped entry alert of an alerted channel account gets one Telegram message. Synthetic only."""
from datetime import date, datetime, timedelta, timezone

import pytest

from desk.alerts_rc import resolve_alert_expiry
from desk.books import live
from desk.books.expiry import resolve_books_expiry
from desk.books.followers import DisciplinedBook, FollowBook
from desk.books.model import Quote
from desk.books.replay import ChannelEventRow, ListQuoteSource, ReplayInput, run_replay
from desk.books.schwab import occ_schwab
from desk.books.sim import ET

MON = date(2026, 12, 7)
CH = "T1"
LONG_BID, LONG_ASK = 1.00, 1.05
ROLL = "Sell SPX 7290P n Buy 7275P n collect $500 for 12/6"


def et(y, mo, d, h, mi, s=0):
    return datetime(y, mo, d, h, mi, s, tzinfo=ET)


SUN_2208 = et(2026, 12, 6, 22, 8)


# --- resolve_books_expiry ---------------------------------------------------------------------
def test_sunday_date_posted_sunday_night_rolls_to_monday():
    assert resolve_books_expiry("12/6", SUN_2208, SUN_2208) == (MON, date(2026, 12, 6))
    assert resolve_books_expiry("12/06", SUN_2208, SUN_2208) == (MON, date(2026, 12, 6))
    with pytest.raises(ValueError):     # unchanged for v0.2
        resolve_alert_expiry("12/6", SUN_2208, SUN_2208)


def test_saturday_date_posted_saturday_rolls_to_monday():
    sat = et(2026, 12, 5, 11, 0)
    assert resolve_books_expiry("12/5", sat, sat) == (MON, date(2026, 12, 5))


def test_holiday_date_rolls_to_the_next_session():
    t = et(2026, 12, 23, 10, 0)     # 12/25 is a holiday (Friday): next session Monday 12/28
    assert resolve_books_expiry("12/25", t, t) == (date(2026, 12, 28), date(2026, 12, 25))


def test_past_session_date_still_raises():
    mon = et(2026, 12, 7, 9, 31)
    with pytest.raises(ValueError, match="past"):
        resolve_books_expiry("12/4", mon, mon)


def test_friday_date_posted_friday_after_the_close_still_raises():
    fri = et(2026, 12, 4, 17, 0)
    with pytest.raises(ValueError):
        resolve_alert_expiry("12/4", fri, fri)
    with pytest.raises(ValueError):
        resolve_books_expiry("12/4", fri, fri)


def test_weekend_date_older_than_the_alert_day_is_refused():
    tue = et(2026, 12, 8, 10, 0)    # "12/6" rolls to Monday 12/7, before Tuesday's session
    with pytest.raises(ValueError, match="past"):
        resolve_books_expiry("12/6", tue, tue)


def test_relative_rules_and_session_dates_are_unchanged():
    t = et(2026, 12, 4, 10, 0)
    for rule in ("today", "tomorrow", "friday", "12/11"):
        assert resolve_books_expiry(rule, t, t) == (resolve_alert_expiry(rule, t, t), None)
    with pytest.raises(ValueError):
        resolve_books_expiry(None, t, t)
    with pytest.raises(ValueError):
        resolve_books_expiry("2/30", t, t)


# --- replay: the Sunday-night alert ------------------------------------------------------------
def ev(eid, text, t, kind="new", msg=None):
    utc = t.astimezone(timezone.utc)
    return ChannelEventRow(eid, CH, eid if msg is None else msg, kind, utc, text, utc)


def put_spread(short, long, t0, t1, bid, ask, expiry=MON):
    out, t = [], t0
    while t <= t1:
        out.append(Quote(occ_schwab("SPXW", expiry, "P", short), t, bid + LONG_ASK, ask + LONG_BID))
        out.append(Quote(occ_schwab("SPXW", expiry, "P", long), t, LONG_BID, LONG_ASK))
        t += timedelta(seconds=1)
    return out


def run(events, quotes, books, day=MON):
    return run_replay(ReplayInput(day, events, ListQuoteSource(quotes), {}, {}), books)


def msgs(events, quotes, books, accounts, day=MON):
    res = run(events, quotes, books, day)
    return live.pending_messages(day, [("t1", [], res, True)], set(), accounts), res


def test_sunday_night_entry_for_12_6_is_entered_for_monday_and_says_read_as():
    quotes = put_spread(7290, 7275, SUN_2208, SUN_2208 + timedelta(minutes=1), 4.90, 5.10)
    out, res = msgs([ev(1, ROLL, SUN_2208)], quotes, [FollowBook("10k")], {"t1_follow/10k"})
    r = res["t1_follow/10k"]
    assert ("expiry_rolled:2026-12-06->2026-12-07",) in [d.reasons for d in r.decisions]
    assert [t.key for t in r.trades] == ["T1:1:1:0"]
    assert occ_schwab("SPXW", MON, "P", 7290) in [s for s, *_ in r.trades[0].legs]
    texts = [t for _, t in out]
    assert texts[0] == ("[t1_follow/10k] entry SPX 7290/7275P working at 5.00 12/06 22:08 ET "
                        "(date 12/06 read as 12/07)")
    assert not any("skipped" in t for t in texts)


def test_a_later_exit_links_to_the_rolled_entry():
    quotes = put_spread(7290, 7275, SUN_2208, SUN_2208 + timedelta(minutes=1), 4.90, 5.10)
    events = [ev(1, ROLL, SUN_2208), ev(2, "Book gains on 7290/7275", et(2026, 12, 7, 10, 0))]
    r = run(events, quotes, [FollowBook("10k")])["t1_follow/10k"]
    reasons = [d.reasons for d in r.decisions]
    assert ("exit_unlinked",) not in reasons
    assert ("exit_limit_working",) in reasons


# --- skip messages -----------------------------------------------------------------------------
def _skip(text, t, books=None, accounts=("t1_follow/10k",), quotes=(), day=MON):
    out, _ = msgs([ev(1, text, t)], list(quotes), books or [FollowBook("10k")], set(accounts),
                  day)
    return out


def test_past_session_date_skip_message():
    out = _skip("Sell SPX 7290P n Buy 7275P n collect $500 for 12/4", et(2026, 12, 7, 9, 31))
    [(key, text)] = out
    assert text == ("[t1_follow/10k] SPX bull put 7290/7275P exp 12/04 credit 5.00 skipped: "
                    "expiry 12/04 already past 09:31 ET")
    assert key.startswith("2026-12-07|t1_follow/10k|T1:1:1:0|skip|")


def test_unreadable_expiry_skip_message():
    [(_, text)] = _skip("Sell SPX 7290P n Buy 7275P n collect $500 for 2/30", et(2026, 12, 7, 10, 0))
    assert text.endswith("skipped: cannot read the expiry 10:00 ET")


def test_unsupported_underlying_skip_message():
    [(_, text)] = _skip("Sell TSLA 400P n Buy 395P n collect $100 for today",
                        et(2026, 12, 7, 10, 0))
    assert text == ("[t1_follow/10k] TSLA bull put 400/395P exp today credit 1.00 skipped: "
                    "TSLA not supported 10:00 ET")


def test_implausible_credit_skip_message():
    [(_, text)] = _skip("Sell SPX 7410C n Buy 7430C n collect $5 for today", et(2026, 12, 7, 10, 0))
    assert text.endswith("skipped: credit looks wrong 10:00 ET")
    assert text.startswith("[t1_follow/10k] SPX bear call 7410/7430C exp today no credit")


def test_unaffordable_skip_message():
    from desk.books.account import Limits
    poor = FollowBook("10k", limits=Limits(100, 5000, 5000, 20000))
    [(_, text)] = _skip("Sell SPX 7290P n Buy 7275P n collect $500 for today",
                        et(2026, 12, 7, 10, 0), books=[poor])
    assert text.endswith("skipped: not enough cash 10:00 ET")


def test_governor_rejection_skip_message_for_an_alerted_disciplined_account():
    t = et(2026, 12, 7, 10, 0)
    quotes = put_spread(7290, 7275, t, t + timedelta(minutes=1), 4.90, 5.10)
    out = _skip("Sell SPX 7290P n Buy 7275P n collect $500 for today", t,
                books=[DisciplinedBook("10k")], accounts=("t1_disciplined/10k",), quotes=quotes)
    [(key, text)] = [m for m in out if "|skip|" in m[0]]
    assert text.startswith("[t1_disciplined/10k] SPX bull put 7290/7275P exp today credit 5.00 "
                           "skipped: ")
    assert "per trade cap" in text


def test_no_message_for_duplicates_edits_deletes_and_other_days():
    t = et(2026, 12, 7, 10, 0)
    bad = "Sell TSLA 400P n Buy 395P n collect $100 for today"
    events = [ev(1, bad, t, msg=5), ev(2, bad, t + timedelta(seconds=1), msg=5),     # duplicate
              ev(3, bad, t + timedelta(seconds=2), kind="edit", msg=5),             # cosmetic edit
              ev(4, "", t + timedelta(seconds=3), kind="delete", msg=5),
              ev(5, bad, et(2026, 12, 7, 16, 5), msg=6)]                                  # next session
    out, res = msgs(events, [], [FollowBook("10k")], {"t1_follow/10k"})
    assert len(out) == 1 and "|T1:5:1:0|skip|" in out[0][0]
    codes = [d.reasons[0] for d in res["t1_follow/10k"].decisions]
    assert {"duplicate_ignored", "edit_ignored", "delete_logged", "entry_next_session"} <= set(codes)


def test_price_ran_keeps_its_single_x3_message():
    t = et(2026, 12, 7, 10, 0)
    quotes = put_spread(7290, 7275, t, t + timedelta(minutes=6), 4.00, 5.40)
    out = _skip("Sell SPX 7290P n Buy 7275P n collect $500 for today", t, quotes=quotes)
    kinds = [k.split("|")[3] for k, _ in out]
    assert kinds.count("skipped") == 1 and "skip" not in kinds


def test_skip_is_sent_once_across_runs_and_routes_to_the_main_chat():
    t = et(2026, 12, 7, 10, 0)
    res = run([ev(1, "Sell TSLA 400P n Buy 395P n collect $100 for today", t)], [],
              [FollowBook("10k")])
    sections = [("t1", [], res, True)]
    out = live.pending_messages(MON, sections, set(), {"t1_follow/10k"})
    assert len(out) == 1
    assert live.chat_of(out[0][0], True) == live.MAIN
    assert live.pending_messages(MON, sections, {k for k, _ in out}, {"t1_follow/10k"}) == []


def test_a_skip_fixed_by_a_material_edit_says_so_on_the_entry():
    t = et(2026, 12, 7, 10, 0)
    quotes = put_spread(7290, 7275, t, t + timedelta(minutes=1), 4.90, 5.10)
    events = [ev(1, "Sell SPX 7290P n Buy 7275P n collect $500 for 12/4", t, msg=9),
              ev(2, "Sell SPX 7290P n Buy 7275P n collect $500 for 12/7", t + timedelta(seconds=5),
                 kind="edit", msg=9)]
    out, _ = msgs(events, quotes, [FollowBook("10k")], {"t1_follow/10k"})
    texts = [t for _, t in out]
    assert "skipped: expiry 12/04 already past" in texts[0]
    assert texts[1] == ("[t1_follow/10k] entry SPX 7290/7275P working at 5.00 10:00 ET "
                        "(the alert was edited: the earlier skip no longer applies)")


def test_a_rolled_entry_counts_in_the_funnel_and_filled_never_exceeds_affordable():
    from desk.books.attribution import funnel
    quotes = put_spread(7290, 7275, SUN_2208, SUN_2208 + timedelta(minutes=1), 4.90, 5.10)
    events = [ev(1, ROLL, SUN_2208)]
    r = run(events, quotes, [FollowBook("10k")])["t1_follow/10k"]
    f = funnel(r, events)
    assert (f.received, f.supported, f.affordable, f.filled) == (1, 1, 1, 1)
    assert f.filled <= f.affordable <= f.supported
