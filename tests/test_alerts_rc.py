from datetime import date, datetime
from zoneinfo import ZoneInfo

from desk.alerts_rc import EntryAlert, ExitAlert, OpenRef, link_exit, parse, resolve_expiry
from desk.books.calendar import is_session

ET = ZoneInfo("America/New_York")


def at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=ET)


def test_entry_spx_bear_call_range_credit():
    assert parse("Sell SPX 7420C n Buy 7435C n collect $620 to $610 for today") == [
        EntryAlert("SPX", "C", 7420.0, 7435.0, "today", 6.10, frozenset())
    ]


def test_entry_friday_dont_miss():
    [e] = parse("Sell SPX 7400C n Buy 7415C n collect $750 for Friday - Don't miss trade")
    assert e.expiry_rule == "friday"
    assert e.credit == 7.50
    assert "dont_miss" in e.flags


def test_entry_qqq_dated():
    [e] = parse("Sell QQQ 668C n Buy 670C for 12/3 n collect $109")
    assert (e.underlying, e.right, e.short, e.long, e.expiry_rule, e.credit) == (
        "QQQ", "C", 668.0, 670.0, "12/3", 1.09)


def test_entry_without_symbol_infers_spx():
    [e] = parse("Sell 7410C n Buy 7430C n collect $730 to $750 for today")
    assert e.underlying == "SPX"
    assert e.credit == 7.30


def test_entry_without_symbol_low_strike_ambiguous():
    assert parse("Sell 668C n Buy 670C n collect $109 for today") == []


def test_credit_decimal_per_share_and_tomorrow():
    [e] = parse("Sell QQQ 668C n Buy 670C collect $1.09 for tmrw")
    assert e.credit == 1.09
    assert e.expiry_rule == "tomorrow"


def test_entry_put_and_flags():
    [e] = parse("Sell SPX 7300P n Buy 7285P n collect $600 for today. Double size, high risk")
    assert e.right == "P"
    assert e.flags == frozenset({"double_size", "high_risk"})


def test_exit_strikes():
    assert parse("40% on 7410/7425 Bear calls for those who are holding") == [
        ExitAlert("strikes", None, "C", 7410.0, 7425.0, None)
    ]


def test_exit_strikes_close_bull_puts():
    assert parse("Close 7300/7285 bull puts") == [
        ExitAlert("strikes", None, "P", 7300.0, 7285.0, None)
    ]


def test_exit_underlying_side():
    assert parse("Take gains on remaining QQQ Bear calls") == [
        ExitAlert("underlying_side", "QQQ", "C", None, None, None)
    ]


def test_exit_generic():
    assert parse("Pl book gains") == [ExitAlert("generic", None, None, None, None, None)]


def test_close_phrases_generic():
    assert parse("close all positions")[0].scope == "generic"
    assert parse("take loss")[0].scope == "generic"


def test_market_close_is_not_exit():
    assert parse("Market close in 10 mins, stay safe") == []
    assert parse("holding into the close, exit strategy later") == []


def test_non_alert_chatter():
    assert parse("52 out of last 55 trades made gains, let's continue") == []


def test_exit_and_entry_in_text_order():
    r = parse("Book gains. Sell SPX 7420C n Buy 7435C collect $600 for today")
    assert [type(x) for x in r] == [ExitAlert, EntryAlert]
    r = parse("Sell SPX 7420C n Buy 7435C collect $600 for today. Close all")
    assert [type(x) for x in r] == [EntryAlert, ExitAlert]


def test_resolve_expiry_after_close_today_is_next_session():
    assert resolve_expiry("today", at(2026, 12, 2, 16, 25), is_session) == date(2026, 12, 3)


def test_resolve_expiry_today_before_close():
    assert resolve_expiry("today", at(2026, 12, 2, 15, 59), is_session) == date(2026, 12, 2)


def test_resolve_expiry_tomorrow_skips_weekend():
    assert resolve_expiry("tomorrow", at(2026, 12, 4, 10, 0), is_session) == date(2026, 12, 7)


def test_resolve_expiry_dated_rolls_year():
    assert resolve_expiry("12/3", at(2026, 12, 2, 10, 0), is_session) == date(2026, 12, 3)
    assert resolve_expiry("1/5", at(2026, 12, 20, 10, 0), is_session) == date(2027, 1, 5)
    assert resolve_expiry("12/1", at(2026, 12, 10, 10, 0), is_session) == date(2026, 12, 1)


def test_resolve_expiry_friday_from_wednesday():
    assert resolve_expiry("friday", at(2026, 12, 2, 16, 25), is_session) == date(2026, 12, 4)


def test_resolve_expiry_friday_today_included_before_close():
    assert resolve_expiry("friday", at(2026, 12, 4, 10, 0), is_session) == date(2026, 12, 4)


def test_resolve_expiry_friday_after_close_is_next_week():
    assert resolve_expiry("friday", at(2026, 12, 4, 16, 25), is_session) == date(2026, 12, 11)


def test_resolve_expiry_weekday_holiday_uses_prior_session():
    # 2026-12-25 (Friday) is closed
    assert resolve_expiry("friday", at(2026, 12, 21, 10, 0), is_session) == date(2026, 12, 24)


def test_resolve_expiry_weekday_holiday_prior_before_received_goes_next_week():
    # received Thu 12-24 after close: prior session 12-24 is unusable; next week's Friday
    # (2027-01-01) is also a holiday, so its prior session 12-31 is used
    assert resolve_expiry("friday", at(2026, 12, 24, 17, 0), is_session) == date(2026, 12, 31)


def ref(key, und, right, s, l, exp, opened):
    return OpenRef(key, und, right, s, l, exp, opened)


A = ref("A", "SPX", "C", 7410.0, 7425.0, date(2026, 12, 2), at(2026, 12, 2, 10, 19))
B = ref("B", "QQQ", "C", 668.0, 670.0, date(2026, 12, 3), at(2026, 12, 2, 15, 17))


def test_generic_exit_links_to_latest_entry_underlying_and_expiry():
    g = ExitAlert("generic", None, None, None, None, None)
    assert link_exit(g, [A, B]) == (["B"], True)


def test_generic_exit_no_open_trades():
    assert link_exit(ExitAlert("generic", None, None, None, None, None), []) == ([], True)


def test_generic_exit_closes_all_sharing_underlying_and_expiry_and_tie_by_key():
    c = ref("C", "QQQ", "C", 669.0, 671.0, date(2026, 12, 3), at(2026, 12, 2, 15, 17))
    g = ExitAlert("generic", None, None, None, None, None)
    assert link_exit(g, [c, A, B]) == (["B", "C"], True)


def test_strikes_exit_link():
    x = ExitAlert("strikes", None, "C", 7410.0, 7425.0, None)
    assert link_exit(x, [A, B]) == (["A"], False)


def test_underlying_side_link_with_expiry_filter():
    c = ref("C", "QQQ", "C", 669.0, 671.0, date(2026, 12, 4), at(2026, 12, 3, 9, 40))
    x = ExitAlert("underlying_side", "QQQ", "C", None, None, None)
    assert link_exit(x, [A, B, c]) == (["B", "C"], False)
    x2 = ExitAlert("underlying_side", "QQQ", "C", None, None, "12/3")
    assert link_exit(x2, [A, B, c]) == (["B"], False)
