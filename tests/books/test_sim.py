from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from desk.books.model import Quote
from desk.books.sim import (
    Leg, Order, combo_quote, entry_deadline, executable_credit,
    executable_debit, mark_to_close, try_fill,
)

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
T0 = datetime(2026, 12, 3, 15, 0, 0, tzinfo=UTC)


def q(sym, bid, ask, ts):
    return Quote(sym, ts, bid, ask)


def order(limit, is_credit=True, legs=None, created=T0, deadline=None, purpose="open"):
    return Order(
        id="o1", account="a", legs=legs or [Leg("S", "sell")], limit=limit,
        is_credit=is_credit, created_at=created,
        deadline=deadline or created + timedelta(minutes=10),
        purpose=purpose, ref="r",
    )


def test_fixture_f0_natural():
    assert executable_credit(0.80, 1.20, 0) == 0.80
    assert executable_debit(0.80, 1.20, 0) == 1.20


def test_fixture_f_half_mid():
    assert executable_credit(0.80, 1.20, 0.5) == pytest.approx(1.00)
    assert executable_debit(0.80, 1.20, 0.5) == pytest.approx(1.00)


def test_sell_limit_at_bid_fills_at_f0():
    now = T0 + timedelta(seconds=3)
    quotes = {"S": q("S", 0.80, 1.20, now)}
    assert try_fill(order(0.80), now, quotes, f=0) == 0.80


def test_sell_limit_above_executable_does_not_fill():
    now = T0 + timedelta(seconds=3)
    quotes = {"S": q("S", 0.80, 1.20, now)}
    assert try_fill(order(1.05), now, quotes, f=0.5) is None


def test_sell_limit_equal_executable_fills_despite_float_noise():
    now = T0 + timedelta(seconds=3)
    quotes = {"S": q("S", 0.10, 0.30, now)}  # 0.10 + 0.5*0.20 may be 0.2000000001
    assert try_fill(order(0.20), now, quotes, f=0.5) == 0.20
    quotes = {"S": q("S", 0.7, 1.3, now)}  # 0.7 + 0.5*0.6000000000000001
    assert try_fill(order(1.00), now, quotes, f=0.5) == 1.00


def test_buy_limit_boundary_and_miss():
    now = T0 + timedelta(seconds=3)
    quotes = {"S": q("S", 0.80, 1.20, now)}
    o = order(1.00, is_credit=False, legs=[Leg("S", "buy")], purpose="close")
    assert try_fill(o, now, quotes, f=0.5) == 1.00
    o = order(0.99, is_credit=False, legs=[Leg("S", "buy")], purpose="close")
    assert try_fill(o, now, quotes, f=0.5) is None


def test_quote_before_submission_cannot_fill():
    now = T0 + timedelta(seconds=3)
    quotes = {"S": q("S", 0.80, 1.20, T0 - timedelta(seconds=1))}
    assert try_fill(order(0.80), now, quotes, f=0) is None


def test_delay_not_elapsed_cannot_fill():
    now = T0 + timedelta(seconds=1.5)
    quotes = {"S": q("S", 0.80, 1.20, now)}
    assert try_fill(order(0.80), now, quotes, f=0) is None


def test_quote_at_exactly_submission_plus_delay_is_eligible():
    now = T0 + timedelta(seconds=2)
    quotes = {"S": q("S", 0.80, 1.20, now)}
    assert try_fill(order(0.80), now, quotes, f=0) == 0.80


def test_quote_between_creation_and_delay_not_eligible():
    now = T0 + timedelta(seconds=4)
    quotes = {"S": q("S", 0.80, 1.20, T0 + timedelta(seconds=1))}
    assert try_fill(order(0.80), now, quotes, f=0) is None


def test_stale_leg_blocks_fill():
    now = T0 + timedelta(seconds=10)
    legs = [Leg("S", "sell"), Leg("L", "buy")]
    quotes = {
        "S": q("S", 6.10, 6.40, now),
        "L": q("L", 2.00, 2.20, now - timedelta(seconds=6)),
    }
    assert try_fill(order(3.90, legs=legs), now, quotes, f=0) is None
    quotes["L"] = q("L", 2.00, 2.20, now - timedelta(seconds=5))
    assert try_fill(order(3.90, legs=legs), now, quotes, f=0) == 3.90


def test_missing_leg_quote_blocks_fill():
    now = T0 + timedelta(seconds=3)
    legs = [Leg("S", "sell"), Leg("L", "buy")]
    assert try_fill(order(0.1, legs=legs), now, {"S": q("S", 6.1, 6.4, now)}) is None


def test_after_deadline_returns_none():
    now = T0 + timedelta(minutes=10, seconds=1)
    quotes = {"S": q("S", 0.80, 1.20, now)}
    assert try_fill(order(0.80), now, quotes, f=0) is None
    now = T0 + timedelta(minutes=10)
    quotes = {"S": q("S", 0.80, 1.20, now)}
    assert try_fill(order(0.80), now, quotes, f=0) == 0.80


def test_after_hours_alert_fills_on_next_session_quote():
    created = datetime(2026, 12, 2, 21, 25, 59, tzinfo=UTC)
    dl = entry_deadline(created)
    assert dl == datetime(2026, 12, 3, 9, 40, tzinfo=ET)
    o = order(0.80, created=created, deadline=dl)
    stale = {"S": q("S", 0.80, 1.20, datetime(2026, 12, 2, 21, 15, tzinfo=UTC))}
    assert try_fill(o, datetime(2026, 12, 2, 21, 26, tzinfo=UTC), stale, f=0) is None
    # still stale-by-age and pre-submission when evaluated next morning
    assert try_fill(o, datetime(2026, 12, 3, 14, 30, 3, tzinfo=UTC), stale, f=0) is None
    fresh_ts = datetime(2026, 12, 3, 14, 30, 3, tzinfo=UTC)
    fresh = {"S": q("S", 0.80, 1.20, fresh_ts)}
    assert try_fill(o, fresh_ts, fresh, f=0) == 0.80


def test_stale_mark_is_flagged_not_filled_forward():
    now = T0 + timedelta(seconds=60)
    legs = [Leg("S", "sell")]
    quotes = {"S": q("S", 0.80, 1.20, now - timedelta(seconds=40))}
    assert mark_to_close(legs, quotes, now) == (1.20, True)


def test_mark_fresh_and_missing():
    now = T0
    legs = [Leg("S", "sell"), Leg("L", "buy")]
    quotes = {"S": q("S", 6.10, 6.40, now), "L": q("L", 2.00, 2.20, now)}
    cost, stale = mark_to_close(legs, quotes, now)
    assert cost == pytest.approx(4.40) and stale is False
    assert mark_to_close(legs, {"S": quotes["S"]}, now) == (None, True)


def test_mark_quantities():
    legs = [Leg("S", "sell", 2), Leg("L", "buy", 2)]
    quotes = {"S": q("S", 6.10, 6.40, T0), "L": q("L", 2.00, 2.20, T0)}
    assert mark_to_close(legs, quotes, T0)[0] == pytest.approx(8.80)


def test_combo_quote_credit_vertical():
    legs = [Leg("S", "sell"), Leg("L", "buy")]
    quotes = {"S": q("S", 6.10, 6.40, T0), "L": q("L", 2.00, 2.20, T0)}
    b, a = combo_quote(legs, quotes)
    assert (round(b, 2), round(a, 2)) == (3.90, 4.40)


def test_combo_quote_closing_debit_orientation():
    legs = [Leg("S", "buy"), Leg("L", "sell")]
    quotes = {"S": q("S", 6.10, 6.40, T0), "L": q("L", 2.00, 2.20, T0)}
    b, a = combo_quote(legs, quotes, credit=False)
    assert (round(b, 2), round(a, 2)) == (3.90, 4.40)
    # auto orientation: sells' mid (2.10) < buys' mid (6.25) -> debit
    b, a = combo_quote(legs, quotes)
    assert (round(b, 2), round(a, 2)) == (3.90, 4.40)


def test_combo_quote_missing_leg():
    legs = [Leg("S", "sell"), Leg("L", "buy")]
    assert combo_quote(legs, {"S": q("S", 6.1, 6.4, T0)}) is None


def test_try_fill_uses_order_orientation_for_close():
    now = T0 + timedelta(seconds=3)
    legs = [Leg("S", "buy"), Leg("L", "sell")]
    quotes = {"S": q("S", 6.10, 6.40, now), "L": q("L", 2.00, 2.20, now)}
    o = order(4.40, is_credit=False, legs=legs, purpose="close")
    assert try_fill(o, now, quotes, f=0) == 4.40
    o = order(4.39, is_credit=False, legs=legs, purpose="close")
    assert try_fill(o, now, quotes, f=0) is None


def test_deadline_before_open_same_day():
    r = datetime(2026, 12, 3, 8, 0, tzinfo=ET)
    assert entry_deadline(r) == datetime(2026, 12, 3, 9, 40, tzinfo=ET)


def test_deadline_regular_hours():
    r = datetime(2026, 12, 3, 12, 0, tzinfo=ET)
    assert entry_deadline(r) == datetime(2026, 12, 3, 12, 10, tzinfo=ET)


def test_deadline_friday_after_close_goes_to_monday():
    r = datetime(2026, 12, 4, 16, 30, tzinfo=ET)
    assert entry_deadline(r) == datetime(2026, 12, 7, 9, 40, tzinfo=ET)


def test_deadline_weekend_goes_to_monday():
    r = datetime(2026, 12, 5, 11, 0, tzinfo=ET)
    assert entry_deadline(r) == datetime(2026, 12, 7, 9, 40, tzinfo=ET)


def test_deadline_early_close_day():
    r = datetime(2026, 12, 24, 12, 0, tzinfo=ET)
    assert entry_deadline(r) == datetime(2026, 12, 24, 12, 10, tzinfo=ET)
    r = datetime(2026, 12, 24, 13, 30, tzinfo=ET)
    # Dec 25 is a holiday, so the next session is Monday Dec 28
    assert entry_deadline(r) == datetime(2026, 12, 28, 9, 40, tzinfo=ET)


def test_deadline_accepts_utc_input():
    r = datetime(2026, 12, 3, 17, 0, tzinfo=UTC)  # 12:00 ET
    assert entry_deadline(r) == datetime(2026, 12, 3, 12, 10, tzinfo=ET)


def _after_hours_order(created_et):
    created = created_et.astimezone(UTC)
    return order(0.80, created=created, deadline=entry_deadline(created))


def test_after_close_quote_1606_et_does_not_fill():
    o = _after_hours_order(datetime(2026, 12, 3, 16, 5, tzinfo=ET))
    now = datetime(2026, 12, 3, 16, 6, tzinfo=ET)
    assert try_fill(o, now, {"S": q("S", 0.80, 1.20, now)}, f=0) is None


def test_gth_quote_2030_et_does_not_fill():
    o = _after_hours_order(datetime(2026, 12, 3, 16, 5, tzinfo=ET))
    now = datetime(2026, 12, 3, 20, 30, tzinfo=ET)
    assert try_fill(o, now, {"S": q("S", 0.80, 1.20, now)}, f=0) is None


def test_next_session_open_quote_fills():
    o = _after_hours_order(datetime(2026, 12, 3, 16, 5, tzinfo=ET))
    now = datetime(2026, 12, 4, 9, 30, 3, tzinfo=ET)
    assert try_fill(o, now, {"S": q("S", 0.80, 1.20, now)}, f=0) == 0.80


def test_close_order_after_close_does_not_fill():
    created = datetime(2026, 12, 3, 15, 59, 50, tzinfo=ET).astimezone(UTC)
    o = order(1.20, is_credit=False, legs=[Leg("S", "buy")], created=created,
              deadline=created + timedelta(hours=1), purpose="close")
    now = datetime(2026, 12, 3, 16, 1, tzinfo=ET)
    assert try_fill(o, now, {"S": q("S", 0.80, 1.20, now)}, f=0) is None


def test_early_close_day_blocks_fill_after_1300():
    created = datetime(2026, 12, 24, 12, 59, tzinfo=ET).astimezone(UTC)
    o = order(0.80, created=created, deadline=created + timedelta(hours=1))
    now = datetime(2026, 12, 24, 13, 1, tzinfo=ET)
    assert try_fill(o, now, {"S": q("S", 0.80, 1.20, now)}, f=0) is None


def test_f_out_of_range_raises():
    for bad in (-0.1, 1.1):
        with pytest.raises(ValueError):
            executable_credit(0.8, 1.2, bad)
        with pytest.raises(ValueError):
            executable_debit(0.8, 1.2, bad)
        now = T0 + timedelta(seconds=3)
        with pytest.raises(ValueError):
            try_fill(order(0.8), now, {"S": q("S", 0.8, 1.2, now)}, f=bad)


def test_crossed_combo_does_not_fill():
    now = T0 + timedelta(seconds=3)
    assert try_fill(order(0.5), now, {"S": q("S", 1.20, 0.80, now)}, f=0.5) is None


def test_entry_deadline_naive_raises():
    with pytest.raises(ValueError):
        entry_deadline(datetime(2026, 12, 3, 12, 0))


# --- R43 / R42 -----------------------------------------------------------------------------

def test_any_hours_order_fills_outside_regular_hours():
    from dataclasses import replace
    created = datetime(2026, 12, 3, 20, 30, tzinfo=ET)
    o = order(0.80, created=created, deadline=created + timedelta(minutes=10))
    now = created + timedelta(seconds=2)
    quotes = {"S": q("S", 0.80, 1.20, now)}
    assert try_fill(o, now, quotes, f=0) is None                 # R16 default: regular hours
    assert try_fill(replace(o, any_hours=True), now, quotes, f=0) == 0.80


def test_held_until_the_open():
    from desk.books.sim import held_until
    d930 = datetime(2026, 12, 3, 9, 30, tzinfo=ET)
    assert held_until(datetime(2026, 12, 3, 8, 50, tzinfo=ET)) == d930
    assert held_until(datetime(2026, 12, 3, 9, 29, 59, tzinfo=ET)) == d930
    assert held_until(d930) is None
    assert held_until(datetime(2026, 12, 3, 9, 35, tzinfo=ET)) is None
    assert held_until(datetime(2026, 12, 3, 15, 59, tzinfo=ET)) is None
    assert held_until(datetime(2026, 12, 2, 20, 30, tzinfo=ET)) == d930
    assert held_until(datetime(2026, 12, 3, 16, 5, tzinfo=ET)) == datetime(2026, 12, 4, 9, 30,
                                                                           tzinfo=ET)
    assert held_until(datetime(2026, 12, 5, 12, 0, tzinfo=ET)) == datetime(2026, 12, 7, 9, 30,
                                                                           tzinfo=ET)
    with pytest.raises(ValueError):
        held_until(datetime(2026, 12, 3, 9, 0))
