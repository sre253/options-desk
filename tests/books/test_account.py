from datetime import date, datetime

import pytest

from desk.books.account import (VARIANTS, Limits, SimAccount, parse_occ_schwab)
from desk.books.model import Quote
from desk.books.sim import ET, Leg, Order

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=ET)
DAY = date(2026, 12, 4)
SP = "SPY   261204P00100000"   # short put 100
LP = "SPY   261204P00099000"   # long put 99
SC = "SPXW  261204C07400000"
LC = "SPXW  261204C07415000"


def order(oid, legs, root_ref=None, is_credit=True, purpose="open"):
    return Order(id=oid, account="a", legs=legs, limit=1.0, is_credit=is_credit,
                 created_at=NOW, deadline=NOW, purpose=purpose, ref=root_ref or oid)


def put_spread(oid):
    return order(oid, [Leg(SP, "sell"), Leg(LP, "buy")])


def put_quotes(cost, ts=NOW):
    """Natural cost to close = ask(short) - bid(long) = cost."""
    return {SP: Quote(SP, ts, cost - 0.01, cost),
            LP: Quote(LP, ts, 0.0, 0.05)}


def acct(name="1k"):
    return SimAccount(name, VARIANTS[name])


def test_variants():
    assert VARIANTS["10k"] == Limits(10000, 200, 500, 3000)
    assert VARIANTS["1k"] == Limits(1000, 100, 100, 300)
    assert VARIANTS["unlimited"] == Limits(None, None, None, None)


def test_parse_occ():
    assert parse_occ_schwab(SC) == ("SPXW", date(2026, 12, 4), "C", 7400.0)
    assert parse_occ_schwab(LP) == ("SPY", date(2026, 12, 4), "P", 99.0)


def test_position_max_loss_and_collateral():
    a = acct()
    a.open(put_spread("p1"), 0.60, NOW)
    pos = a.positions["p1"]
    assert pos.width == 1.0
    assert pos.collateral == pytest.approx(40.0)
    assert pos.max_loss == pytest.approx(40.0 + 2.6)


def test_reservation_blocks_second_trade_at_1k():
    a = acct()
    a.start_day(1000)
    a.open(put_spread("p1"), 0.03, NOW)          # max loss 97 + 2.6 = 99.6
    assert a.reserve_ok(40, NOW, put_quotes(0.03)) is False
    assert a.day_record(DAY).entry_halts == 1


def test_reservation_allows_two_small():
    a = acct()
    a.start_day(1000)
    q = put_quotes(0.60)
    assert a.reserve_ok(40, NOW, q) is True
    a.open(put_spread("p1"), 0.60, NOW)
    assert a.reserve_ok(40, NOW, q) is True
    a.open(put_spread("p2"), 0.60, NOW)
    assert a.reserve_ok(40, NOW, q) is False


def test_working_exit_releases_only_after_fill():
    a = acct()
    a.start_day(1000)
    a.open(put_spread("p1"), 0.03, NOW)
    q = put_quotes(0.03)
    a.submit(order("x1", [Leg(SP, "buy"), Leg(LP, "sell")], "p1", False, "close"), 0.0, 0.0)
    assert a.reserve_ok(40, NOW, q) is False
    a.close("p1", 0.03, NOW, "tp")
    assert a.reserve_ok(40, NOW, q) is True


def test_working_entry_counts_in_reserve_and_cash():
    a = acct()
    a.start_day(1000)
    o = put_spread("w1")
    a.submit(o, 80.0, 80.0)
    assert a.available_cash() == pytest.approx(920.0)
    assert a.reserve_ok(30, NOW, {}) is False        # 80 + 30 > 100
    assert a.reserve_ok(15, NOW, {}) is True
    a.cancel("w1")
    assert a.available_cash() == pytest.approx(1000.0)
    assert a.reserve_ok(30, NOW, {}) is True


def test_open_moves_working_to_open_and_collateral_not_double_counted():
    a = acct()
    o = put_spread("w1")
    a.submit(o, 42.6, 40.0)
    a.open(o, 0.60, NOW)
    assert not a.working
    assert a.available_cash() == pytest.approx(1000 - 1.3 - 40.0)


def test_e0_is_prior_close_so_overnight_gap_counts():
    a = acct()
    a.open(put_spread("p1"), 0.50, NOW)
    a.start_day(1000 - 0.65 * 2)                 # prior close already net of open commission
    a.mark(NOW, put_quotes(1.70))                # loss (1.70-0.50)*100 = 120
    rec = a.day_record(DAY)
    assert rec.breach is True
    assert rec.worst_marked_loss == pytest.approx(120.0)


def test_breach_not_erased_by_halt():
    a = acct()
    a.open(put_spread("p1"), 0.50, NOW)
    a.start_day(1000 - 1.3)
    a.mark(NOW, put_quotes(1.55))                # 105 loss
    assert a.reserve_ok(10, NOW, put_quotes(1.55)) is False
    a.mark(NOW.replace(minute=1), put_quotes(0.50))   # recovery
    rec = a.day_record(DAY)
    assert rec.breach is True
    assert rec.worst_marked_loss == pytest.approx(105.0)
    assert rec.entry_halts == 1


def test_worst_with_working():
    a = acct()
    a.start_day(1000)
    a.submit(put_spread("w1"), 30.0, 30.0)
    a.mark(NOW, {})
    rec = a.day_record(DAY)
    assert rec.worst_with_working == pytest.approx(30.0)
    assert rec.worst_marked_loss == 0.0
    assert rec.breach is False


def test_unlimited_never_blocks():
    a = acct("unlimited")
    assert a.can_afford(1e9) is True
    assert a.reserve_ok(1e9, NOW, {}) is True
    assert a.available_cash() is None


def test_can_afford_1k():
    a = acct()
    assert a.can_afford(1000) is True
    assert a.can_afford(1000.01) is False


def test_stale_but_priced_uses_that_cost_and_flags():
    a = acct()
    a.start_day(1000)
    a.open(put_spread("p1"), 0.50, NOW)
    fresh = a.mark(NOW, put_quotes(0.80))
    assert fresh.stale is False
    pt = a.mark(NOW.replace(minute=5), put_quotes(2.0, ts=NOW))   # 5 minutes old
    assert pt.stale is True
    assert pt.equity == pytest.approx(1000 - 1.3 - 150.0)


def test_missing_quotes_reuse_last_cost_and_flag():
    a = acct()
    a.start_day(1000)
    a.open(put_spread("p1"), 0.50, NOW)
    fresh = a.mark(NOW, put_quotes(0.80))
    missing = a.mark(NOW.replace(minute=6), {})
    assert missing.stale is True
    assert missing.equity == pytest.approx(fresh.equity)


def test_never_marked_stale_uses_entry_credit():
    a = acct()
    a.start_day(1000)
    a.open(put_spread("p1"), 0.50, NOW)
    pt = a.mark(NOW, {})
    assert pt.stale is True
    assert pt.equity == pytest.approx(1000 - 1.3)


def test_close_pnl_with_commissions():
    a = acct()
    a.open(put_spread("p1"), 0.60, NOW)
    a.close("p1", 0.20, NOW, "tp")
    assert a.realised == pytest.approx(40.0 - 1.3 - 1.3)
    assert "p1" not in a.positions


def test_unknown_ref_raises():
    a = acct()
    with pytest.raises(KeyError):
        a.close("nope", 0.1, NOW, "x")
    with pytest.raises(KeyError):
        a.settle("nope", 100.0, NOW)


def test_settle_bull_put_otm_keeps_credit():
    a = acct()
    a.open(put_spread("p1"), 0.60, NOW)
    a.settle("p1", 105.0, NOW)
    assert a.realised == pytest.approx(60.0 - 1.3)
    assert not a.positions


def test_settle_call_spread_fully_itm_loses_width_less_credit():
    a = acct("10k")
    o = order("c1", [Leg(LC, "buy"), Leg(SC, "sell")])
    a.open(o, 7.50, NOW)
    a.settle("c1", 7500.0, NOW)
    assert a.realised == pytest.approx(-(15 - 7.5) * 100 - 2.5)


def test_settle_spx_bear_call_itm():
    a = acct("10k")
    o = order("c1", [Leg(SC, "sell"), Leg(LC, "buy")])
    a.open(o, 7.50, NOW)
    a.settle("c1", 7410.0, NOW)
    assert a.realised == pytest.approx((7.50 - 10.00) * 100 - 2.5)


def order2(oid):
    return order(oid, [Leg(SP, "sell", 2), Leg(LP, "buy", 2)])


def test_qty2_mark_equity_not_squared():
    a = acct("10k")
    a.open(order2("p1"), 0.60, NOW)
    pt = a.mark(NOW, put_quotes(0.60))   # per-spread cost 0.60 -> 2 x 0.60 package
    assert pt.equity == pytest.approx(10000 - 2.6)


def test_qty2_settle_per_spread():
    a = acct("10k")
    a.open(order2("p1"), 0.60, NOW)
    a.settle("p1", 99.5, NOW)
    assert a.realised == pytest.approx(20.0 - 2.6)


def test_qty2_reserve_ok():
    a = acct()
    a.start_day(1000)
    a.open(order2("p1"), 0.60, NOW)           # collateral 80, max loss 85.2, loss 2.6
    q = put_quotes(0.60)
    assert a.positions["p1"].max_loss == pytest.approx(85.2)
    assert a.reserve_ok(10, NOW, q) is True   # 2.6 + 85.2 + 10
    assert a.reserve_ok(20, NOW, q) is False


def test_close_and_settle_drop_matching_working_orders():
    a = acct()
    a.open(put_spread("p1"), 0.60, NOW)
    a.submit(order("x1", [Leg(SP, "buy"), Leg(LP, "sell")], "p1", False, "close"), 0.0, 0.0)
    a.close("p1", 0.2, NOW, "tp")
    assert not a.working
    a.open(put_spread("p2"), 0.60, NOW)
    a.submit(order("x2", [Leg(SP, "buy"), Leg(LP, "sell")], "p2", False, "close"), 0.0, 0.0)
    a.settle("p2", 105.0, NOW)
    assert not a.working


def test_naive_datetime_raises():
    a = acct()
    naive = datetime(2026, 12, 4, 10, 0)
    with pytest.raises(ValueError):
        a.mark(naive, {})
    with pytest.raises(ValueError):
        a.reserve_ok(1, naive, {})
    with pytest.raises(ValueError):
        a.open(put_spread("p1"), 0.6, naive)
