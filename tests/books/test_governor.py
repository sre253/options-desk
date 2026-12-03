from datetime import date, datetime, time

import pytest

from desk.books.account import VARIANTS, Limits, SimAccount
from desk.books.calendar import Event
from desk.books.governor import Decision, Proposal, check_entry, event_exit_due
from desk.books.sim import ET, Leg, Order

DAY = date(2026, 12, 4)
T = datetime(2026, 12, 4, 10, 30, tzinfo=ET)
NO_LIMITS = Limits(None, None, None, None)


def sym(right, strike, expiry="261204", root="SPXW"):
    return f"{root:<6}{expiry}{right}{int(strike * 1000):08d}"


def legs(right, short, long, expiry="261204", qty=1):
    return [Leg(sym(right, short, expiry), "sell", qty), Leg(sym(right, long, expiry), "buy", qty)]


def proposal(right="C", short=7400.0, long=7415.0, expiry=DAY, max_loss=150.0, collateral=1500.0,
             is_0dte=False, ref="p1", underlying="SPXW"):
    exp = expiry.strftime("%y%m%d")
    return Proposal(ref, underlying, right, short, long, expiry, legs(right, short, long, exp),
                    max_loss, collateral, is_0dte)


def acct(limits=NO_LIMITS):
    return SimAccount("a", limits)


def at(h, m, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=ET)


def order(oid, lg):
    return Order(id=oid, account="a", legs=lg, limit=1.0, is_credit=True, created_at=T,
                 deadline=T, purpose="open", ref=oid)


def add_open(a, right="C", short=7400.0, long=7415.0, expiry=DAY, oid="o1"):
    lg = legs(right, short, long, expiry.strftime("%y%m%d"))
    a.open(order(oid, lg), 1.0, T)


def add_working(a, right="C", short=7400.0, long=7415.0, expiry=DAY, oid="w1", max_loss=100.0):
    lg = legs(right, short, long, expiry.strftime("%y%m%d"))
    a.submit(order(oid, lg), max_loss, 1000.0)


def check(a=None, p=None, now=T, events=(), losses=None):
    return check_entry(a or acct(), p or proposal(), now, {}, list(events), losses or {})


def test_clean_entry_ok():
    assert check(acct(VARIANTS["10k"])) == Decision(True, ())


def test_naive_now_rejected():
    with pytest.raises(ValueError):
        check(now=datetime(2026, 12, 4, 10, 30))


def test_first_15_min():
    assert "first_15_min" in check(now=at(9, 30)).reasons
    assert "first_15_min" in check(now=at(9, 44)).reasons
    assert "first_15_min" not in check(now=at(9, 45)).reasons


def test_event_window():
    ev = [Event(DAY, time(11, 0), "CPI")]
    assert "event_window" in check(now=at(10, 50), events=ev).reasons
    assert "event_window" in check(now=at(11, 15), events=ev).reasons
    assert "event_window" not in check(now=at(10, 49), events=ev).reasons
    assert "event_window" not in check(now=at(11, 16), events=ev).reasons
    other = [Event(date(2026, 12, 7), time(11, 0), "CPI")]
    assert "event_window" not in check(now=at(11, 0), events=other).reasons


def test_fomc_after_1345():
    ev = [Event(DAY, time(14, 0), "FOMC")]
    assert "fomc_after_1345" in check(now=at(13, 45), events=ev).reasons
    assert "fomc_after_1345" not in check(now=at(13, 44), events=ev).reasons
    assert "fomc_after_1345" not in check(now=at(13, 45)).reasons


def test_0dte_after_1500():
    p = proposal(is_0dte=True)
    assert "0dte_after_1500" in check(p=p, now=at(15, 0)).reasons
    assert "0dte_after_1500" not in check(p=p, now=at(14, 59)).reasons
    assert "0dte_after_1500" not in check(now=at(15, 0)).reasons


def test_overlap_short_strike_open_and_working():
    a = acct()
    add_open(a)
    r = check(a).reasons
    assert "overlap_short_strike" in r and "widens_position" not in r
    b = acct()
    add_working(b)
    assert "overlap_short_strike" in check(b).reasons


def test_overlap_requires_same_underlying_expiry_right():
    a = acct()
    add_open(a, right="P")
    add_open(a, expiry=date(2026, 12, 7), oid="o2")
    assert check(a).reasons == ()


def test_widens_position():
    a = acct()
    add_open(a, short=7405.0, long=7420.0)      # [7405, 7420] intersects [7400, 7415]
    r = check(a).reasons
    assert "widens_position" in r and "overlap_short_strike" not in r
    b = acct()
    add_working(b, short=7410.0, long=7425.0)
    assert "widens_position" in check(b).reasons
    c = acct()
    add_open(c, short=7500.0, long=7515.0)      # disjoint
    assert check(c).reasons == ()


def test_per_trade_cap_10k():
    p = proposal(max_loss=750.0)
    assert "per_trade_cap" in check(acct(VARIANTS["10k"]), p).reasons


def test_per_trade_cap_none_skips():
    assert "per_trade_cap" not in check(acct(), proposal(max_loss=1e6)).reasons


def test_open_risk_cap():
    a = acct(Limits(None, None, None, 300.0))
    add_open(a, short=7000.0, long=7015.0)      # collateral 14 + commissions
    add_working(a, short=7100.0, long=7115.0, max_loss=100.0)
    open_ml = a.positions["o1"].max_loss
    ml = 300.0 - open_ml - 100.0
    assert "open_risk_cap" not in check(a, proposal(max_loss=ml)).reasons
    assert "open_risk_cap" in check(a, proposal(max_loss=ml + 0.01)).reasons


def test_daily_cap_calls_reserve_once():
    a = acct(Limits(None, None, 100.0, None))
    p = proposal(max_loss=150.0)
    assert "daily_cap" in check(a, p).reasons
    assert a.day_record(DAY).entry_halts == 1
    assert "daily_cap" not in check(a, proposal(max_loss=50.0)).reasons


def test_side_closed_two_losses():
    assert "side_closed_two_losses" in check(losses={("SPXW", "C"): 2}).reasons
    assert "side_closed_two_losses" not in check(losses={("SPXW", "C"): 1}).reasons
    assert "side_closed_two_losses" not in check(losses={("SPXW", "P"): 3}).reasons


def test_unaffordable():
    a = acct(Limits(1000.0, None, None, None))
    assert "unaffordable" in check(a, proposal(collateral=1500.0)).reasons
    assert "unaffordable" not in check(a, proposal(collateral=900.0)).reasons


def test_reasons_collected_in_table_order():
    ev = [Event(DAY, time(9, 40), "CPI")]
    a = acct(Limits(1000.0, 100.0, None, None))
    p = proposal(is_0dte=True, max_loss=150.0, collateral=1500.0)
    d = check(a, p, now=at(9, 35), events=ev, losses={("SPXW", "C"): 2})
    assert not d.ok
    assert d.reasons == ("first_15_min", "event_window", "per_trade_cap",
                         "side_closed_two_losses", "unaffordable")


# --- event_exit_due -------------------------------------------------------
THU = date(2026, 12, 3)
NFP = [Event(DAY, time(8, 30), "NFP")]


def pos(short, expiry, right="C", d=DAY):
    a = acct()
    lg = legs(right, short, short + 15, expiry.strftime("%y%m%d"))
    return a.open(order("x", lg), 1.0, T)


def test_event_exit_before_nfp():
    now = at(15, 45, THU)
    assert event_exit_due(pos(7420.0, DAY), now, NFP, 60.0, 7400.0) is True
    assert event_exit_due(pos(7490.0, DAY), now, NFP, 60.0, 7400.0) is False


def test_event_exit_before_release_time_of_day():
    assert event_exit_due(pos(7420.0, DAY), at(15, 44, THU), NFP, 60.0, 7400.0) is False


def test_event_exit_expiry_before_release_day():
    assert event_exit_due(pos(7420.0, THU), at(15, 45, THU), NFP, 60.0, 7400.0) is False


def test_event_exit_not_session_before_release():
    # Friday evening, next session Monday has CPI: only Monday-release counts
    mon = date(2026, 12, 7)
    ev = [Event(mon, time(8, 30), "CPI")]
    fri = at(15, 45, DAY)
    assert event_exit_due(pos(7420.0, mon), fri, ev, 60.0, 7400.0) is True


def test_event_exit_fomc_0dte():
    fomc_day = date(2026, 12, 9)
    ev = [Event(fomc_day, time(14, 0), "FOMC")]
    p = pos(7400.0, fomc_day)
    assert event_exit_due(p, at(13, 59, fomc_day), ev, 60.0, 7400.0) is False
    assert event_exit_due(p, at(14, 0, fomc_day), ev, 60.0, 7400.0) is True
    later = pos(7400.0, date(2026, 12, 10))
    assert event_exit_due(later, at(14, 0, fomc_day), ev, 60.0, 7400.0) is False


def test_event_exit_naive_rejected():
    with pytest.raises(ValueError):
        event_exit_due(pos(7420.0, DAY), datetime(2026, 12, 3, 15, 45), NFP, 60.0, 7400.0)


# --- fix round 1 ----------------------------------------------------------
def add_working_close(a, right="C", short=7400.0, long=7415.0, max_loss=100.0):
    lg = [Leg(sym(right, short), "buy"), Leg(sym(right, long), "sell")]   # reversed legs
    o = Order(id="c1", account="a", legs=lg, limit=1.0, is_credit=False, created_at=T,
              deadline=T, purpose="close", ref="o1")
    a.submit(o, max_loss, 0.0)


def test_working_close_ignored_for_strikes():
    a = acct()
    add_open(a)
    add_working_close(a)
    r = check(a, proposal(short=7415.0, long=7430.0)).reasons
    assert "widens_position" in r and "overlap_short_strike" not in r


def test_working_close_not_counted_in_open_risk():
    a = acct(Limits(None, None, None, 300.0))
    add_open(a, short=7000.0, long=7015.0)
    add_working_close(a, short=7000.0, long=7015.0, max_loss=500.0)
    ml = 300.0 - a.positions["o1"].max_loss
    assert "open_risk_cap" not in check(a, proposal(max_loss=ml)).reasons
    assert "open_risk_cap" in check(a, proposal(max_loss=ml + 0.01)).reasons


def test_spxw_position_overlaps_spx_proposal():
    a = acct()
    add_open(a)
    assert "overlap_short_strike" in check(a, proposal(underlying="SPX")).reasons


def test_ndxp_position_matches_ndx_proposal():
    a = acct()
    lg = [Leg(sym("C", 20000.0, root="NDXP"), "sell"), Leg(sym("C", 20015.0, root="NDXP"), "buy")]
    a.open(order("n1", lg), 1.0, T)
    p = proposal(underlying="NDX", short=20000.0, long=20015.0)
    assert "overlap_short_strike" in check(a, p).reasons


def test_event_exit_unknown_spot_is_due_fail_safe():
    import math
    now = at(15, 45, THU)
    for spot in (math.nan, None):
        assert event_exit_due(pos(7490.0, DAY), now, NFP, math.nan, spot) is True
    # no release next session: still not due
    assert event_exit_due(pos(7490.0, DAY), now, [], math.nan, math.nan) is False
