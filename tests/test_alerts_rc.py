from datetime import date, datetime
from zoneinfo import ZoneInfo

from desk.alerts_rc import EntryAlert, ExitAlert, OpenRef, link_exit, parse, resolve_expiry
from desk.books.calendar import is_session
from desk.books.screenshots import ScreenSpread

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
    # a past date inside the 30-day roll-back window: unresolvable (test_resolve_expiry_none_and_past_dated_raise)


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


def test_generic_exit_without_screenshot_is_unlinked():
    # R51: no latest-trade inference
    g = ExitAlert("generic", None, None, None, None, None)
    assert link_exit(g, [A, B]) == ([], False)
    assert link_exit(g, [A, B], named=[]) == ([], False)
    assert link_exit(g, []) == ([], False)


def test_generic_exit_links_to_screenshot_spreads():
    c = ref("C", "SPX", "C", 7380.0, 7400.0, date(2026, 12, 3), at(2026, 12, 3, 9, 40))
    d = ref("D", "SPX", "C", 7380.0, 7400.0, date(2026, 12, 4), at(2026, 12, 3, 9, 41))
    p = ref("P", "SPX", "P", 7400.0, 7380.0, date(2026, 12, 3), at(2026, 12, 3, 9, 42))
    g = ExitAlert("generic", None, None, None, None, None)
    named = [ScreenSpread("SPX", "C", 7380, 7400, None)]
    assert link_exit(g, [A, B, c, d, p], named=named) == (["C", "D"], True)
    # a visible expiry narrows it; a spread not open links nothing
    assert link_exit(g, [c, d], named=[ScreenSpread("SPX", "C", 7380, 7400, date(2026, 12, 4))]) == (
        ["D"], True)
    assert link_exit(g, [A, B], named=named) == ([], False)
    # SPXW in a screenshot is SPX
    assert link_exit(g, [c], named=[ScreenSpread("SPXW", "C", 7380, 7400, None)]) == (["C"], True)


def test_underlying_side_without_underlying_matches_any_underlying_of_that_right():
    p = ref("P", "SPX", "P", 6860.0, 6850.0, date(2026, 12, 2), at(2026, 12, 2, 10, 0))
    x = ExitAlert("underlying_side", None, "C", None, None, None)
    assert link_exit(x, [A, B, p]) == (["A", "B"], False)


def test_underlying_side_tomorrow_read_on_dec_3_matches_only_dec_4():
    c3 = ref("C3", "SPX", "C", 7380.0, 7400.0, date(2026, 12, 3), at(2026, 12, 3, 9, 40))
    c4 = ref("C4", "QQQ", "C", 669.0, 671.0, date(2026, 12, 4), at(2026, 12, 3, 9, 41))
    c4b = ref("C4b", "SPX", "C", 7390.0, 7410.0, date(2026, 12, 4), at(2026, 12, 3, 9, 42))
    x = ExitAlert("underlying_side", None, "C", None, None, "tomorrow")
    assert link_exit(x, [c3, c4, c4b], at(2026, 12, 3, 11, 0)) == (["C4", "C4b"], False)


def test_strikes_exit_link():
    x = ExitAlert("strikes", None, "C", 7410.0, 7425.0, None)
    assert link_exit(x, [A, B]) == (["A"], False)


def test_underlying_side_link_with_expiry_filter():
    c = ref("C", "QQQ", "C", 669.0, 671.0, date(2026, 12, 4), at(2026, 12, 3, 9, 40))
    x = ExitAlert("underlying_side", "QQQ", "C", None, None, None)
    assert link_exit(x, [A, B, c]) == (["B", "C"], False)
    x2 = ExitAlert("underlying_side", "QQQ", "C", None, None, "12/3")
    assert link_exit(x2, [A, B, c]) == (["B"], False)


# --- blind-check round 1 (synthetic strings in the channels' style) -----------------------
# Every string here is invented; none reproduces a channel message (checked by a number-masked
# similarity scan against the labelled days).

def _e(r):
    [e] = [a for a in r if isinstance(a, EntryAlert)]
    return (e.underlying, e.short, e.long, e.right, e.expiry_rule, e.credit)


def X(scope, und=None, right=None, short=None, long=None, rule=None):
    return ExitAlert(scope, und, right, short, long, rule)


def test_entry_symbol_before_sell():
    assert _e(parse("Pl note, IWM Sell 251C, Buy 253C, credit: collect $96 for 3/6 only")) == (
        "IWM", 251.0, 253.0, "C", "3/6", 0.96)
    # an index symbol written first beats the "strike > 2000 means SPX" default
    assert _e(parse("RUT Sell 2410P / Buy 2400P - collect $280 for today, size 1 only")) == (
        "RUT", 2410.0, 2400.0, "P", "today", 2.80)


def test_entry_single_stock_ticker_and_small_strikes():
    assert _e(parse("Earnings play: Sell NVDA 182.5P / Buy 177.5P, collect $140 for 5/15 (bullish view)")) == (
        "NVDA", 182.5, 177.5, "P", "5/15", 1.40)
    assert _e(parse("MSFT Sell 45C, Buy 47.5C, we collect $85 on each spread for 2/20")) == (
        "MSFT", 45.0, 47.5, "C", "2/20", 0.85)


def test_entry_lowercase_word_before_sell_is_not_a_ticker():
    assert _e(parse("size it small please - Sell 6890C then Buy 6900C, collect $410")) == (
        "SPX", 6890.0, 6900.0, "C", "today", 4.10)


def test_entry_collect_around():
    assert _e(parse("Bear call idea: Sell SPX 6880C / Buy 6890C, collect around $430 for 2/12 if filled")) == (
        "SPX", 6880.0, 6890.0, "C", "2/12", 4.30)


def test_entry_long_leg_without_right_and_decimal_credit():
    assert _e(parse("NDX Sell 25850p, then Buy 25825 (puts, for 3/3) to collect around $9.6")) == (
        "NDX", 25850.0, 25825.0, "P", "3/3", 9.60)


def test_entry_right_from_word_after_strikes():
    assert _e(parse("For a quick one Sell SPX 6950/ Buy 6960 calls, collect $455 premium, this is for 2/27")) == (
        "SPX", 6950.0, 6960.0, "C", "2/27", 4.55)


def test_entry_dated_expiry_with_year():
    assert _e(parse("QQQ Sell 541C n Buy 543C, expiry is for 2/6/26, we collect $97")) == (
        "QQQ", 541.0, 543.0, "C", "2/6", 0.97)


def test_exit_take_gains_on_strikes():
    assert parse("Pl take gains now on SPX 6950/6960 Bear calls left over") == [
        X("strikes", "SPX", "C", 6950.0, 6960.0)]
    # side not written: right stays unknown, strikes as written
    assert parse("SPX slipped under 6930 so take gains on 6925/6935 here") == [
        X("strikes", None, None, 6925.0, 6935.0)]
    assert parse("We are taking gains with 6640/6655 Ber calls right now") == [
        X("strikes", None, "C", 6640.0, 6655.0)]


def test_exit_strikes_target_before_verb_and_put_order_normalised():
    # bull puts: short is the higher strike whichever order they are written in
    assert parse("Up 20% so far on 6880/6895 Bull Puts so Pl trim 80% of them") == [
        X("strikes", None, "P", 6895.0, 6880.0)]
    assert parse("Bear calls 6995/7005 are 20% green; take gains") == [
        X("strikes", None, "C", 6995.0, 7005.0)]


def test_exit_side_written_before_strikes_and_two_pairs():
    assert parse("Both of today's SPX Bear calls 6810/6820 and 6815/6825 are near 70% - book gains on both") == [
        X("strikes", "SPX", "C", 6810.0, 6820.0), X("strikes", "SPX", "C", 6815.0, 6825.0)]


def test_exit_trim():
    assert parse("NDX Bull Puts up about 35%, trim 80% with them") == [
        X("underlying_side", "NDX", "P")]
    assert parse("Trim 70%") == [X("generic")]
    assert parse("Pl trim 80% here and hold the rest for later") == [X("generic")]


def test_exit_several_underlyings():
    assert parse("From Monday: SPX Bull Puts, plus RUT and IWM Bull Puts - take all gains on these") == [
        X("underlying_side", "SPX", "P"), X("underlying_side", "RUT", "P"),
        X("underlying_side", "IWM", "P")]
    assert parse("Anyone low on risk appetite can book gains on all SPX n QQQ Bear calls now") == [
        X("underlying_side", "SPX", "C"), X("underlying_side", "QQQ", "C")]
    assert parse("Bear calls of NDX and SPY left from the morning: take gains on them") == [
        X("underlying_side", "NDX", "C"), X("underlying_side", "SPY", "C")]


def test_exit_single_leg_and_plain_calls():
    assert parse("SPX 6750C is up 45% so trim 40% now") == [X("underlying_side", "SPX", "C")]
    assert parse("IWM calls have 15% now, take gains") == [X("underlying_side", "IWM", "C")]


def test_exit_stock_tickers():
    assert parse("AAPL ran up to 245 - take gains with the AAPL Bull Puts") == [
        X("underlying_side", "AAPL", "P")]
    assert parse("MSFT Puts and Bear calls both green, trim 60% on them") == [
        X("underlying_side", "MSFT", "P"), X("underlying_side", "MSFT", "C")]


def test_exit_underlying_side_expiry():
    assert parse("Over 40% on tomorrow's SPX Bull Puts so Pl trim 50%") == [
        X("underlying_side", "SPX", "P", rule="tomorrow")]
    assert parse("DIA dropping: take gains on today's Bear calls of DIA but hold Friday ones") == [
        X("underlying_side", "DIA", "C", rule="today")]
    # more than one expiry named: no filter
    assert parse("QQQ Bear calls of today and Friday are green, take gains") == [
        X("underlying_side", "QQQ", "C")]


def test_exit_of_non_credit_positions_is_ignored():
    assert parse("SPX Debit calls made $300 a contract, trim 80%") == []
    assert parse("The 6950 Iron Fly is worth $450 more now; trim 80%") == []
    assert parse("Anyone with NVDA shares can book gains here") == []
    assert parse("NQ and MNQ Long from last night: book gains") == []


def test_exit_not_now():
    assert parse("Stay alert and be ready to book gains on the SPX Bear calls") == []
    assert parse("Our target to book gains is 6900") == []
    assert parse("Nice move. Once these reach 90% we close it") == []
    assert parse("Note: the second lot will close at break even as price ran past the pin") == []


def test_exit_stops_at_new_entry_or_hold_talk():
    # R51: a side with no ticker is any underlying's side, not a generic exit
    assert parse("All Bear calls are 50% green, book gains, later we wait for a dip to enter SPX Bear calls") == [
        X("underlying_side", None, "C")]
    assert parse("Taking gains on bear calls of today, holding the Friday ones") == [
        X("underlying_side", None, "C", rule="today")]


def test_exit_roll_and_break_even_and_taking_gains():
    assert parse("Pl roll over the 6905/6915 Bear calls into next week") == [
        X("strikes", None, "C", 6905.0, 6915.0)]
    assert parse("If you want out, you can close at break even") == [X("generic")]
    assert parse("taking gains here at about 45%") == [X("generic")]
    assert parse("No assignment wanted? XLE calls are flat, close them") == [
        X("underlying_side", "XLE", "C")]


def test_exit_target_in_earlier_sentence():
    assert parse("35% up on 6990/7000. If you have only 1, hold to expiry. if more, trim 80%") == [
        X("strikes", None, None, 6990.0, 7000.0)]


def test_exit_recap_of_past_booking_is_not_exit():
    assert parse("QQQ Bear calls green now, we missed booking gains at the open") == []
    assert parse("We held Friday's for a reason after taking gains on today's Bear calls.") == []


def test_exit_bare_side_takes_the_one_ticker_named():
    assert parse("AMZN fell hard. Book gains on all the Bear calls") == [
        X("underlying_side", "AMZN", "C")]
    assert parse("IWM: Friday's Bear calls, take gains; today's Bear calls, trim 80%") == [
        X("underlying_side", "IWM", "C", rule="friday"),
        X("underlying_side", "IWM", "C", rule="today")]
    # no ticker in the sentence: the side of any underlying (R51)
    assert parse("Book gains on the Bear calls of today") == [
        X("underlying_side", None, "C", rule="today")]


def test_exit_credit_side_beside_debit_still_exits():
    assert parse("Debit Puts and all Bear calls are green, take gains") == [X("underlying_side", None, "C")]


def test_strikes_exit_without_side_links_either_order():
    p = ref("P", "SPX", "P", 6860.0, 6850.0, date(2026, 12, 2), at(2026, 12, 2, 10, 0))
    x = ExitAlert("strikes", None, None, 6850.0, 6860.0, None)
    assert link_exit(x, [p, A]) == (["P"], False)
    # with a side the order is exact
    assert link_exit(ExitAlert("strikes", None, "P", 6850.0, 6860.0, None), [p]) == ([], False)


def test_exit_close_percent_and_target_in_later_sentence():
    assert parse("Close 60% of the NDX Bear calls here") == [X("underlying_side", "NDX", "C")]
    assert parse("T1 and T2 hit on IWM, Close remaining 30%. Nearly 85% on IWM Bull Puts 231/229") == [
        X("strikes", "IWM", "P", 231.0, 229.0)]


def test_exit_target_level_is_not_now():
    assert parse("Still holding, 6980 is target where we can trim 80% n hold 20%") == []


def test_exit_side_guess_ignores_put_as_verb_and_lottos():
    assert parse("SPX at 6900, when 6900/6910 shows gains, pl book the gains or put a limit at $500") == [
        X("strikes", None, None, 6900.0, 6910.0)]
    assert parse("Trim 50% on NVDA Lotto") == []


def test_exit_bare_side_not_added_when_strikes_named():
    assert parse("Booking gains on SPX 6900/6910 Bear calls, taking 20% on the Bear calls") == [
        X("strikes", "SPX", "C", 6900.0, 6910.0)]


def test_exit_scope_stops_at_future_talk():
    assert parse("Take all gains on IWM Bear calls, in a few minutes SPX Bear calls will pay too") == [
        X("underlying_side", "IWM", "C")]


def test_exit_reader_condition_and_sentence_initial_will_still_exit():
    assert parse("$90 on 6905/6895 Bull Puts, if anyone wants less risk can take gains on the SPX Bull Puts") == [
        X("strikes", None, "P", 6905.0, 6895.0), X("underlying_side", "SPX", "P")]
    assert parse("Will take loss on the NDX Bear calls, it keeps going up") == [
        X("underlying_side", "NDX", "C")]
    assert parse("If SPX breaks 6950 take gains") == []


def test_exit_side_expiry_written_bare_after_side():
    assert parse("Profit is there on SPX bear calls 12/11 - pl take gains") == [
        X("underlying_side", "SPX", "C", rule="12/11")]


# --- fix round 1 ----------------------------------------------------------------------------

def test_entry_unknown_caps_prefix_never_overrides_spx_default():
    for head in ("ALERT", "NEW", "NOTE", "HIGH RISK", "LOW RISK", "DONT MISS"):
        [e] = parse(f"{head} Sell 6905P / Buy 6895P - collect $310, expiring today")
        assert e.underlying == "SPX", head


def test_entry_unknown_caps_prefix_with_small_strikes_is_no_entry():
    for head in ("NEVER", "FAQ", "WOW", "USA", "HIGH RISK", "DONT MISS"):
        assert parse(f"{head} Sell 52C / Buy 57C - collect $115, expiring today") == [], head


def test_entry_real_stock_prefix_still_read():
    assert _e(parse("CRM Sell 230P / Buy 225P (puts, earnings next week) - collect $140 for 3/20")) == (
        "CRM", 230.0, 225.0, "P", "3/20", 1.40)


def test_entry_flags_written_before_sell():
    [e] = parse("HIGH RISK Sell 6905P / Buy 6895P - collect $310, expiring today")
    assert "high_risk" in e.flags
    [e] = parse("DONT MISS - Sell 6920C n Buy 6930C for today, collect $260")
    assert "dont_miss" in e.flags
    [e] = parse("Low-risk one: Sell QQQ 590P n Buy 588P, collect $60")
    assert "low_risk" in e.flags


def test_entry_symbol_glued_to_strike_and_ndxp_alias():
    assert _e(parse("Sell QQQ590C / Buy 592C, we want to collect $66 on it")) == (
        "QQQ", 590.0, 592.0, "C", "today", 0.66)
    assert _e(parse("NDXP Sell 25400P / Buy 25375P, small credit, collect $7.5 by today")) == (
        "NDX", 25400.0, 25375.0, "P", "today", 7.50)


def test_exit_generic_false_positives():
    assert parse("Trim 50% is a good rule of thumb for beginners") == []
    assert parse("Roll over to Q1 2027 planning call") == []
    assert parse("Close 100% of the gap today, SPX 6900/6910 zone") == []
    assert parse("We'll take gains on SPX Bear calls tomorrow") == []
    assert parse("We’ll book gains on the QQQ Bull Puts later") == []


def test_exit_close_percent_and_roll_with_objects():
    assert parse("AAPL calls doubled: close another 10% and hold the rest") == [
        X("underlying_side", "AAPL", "C")]
    assert parse("Pl roll over SPY and QQQ Bear calls to next week") == [
        X("underlying_side", "SPY", "C"), X("underlying_side", "QQQ", "C")]


def _slowest(text, runs=3):
    import time
    worst = 0.0
    for _ in range(runs):
        t0 = time.perf_counter()
        parse(text)
        worst = max(worst, time.perf_counter() - t0)
    return worst


def test_parse_reads_at_most_4000_chars():
    tail = " Sell SPX 6905P / Buy 6895P - collect $310, expiring today"
    assert parse("x" * 4000 + tail) == []
    assert len(parse("x" * (3999 - len(tail)) + tail)) == 1


def test_parse_time_bounded_on_adversarial_input():
    # the bar is 50 ms on any 4,000-char input; the assertion is generous for slow CI machines
    cases = [
        "probe: take gains " + "/".join(["SPX"] * 1000),                       # ticker lists, no side
        "probe: trim 80% on " + " and ".join(["SPX", "NDX"] * 450),
        "perf probe, ticker soup then book gains: " + ", ".join(["QQQ", "spy", "AAPL"] * 300),
        "Take gains on SPX 6900/6910 Bear calls and QQQ Bull Puts of today, trim 80% " * 60,
        "Take gains. " * 400,
        "take gains, " * 400,
        "pl trim 80% of SPX 6600C and QQQ 590P; " * 110,
        "ABC so take gains on bear calls left, " * 110,
        "6900/6910 x " * 400 + "the bear calls, take gains",
        "pair idea: Sell SPX 6900C then Buy 6910C, take in $300 | " * 90,
        "x" * 100000,                                                   # beyond the cap
    ]
    for text in cases:
        assert _slowest(text) < 0.25, text[:30]



# --- fix round 2 ----------------------------------------------------------------------------

def test_be_and_an_are_words_outside_the_sell_prefix():
    assert parse("Everyone BE alert now; book gains on all Bear calls") == [X("underlying_side", None, "C")]
    assert parse("Tape is fast, so BE quick and take gains on the Bear calls") == [X("underlying_side", None, "C")]
    # directly before "Sell" they are still tickers
    assert _e(parse("Energy name: BE Sell 31P / Buy 29P, small credit near $55 (collect $55), for 6/19")) == (
        "BE", 31.0, 29.0, "P", "6/19", 0.55)


def test_close_percent_objects_widened():
    for t in ("Close 40% here please", "Close 40% at market right away", "Close 40% of contracts now",
              "Close 40% of your contracts today", "Close 40% of each one", "Close 40% of NDX",
              "Close 40% of NDX. Rest stays", "Close 40% of the NDX positions"):
        assert parse(t) == [X("generic")], t
    assert parse("Close 40% of the NDX put spread now") == [X("underlying_side", "NDX", "P")]


def test_roll_over_objects_widened():
    assert parse("Roll over the NDX positions into Thursday") == [X("generic")]
    assert parse("Roll over to the Monday expiry the QQQ Bear calls") == [X("underlying_side", "QQQ", "C")]
    assert parse("Pl roll over all of them") == [X("generic")]


def test_close_roll_chatter_still_not_exits():
    assert parse("Close 100% of the gap is likely, NDX 25000/25100 area") == []
    assert parse("Roll over to H2 2027 budget review call") == []


def test_common_caps_words_are_not_tickers():
    assert parse("NICE drop there, book gains on all Bear calls") == [X("underlying_side", None, "C")]
    assert parse("GREAT run. Take gains on the Bull Puts") == [X("underlying_side", None, "P")]
    for head in ("HEY", "OPEN", "PLAY", "IDEA", "QUICK"):
        assert parse(f"{head} Sell 53P / Buy 48P - collect $95, expiring today") == [], head
    assert parse("WATCH CALLS here, take gains on the PUTS") == [X("generic")]


# --- final review fixes (synthetic strings) -------------------------------------------------

def test_expiry_exp_and_expiring_synonyms_of_for():
    assert _e(parse("Sell SPX 6900C / Buy 6910C, collect $300, exp 12/11")) == (
        "SPX", 6900.0, 6910.0, "C", "12/11", 3.00)
    assert _e(parse("Sell SPX 6900C / Buy 6910C, collect $300, expiring Friday")) == (
        "SPX", 6900.0, 6910.0, "C", "friday", 3.00)
    assert _e(parse("Sell SPX 6900C / Buy 6910C, collect $300, expires tmrw")) == (
        "SPX", 6900.0, 6910.0, "C", "tomorrow", 3.00)


def test_expiry_month_name_and_dte():
    assert _e(parse("Sell SPX 6900C / Buy 6910C for Dec 11, collect $300"))[4] == "12/11"
    assert _e(parse("Sell SPX 6900C / Buy 6910C for December 4th, collect $300"))[4] == "12/4"
    assert _e(parse("Sell SPX 6900C / Buy 6910C for 0DTE, collect $300"))[4] == "today"
    assert _e(parse("Sell SPX 6900C / Buy 6910C, collect $300, 1DTE"))[4] == "tomorrow"
    assert _e(parse("SPX 0 DTE: Sell 6900C / Buy 6910C, collect $300"))[4] == "today"


def test_expiry_token_not_understood_is_none():
    assert _e(parse("Sell SPX 6900C / Buy 6910C for next friday, collect $300"))[4] is None
    assert _e(parse("Sell SPX 6900C / Buy 6910C, collect $300, next week expiry"))[4] is None
    assert _e(parse("Sell SPX 6900C / Buy 6910C, collect $300, 2DTE"))[4] is None
    assert _e(parse("Sell SPX 6900C / Buy 6910C, collect $300 Tomorrow"))[4] is None
    # an expiry hint on the line before the entry is not silently "today"
    assert _e(parse("Friday expiry one\nSell SPX 6900C / Buy 6910C, collect $300"))[4] is None


def test_expiry_no_token_is_today():
    assert _e(parse("Sell SPX 6900C / Buy 6910C, collect $300"))[4] == "today"
    # credit phrases and modal "may" are not expiry hints
    assert _e(parse("Sell SPX 6900C / Buy 6910C for $3 credit, you may size small"))[4] == "today"
    assert _e(parse("Sell SPX 6900C / Buy 6910C for a credit of $300"))[4] == "today"


def test_resolve_expiry_none_and_past_dated_raise():
    import pytest
    with pytest.raises(ValueError):
        resolve_expiry(None, at(2026, 12, 2, 10, 0), is_session)
    with pytest.raises(ValueError):            # past date inside the roll-back window
        resolve_expiry("12/1", at(2026, 12, 10, 10, 0), is_session)
    with pytest.raises(ValueError):            # same day, after the close
        resolve_expiry("12/2", at(2026, 12, 2, 16, 30), is_session)
    assert resolve_expiry("12/2", at(2026, 12, 2, 15, 0), is_session) == date(2026, 12, 2)


def test_resolve_alert_expiry_uses_posted_and_rejects_expired_at_receipt():
    import pytest
    from desk.alerts_rc import resolve_alert_expiry
    wed_1559, thu_0931 = at(2026, 12, 2, 15, 59), at(2026, 12, 3, 9, 31)
    with pytest.raises(ValueError):
        resolve_alert_expiry("today", wed_1559, thu_0931, is_session)
    with pytest.raises(ValueError):            # read after that day's close
        resolve_alert_expiry("today", wed_1559, at(2026, 12, 2, 16, 1), is_session)
    assert resolve_alert_expiry("friday", wed_1559, thu_0931, is_session) == date(2026, 12, 4)
    # posted after the close: "today" is the next session even when read the next morning
    assert resolve_alert_expiry("today", at(2026, 12, 2, 16, 30), thu_0931, is_session) == date(2026, 12, 3)
    with pytest.raises(ValueError):
        resolve_alert_expiry(None, wed_1559, wed_1559, is_session)


def test_credit_plausibility():
    [e] = parse("Sell SPX 6900C / Buy 6910C, collect $5")
    assert e.credit is None and "credit_implausible" in e.flags
    [e] = parse("Sell SPX 6900C / Buy 6915C, collect $6200")
    assert e.credit is None and "credit_implausible" in e.flags
    [e] = parse("Sell SPX 6900C / Buy 6905C, collect $55")
    assert e.credit == 0.55 and "credit_implausible" not in e.flags
    [e] = parse("Sell SPX 6900C / Buy 6905C, collect $5.10")        # at or above the width
    assert e.credit is None


def test_am_settlement_flag_only_when_written():
    [e] = parse("Sell SPX 6900C / Buy 6910C for 12/18 monthly, collect $300")
    assert "am_settled" in e.flags
    [e] = parse("SPX AM Sell 6900C / Buy 6910C for 12/18, collect $300")
    assert "am_settled" in e.flags
    [e] = parse("Posted 10:15 AM: Sell SPX 6900C / Buy 6910C for 12/18, collect $300")
    assert "am_settled" not in e.flags
    [e] = parse("Sell SPX 6900C / Buy 6910C for 12/18, collect $300")
    assert "am_settled" not in e.flags


def test_large_strikes_without_symbol_are_spx_only_in_spx_range():
    assert _e(parse("Sell 6900C / Buy 6910C, collect $300"))[0] == "SPX"
    assert parse("Sell 25850P / Buy 25825P, collect $900") == []          # NDX-sized
    assert parse("Sell 2410P / Buy 2400P, collect $280") == []            # RUT-sized
    assert _e(parse("RUT Sell 2410P / Buy 2400P, collect $280"))[0] == "RUT"


def test_close_percent_of_stop_word_is_not_an_exit():
    assert parse("Close 30% of ME") == []
    assert parse("Close 30% of NDX") == [X("generic")]


# --- blind-check patterns (Ruling R34: A, B-narrow, D, E; not C) ----------------------------

def test_pattern_a_ticker_and_side_before_sell():
    assert _e(parse("SPX Bear calls: Sell 7400C / Buy 7410C, collect $300")) == (
        "SPX", 7400.0, 7410.0, "C", "today", 3.00)
    assert _e(parse("QQQ bull puts - Sell 590P / Buy 588P, collect $60")) == (
        "QQQ", 590.0, 588.0, "P", "today", 0.60)
    # a known ticker beats the "large strikes mean SPX" rule
    assert _e(parse("RUT Bull Puts Sell 2410P / Buy 2400P collect $280"))[0] == "RUT"
    # the side words give the right when the strikes carry no C/P
    assert _e(parse("SPX Bear calls: Sell 7400 / Buy 7410, collect $300"))[3] == "C"


def test_pattern_a_headline_caps_cannot_hijack():
    assert parse("NEW Bear calls: Sell 590C / Buy 592C, collect $60") == []
    assert _e(parse("GREAT Bear calls: Sell 6900C / Buy 6910C, collect $300"))[0] == "SPX"
    assert _e(parse("HIGH RISK Bull puts Sell 6900P / Buy 6890P, collect $300"))[0] == "SPX"


def test_r36_verbless_strike_mentions_are_never_entries():
    for t in ("We have SPX 6900/6910 bear calls from yesterday, credit 3.00",
              "Recap: SPX 7410/7425 bear calls, credit 3.00, now 0.40",
              "Watching SPX 7410/7425 bear calls for 3.00 credit"):
        assert not [x for x in parse(t) if isinstance(x, EntryAlert)], t
    r = parse("Still in SPX 6900/6910 bear calls. Sell SPX 7000C / Buy 7010C collect $300")
    assert [(e.short, e.long) for e in r if isinstance(e, EntryAlert)] == [(7000.0, 7010.0)]


def test_r36_former_template_inputs_time_bounded():
    for text in ("credit 3 " + "B 1/2C " * 600, "SPX 1/2C " * 440 + "green credit 3"):
        assert _slowest(text) < 0.05, text[:20]


def test_r38_took_only_in_strikes_scope():
    assert parse("took gains on SPX 7410/7425 bear calls") == [X("strikes", "SPX", "C", 7410.0, 7425.0)]
    assert parse("We took gains yesterday, nice") == []


def test_pattern_d_close_with_ticker_and_side_before_pair():
    assert parse("Close SPX bear calls 7410/7425") == [X("strikes", "SPX", "C", 7410.0, 7425.0)]
    assert parse("Closing bull puts 6790/6800 now") == [X("strikes", None, "P", 6800.0, 6790.0)]
    assert parse("Close the SPX 7410/7425 here") == [X("strikes", "SPX", None, 7410.0, 7425.0)]


def test_pattern_e_doubled_letters_in_gains_and_profits():
    assert parse("Take gainns on SPX Bear calls") == [X("underlying_side", "SPX", "C")]
    assert parse("Book proffits on the QQQ Bull Puts") == [X("underlying_side", "QQQ", "P")]
    assert parse("take profiits now") == [X("generic")]


def test_new_patterns_time_bounded():
    cases = [
        "SPX Bear calls: " * 250 + "Sell 7400C / Buy 7410C, collect $300",
        "Close SPX bear calls " * 190 + "7410/7425",
        "gaiiiiiiiins " * 300 + "take gaiiiiiiins",
        "for next " * 400 + "Sell SPX 6900C / Buy 6910C",
        "Sell SPX 6900C / Buy 6910C " + "exp exp exp for for " * 190,
    ]
    for text in cases:
        assert _slowest(text) < 0.25, text[:30]



# --- seed-9 patterns A-F, H guard (task X2; synthetic strings) -------------------------------

def test_x2_a_pct_on_strikes_widened():
    assert parse("book remaining 50% on 7410/7425") == [X("strikes", None, None, 7410.0, 7425.0)]
    assert parse("rest 50% on 7410/7425 now") == [X("strikes", None, None, 7410.0, 7425.0)]
    assert parse("70%+ on 7410/7425") == [X("strikes", None, None, 7410.0, 7425.0)]
    assert parse("80% on bear calls 7410/7425") == [X("strikes", None, "C", 7410.0, 7425.0)]
    assert parse("80% on SPX bull puts 7285/7300") == [X("strikes", "SPX", "P", 7300.0, 7285.0)]
    assert parse("80% on 7410/7425") == [X("strikes", None, None, 7410.0, 7425.0)]
    # the existing form is unchanged, including the instruction to holders
    assert parse("40% on 7410/7425 Bear calls for those who are holding") == [
        X("strikes", None, "C", 7410.0, 7425.0)]
    assert parse("80% on 7410/7425, hold the rest") == [X("strikes", None, None, 7410.0, 7425.0)]


def test_x2_a_status_and_recap_lines_are_not_exits():
    for t in ("now at 60% on SPX bear calls, holding",
              "now at 60% on 7410/7425 bear calls, holding",
              "we were up 40% on 7410/7425 yesterday",
              "up 40% on 7410/7425 bear calls",
              "60% on 7410/7425, still holding",
              "Recap: 80% on 7410/7425 bear calls",
              "We booked 70%+ on 7410/7425 earlier"):
        assert parse(t) == [], t


def test_x2_b_stop_loss_wording_is_an_exit():
    assert parse("take stop loss on SPX bear calls") == [X("underlying_side", "SPX", "C")]
    assert parse("SL hit on 7410/7425") == [X("strikes", None, None, 7410.0, 7425.0)]
    assert parse("stop out SPX bull puts") == [X("underlying_side", "SPX", "P")]
    assert parse("Stop loss hit on the NDX bear calls") == [X("underlying_side", "NDX", "C")]


def test_x2_b_stop_levels_and_conditions_are_not_exits():
    for t in ("stop loss at 7450 if it breaks", "SL is 7450", "take stop loss at 7450",
              "take stop loss if it breaks 7450", "we will stop out if 7450 breaks",
              "If 7450 breaks, take stop loss on SPX bear calls",
              "SL hit yesterday on SPX bear calls, today is new"):
        assert parse(t) == [], t


def test_x2_c_trim_without_percentage():
    assert parse("trim 2 out of 3 on 7410/7425") == [X("strikes", None, None, 7410.0, 7425.0)]
    assert parse("trim 1 of 2 contracts SPX bear calls") == [X("underlying_side", "SPX", "C")]
    assert parse("Trim the SPX bear calls now") == [X("underlying_side", "SPX", "C")]
    for t in ("Trim", "Trim now", "Pl trim here"):
        assert parse(t) == [X("generic")], t


def test_x2_c_trim_without_target_or_negated_is_not_an_exit():
    for t in ("trim 2 of 3 here please now", "Trim is good when it runs", "No trim", "Don't trim",
              "Trim?", "we can trim later once it gets to the target", "trim is a good idea on SPX bear calls",
              "Trim 50% is a good rule of thumb for beginners"):
        assert parse(t) == [], t


def test_x2_d_hyphen_pairs_in_exits():
    assert parse("Close 7410-7425 bear calls") == [X("strikes", None, "C", 7410.0, 7425.0)]
    assert parse("Close bear calls 7410-7425") == [X("strikes", None, "C", 7410.0, 7425.0)]
    assert parse("take gains on SPX 7410-7425C") == [X("strikes", "SPX", "C", 7410.0, 7425.0)]
    assert parse("80% on 7410-7425 bear calls") == [X("strikes", None, "C", 7410.0, 7425.0)]
    assert parse("took gains on SPX 7410-7425 bear calls") == [X("strikes", "SPX", "C", 7410.0, 7425.0)]


def test_x2_d_hyphen_ranges_are_not_pairs():
    for t in ("7410-7425 range take gains", "between 7400-7450 today take gains"):
        assert [x for x in parse(t) if x.scope == "strikes"] == [], t
    for t in ("close 7400-7450 range", "80% on 7410-7425", "Close 7410-9425 bear calls",
              "took gains on 7410-9425 bear calls", "Close 10-12 calls"):
        assert parse(t) == [], t


def test_x2_d_hyphen_pairs_in_entries():
    assert _e(parse("Sell SPX 7410-7425C collect $300")) == ("SPX", 7410.0, 7425.0, "C", "today", 3.00)
    assert _e(parse("Sell 7410-7425 bear calls, collect $300 for Friday")) == (
        "SPX", 7410.0, 7425.0, "C", "friday", 3.00)
    assert _e(parse("Sell SPX 7300-7285P collect $300")) == ("SPX", 7300.0, 7285.0, "P", "today", 3.00)
    # one verb and a pair: only with a credit, and a hyphen only between same-sized strikes
    for t in ("Sell SPX 7410-7425C", "Sell 7400-7450 range collect $300", "Sell SPX 7410-9425C collect $300"):
        assert parse(t) == [], t


def test_x2_e_contract_count_is_not_a_credit_range():
    [e] = parse("Sell SPX 7410C / Buy 7415C collect $55 - 2 contracts")
    assert e.credit == 0.55 and "credit_implausible" not in e.flags
    [e] = parse("Sell SPX 7410C / Buy 7415C credit 0.55 - 5 cons")
    assert e.credit == 0.55
    [e] = parse("Sell SPX 7410C / Buy 7415C collect 0.55 - 5 cons")
    assert e.credit == 0.55
    # a real range still reads as one
    assert parse("Sell SPX 7420C n Buy 7435C n collect $6.20-6.10")[0].credit == 6.10


def test_x2_f_stop_listed_real_ticker_after_sell():
    assert _e(parse("Sell ON 50C / Buy 52C collect $60")) == ("ON", 50.0, 52.0, "C", "today", 0.60)
    assert _e(parse("Sell IT 300P / Buy IT 295P, for 1/16")) == ("IT", 300.0, 295.0, "P", "1/16", None)
    for t in ("Sell ON 50C / Buy 52C",                     # no credit, no ticker on the buy leg
              "Sell ON 50C / Buy QQQ 52C collect $60",     # tickers differ
              "Sell ALL 200P / Buy ON 198P collect $90",
              "ON Sell 50C / Buy 52C collect $60",         # before "Sell" it is still a word
              "Sell on 50C / Buy 52C collect $60"):
        assert parse(t) == [], t
    # never in exits
    assert parse("Close 30% of ON") == []
    assert parse("Take gains on ALL bear calls") == [X("underlying_side", None, "C")]


def test_x2_h_futures_root_is_unsupported_never_spx():
    from desk.books.schwab import SUPPORTED_UNDERLYINGS
    for t, root in (("ES Sell 7410C / Buy 7425C collect $300", "ES"),
                    ("/ES Sell 7410C / Buy 7425C collect $300", "ES"),
                    ("Sell /ES 7410C / Buy 7425C collect $300", "ES"),
                    ("NQ: Sell 7410C / Buy 7425C collect $300", "NQ"),
                    ("Sell NQ 21000C / Buy 21025C collect $300", "NQ"),
                    ("/NQ Sell 21000C / Buy 21025C collect $300", "NQ"),
                    ("RTY Sell 2410P / Buy 2400P collect $280", "RTY"),
                    ("ES Sell SPX 7410C / Buy 7425C collect $300", "ES")):
        [e] = parse(t)
        assert e.underlying == root and e.underlying not in SUPPORTED_UNDERLYINGS, t
    # an SPX entry that only mentions a future elsewhere on the line stays SPX
    assert _e(parse("SPX vs ES today: Sell SPX 7410C / Buy 7425C collect $300"))[0] == "SPX"
    assert _e(parse("ES is weak\nSell 7410C / Buy 7425C collect $300"))[0] == "SPX"
    assert _e(parse("NQ outlook: Sell AAPL 200C / Buy 205C collect $100"))[0] == "AAPL"


def test_x2_new_patterns_time_bounded():
    # the bar is 50 ms on any 4,000-char input; the assertion is generous for slow CI machines
    cases = [
        "book remaining 70%+ on the SPX bear calls " * 100 + "7410/7425",
        "80% on " * 570 + "7410/7425",
        "80% on 7410/7425 bear calls, " * 140,
        "now at 60% on 7410/7425 holding who are you " * 90,
        "take stop loss " * 260, "SL hit " * 570, "stop out stop out SPX " * 180,
        "stop loss at 7450 if " * 190, "hit the stop " * 300,
        "trim 2 out of 3 " * 250, "trim 1 of " * 400 + "2", "trim " * 800,
        "7410-7425 " * 400 + "bear calls", "7410-7425C " * 360, "Close 7410-" * 360,
        "Close bear calls 7410-" * 180, "took gains on SPX bear calls 7410-" * 110,
        "between 7400-7450 today " * 160, "Sell SPX 7410-7425C collect $300 " * 120, "Sell 7410-" * 400,
        "Sell SPX 7410C / Buy 7415C collect $55 - 2 contracts " * 75, "credit 0.55 - 5 cons " * 190,
        "collect $55 - " * 280, "Sell ON 50C / Buy ON 52C " * 160, "Sell ON " * 500,
        "/ES /NQ RTY ES NQ " * 220 + "Sell 7410C / Buy 7425C collect $300",
        "ES Sell 7410C / Buy 7425C collect $300 " * 100, "NQ: Sell /ES " * 300 + "7410C",
        "don't stop out " * 260, "Trim coming soon " * 230, "80% on 7410/7425? " * 220,
        "if 80% on 7410/7425 would " * 150, "Don't sell 7410/7425C credit 3 " * 125,
        "Sell SPX 7410C / Buy ES 7425C collect $300 " * 90, "es Sell " * 500,
        "SL hit? " * 500, "bear calls 1030-1100 ET " * 160, "took profits on SPX 7410/7425 yesterday " * 95,
    ]
    parse(cases[0])                                     # one-time warm-up (regex compile caches)
    for text in cases:
        assert _slowest(text) < 0.05, text[:30]



# --- X2 fix round 1 (synthetic strings) ------------------------------------------------------

def test_x2f_stop_loss_negated_is_not_an_exit():
    for t in ("don't stop out SPX bull puts", "not stopping out SPX bull puts",
              "we never stop out SPX bull puts", "don't take loss on SPX bear calls"):
        assert parse(t) == [], t


def test_x2f_bare_trim_only_with_now_here_it_them_please():
    for t in ("Trim coming soon", "Trim soon", "Trim later", "Trim tomorrow", "Trim maybe", "trim the fat",
              "Trim coming soon on SPX bear calls", "trim 50% later"):
        assert parse(t) == [], t
    for t in ("Trim", "Trim now", "Trim here", "Trim it", "Trim them please"):
        assert parse(t) == [X("generic")], t


def test_x2f_pct_on_strikes_conditions_and_status():
    for t in ("80% on 7410/7425 is the target", "target 80% on 7410/7425", "aim for 80% on 7410/7425",
              "if we get 80% on 7410/7425 close", "80% on 7410/7425 would be nice", "80% on 7410/7425?",
              "hit 80% on 7410/7425", "reached 80% on 7410/7425", "80% on 7410/7425 so far",
              "80% on 7410/7425 already", "book remaining 50% on 7410/7425 if it hits 7400",
              "50% on 7410/7425 bear calls if it hits"):
        assert parse(t) == [], t
    assert parse("80% on 7410/7425") == [X("strikes", None, None, 7410.0, 7425.0)]
    assert parse("book remaining 50% on 7410/7425") == [X("strikes", None, None, 7410.0, 7425.0)]


def test_x2f_entry_guards():
    for t in ("Don't sell 7410/7425C here, credit 3 too low",
              "Never sell 7410/7425 bear calls for credit 3",
              "we would sell 7410/7425C if it breaks, credit 3.00",
              "we sell SPX 7410/7425 bear calls when it breaks, credit 3",
              "Last week we said sell 7410/7425C collect $300 and it worked",
              "yesterday we sell SPX 7410/7425 bear calls credit 3",
              "Sell 7410/7425C\nRecap from Monday: collect $300",
              "Sell SPX 7410/7425C collect $5",                    # credit below 0.10: implausible
              # the same guards on the two-leg form
              "Don't sell SPX 7410C / Buy 7425C, collect $300",
              "We'd sell SPX 7410C / Buy 7425C if it breaks 7400, collect $300",
              "Yesterday: Sell SPX 7410C / Buy 7425C collect $300"):
        assert not [x for x in parse(t) if isinstance(x, EntryAlert)], t
    assert _e(parse("Sell 7410/7425C collect $300")) == ("SPX", 7410.0, 7425.0, "C", "today", 3.00)
    # a condition in a later sentence does not void the entry
    assert _e(parse("Sell SPX 7410C / Buy 7425C collect $300. If it fills, great"))[0] == "SPX"


def test_x2f_futures_root_on_buy_leg_and_lowercase_prefix():
    for t, root in (("Sell SPX 7410C / Buy ES 7425C collect $300", "ES"),
                    ("Sell 7410C / Buy /ES 7425C collect $300", "ES"),
                    ("es Sell 7410C / Buy 7425C collect $300", "ES")):
        assert [e.underlying for e in parse(t) if isinstance(e, EntryAlert)] == [root], t


def test_x2f_sl_tp_are_not_tickers():
    r = parse("my SL hit on bear calls, I'm out")
    assert all(getattr(x, "underlying", None) not in ("SL", "TP") for x in r), r
    assert all(getattr(x, "underlying", None) != "TP" for x in parse("TP hit, take gains on bear calls"))


def test_x2f_questions_never_trigger():
    for t in ("SL hit?", "did SL hit on SPX bear calls?", "should I trim 2 of 3 on 7410/7425?",
              "should I trim 50% on 7410/7425?", "Take gains now?",
              "Sell SPX 7410C / Buy 7425C collect $300?"):
        assert parse(t) == [], t
    # a question in another sentence does not void the instruction
    assert parse("Nice move right? Take gains on SPX bear calls") == [X("underlying_side", "SPX", "C")]


def test_x2f_hyphen_times_are_not_pairs():
    for t in ("take gains on bear calls 1030-1100 ET", "take gains on bear calls 1030-1100 am",
              "Close bear calls 1030-1100 pm", "trim 80% on bear calls 1030-1100"):
        assert [x for x in parse(t) if x.scope == "strikes"] == [], t
    assert parse("Close 7410-7425 bear calls") == [X("strikes", None, "C", 7410.0, 7425.0)]
    assert parse("Close SPX 1030-1100C") == [X("strikes", "SPX", "C", 1030.0, 1100.0)]


def test_x2f_took_with_past_time_is_a_recap():
    assert parse("took profits on SPX 7410/7425 bear calls yesterday") == []
    assert parse("took gains on SPX 7410/7425 bear calls") == [X("strikes", "SPX", "C", 7410.0, 7425.0)]


# --- X2 fix round 2 (synthetic strings) ------------------------------------------------------

def test_x2r2_negation_within_four_words():
    for t in ("no need to stop out SPX bull puts", "not going to stop out SPX bull puts",
              "don't wanna take loss on SPX bear calls", "I wouldn't trim SPX bear calls",
              "Don't ever stop out SPX bull puts", "we really shouldn't book gains on SPX bear calls yet",
              "can't close 7410/7425 bear calls", "no need to sell SPX 7410C / Buy 7425C collect $300",
              "not going to Sell 7410/7425C collect $300"):
        assert parse(t) == [], t


def test_x2r2_later_words_on_every_exit_path():
    for t in ("trim 50% on 7410/7425 maybe tomorrow", "trim 50% on 7410/7425 soon", "50% on 7410/7425 later",
              "80% on 7410/7425 tomorrow", "take gains on SPX bear calls next week",
              "Close 7410/7425 bear calls soon", "stop out SPX bull puts maybe", "80% on 7410/7425 coming"):
        assert parse(t) == [], t
    assert parse("Trim 80% here and hold the rest for later") == [X("generic")]
    assert parse("Take gains now on SPX bear calls, more tomorrow") == [X("underlying_side", "SPX", "C")]


def test_x2r2_conditions_after_the_verb():
    for t in ("take gains on SPX bear calls if it hits 7400", "Close 7410/7425 bear calls once it drops",
              "stop out SPX bull puts when it breaks 7300", "book gains on SPX bear calls after the open",
              "trim 50% on 7410/7425 until it pins"):
        assert parse(t) == [], t
    for t in ("take gains on SPX bear calls if filled", "Close 7410/7425 bear calls when you can",
              "take gains on SPX bear calls if you want", "take gains on SPX bear calls, u can"):
        assert parse(t) != [], t


def test_x2r2_questions_without_question_mark():
    for t in ("should we take gains on SPX bear calls", "do we stop out SPX bull puts",
              "is it time to trim 50% on 7410/7425", "should I sell SPX 7410C / Buy 7425C collect $300",
              "can we close 7410/7425 bear calls", "would 80% on 7410/7425 be enough",
              "will we book gains on SPX bear calls"):
        assert parse(t) == [], t
    # a question in an earlier sentence does not void the instruction
    assert parse("Should we wait. No. Take gains on SPX bear calls") == [X("underlying_side", "SPX", "C")]


def test_x2r2_entry_order_exemptions():
    assert _e(parse("Sell SPX 7410C / Buy 7425C collect $300 when you can")) == (
        "SPX", 7410.0, 7425.0, "C", "today", 3.00)
    assert _e(parse("Sell 7410P / Buy 7400P collect $55 once filled")) == (
        "SPX", 7410.0, 7400.0, "P", "today", 0.55)
    assert _e(parse("Sell 7410P / Buy 7400P collect $55 when it fills"))[0] == "SPX"


def test_x2r2_positives_kept():
    assert _e(parse("Sell SPX 7410C / Buy 7425C collect $300"))[0] == "SPX"
    assert _e(parse("Sell 7410P / Buy 7400P collect $55 for tomorrow")) == (
        "SPX", 7410.0, 7400.0, "P", "tomorrow", 0.55)
    assert parse("Book gains on SPX bear calls") == [X("underlying_side", "SPX", "C")]
    assert parse("Close 7410/7425 bear calls") == [X("strikes", None, "C", 7410.0, 7425.0)]
    assert parse("take stop loss on SPX bear calls") == [X("underlying_side", "SPX", "C")]
    assert parse("80% on 7410/7425 bear calls") == [X("strikes", None, "C", 7410.0, 7425.0)]
    assert parse("Trim") == [X("generic")] and parse("Trim now") == [X("generic")]


def test_x2r2_time_bounded():
    cases = ["no need to " * 360 + "stop out SPX bull puts", "not going to ever really " * 160,
             "take gains on SPX bear calls if " * 125, "should we take gains " * 190,
             "80% on 7410/7425 later " * 170, "trim 50% here soon " * 210,
             "Sell SPX 7410C / Buy 7425C collect $300 when you can " * 75, "do we " * 660]
    parse(cases[0])
    for text in cases:
        assert _slowest(text) < 0.05, text[:30]


# --- milestone 2 task 4: R52 conditional exits, "tomorrow's" exits ----------------------
def test_conditional_exits_are_not_exits():
    for t in ("When you see 7380/7400 bear calls in gains, book gains",
              "if you see gains on bull puts, take them",
              "once it's in gains book it",
              "Once you see the bull puts green, take gains",
              "If u see SPX bear calls in profit, take gains now",
              "Take gains on 7380/7400 when you see them in gains",
              "when it's in gains, take gains",
              "50% on 7380/7400 bear calls once you see it green"):
        assert parse(t) == [], t


def test_order_and_reader_conditions_still_exit():
    assert parse("if you can, take gains") == [X("generic")]
    assert parse("take gains when you can") == [X("generic")]
    assert parse("If anyone is still in, take gains on 7380/7400 bear calls") == [
        X("strikes", None, "C", 7380.0, 7400.0)]


def test_tomorrows_bear_calls_without_ticker():
    want = [X("underlying_side", None, "C", rule="tomorrow")]
    assert parse("Nice gains on tomorrows Bear calls, Pl book gains") == want
    assert parse("Nice gains on tomorrow's Bear calls, Pl book gains") == want
    assert parse("Nice gains on tomorrow\u2019s Bear calls, Pl book gains") == want
    assert parse("Book gains on the Bull puts of today") == [
        X("underlying_side", None, "P", rule="today")]


def test_take_gains_alone_is_generic():
    assert parse("Take gains") == [X("generic")]


# --- task 4 fix round 1 -------------------------------------------------------------------
def test_r52_needs_a_state_after_see():
    # a bare "when/if/once you see this" is not a condition on the position
    assert parse("When you see this, book gains on SPX bear calls") == [
        X("underlying_side", "SPX", "C")]
    assert parse("If you see this message, take gains on 7380/7400 bear calls") == [
        X("strikes", None, "C", 7380.0, 7400.0)]
    assert parse("Once you see the fill, take gains on SPX bull puts") == [
        X("underlying_side", "SPX", "P")]
    assert parse("If you notice your fills differ, take gains on 7380/7400 anyway") == [
        X("strikes", None, None, 7380.0, 7400.0)]
    assert parse("When you see this alert, close 7380/7400 bear calls") == [
        X("strikes", None, "C", 7380.0, 7400.0)]


def test_r52_state_conditions_still_rejected():
    for t in ("take gains if you see 40%",
              "if we see a pop, take gains",
              "If they're green, take gains",
              "if you see SPX at 7400, take gains",
              "when you see it up 30%, book gains"):
        assert parse(t) == [], t


def test_r52_condition_after_the_instruction_clause_still_exits():
    assert parse("Take gains on SPX bear calls now, when you see the bounce we re-enter") == [
        X("underlying_side", "SPX", "C")]
    assert parse("Book gains on SPX bear calls, once it's green we look for a new entry") == [
        X("underlying_side", "SPX", "C")]


def test_bare_side_takes_every_ticker_named_regardless_of_punctuation():
    want = [X("underlying_side", "QQQ", "C"), X("underlying_side", "SPY", "C")]
    assert sorted(parse("QQQ and SPY ran. Book gains on the bear calls"), key=str) == want
    assert sorted(parse("QQQ and SPY ran, book gains on the bear calls"), key=str) == want
    assert parse("Markets ran. Book gains on the bear calls") == [X("underlying_side", None, "C")]


# --- task 4 fix round 3 -------------------------------------------------------------------
def test_r52_state_condition_reaches_back_over_filler_clauses():
    for t in ("If you see 7380/7400 in gains, honestly, book gains",
              "If they're green by noon, then, take gains on 7380/7400",
              "If they're green, fine, take gains on SPX bear calls",
              "Once it's in gains, team, book gains on SPX bear calls"):
        assert parse(t) == [], t


def test_r52_condition_with_its_own_consequence_does_not_block_the_exit():
    assert parse("If you see a pop tomorrow, we add; take gains on SPX bear calls") == [
        X("underlying_side", "SPX", "C")]
    assert parse("When you see the bounce we re-enter, but take gains on SPX bear calls now") == [
        X("underlying_side", "SPX", "C")]


def test_bare_side_counts_only_tickers_the_entry_parser_accepts():
    # chat slang is not a ticker: no ticker named, so any underlying
    assert parse("LFG! Book gains on the bear calls") == [X("underlying_side", None, "C")]
    assert parse("LFG IMO. Book gains on the bear calls") == [X("underlying_side", None, "C")]
    assert parse("NFP beat, LFG, book gains on the bear calls") == [X("underlying_side", None, "C")]
    # a stock ticker is still named (a miss in the books, never a close of another underlying)
    assert parse("LFG, AVGO ripped. Book gains on the bear calls") == [
        X("underlying_side", "AVGO", "C")]
    assert sorted(parse("TSLA and SPX ran. Book gains on the bear calls"), key=str) == [
        X("underlying_side", "SPX", "C"), X("underlying_side", "TSLA", "C")]
    # slang is not an entry ticker either
    assert parse("LFG Sell 251C, Buy 253C, collect $96 for 3/6") == []
