import json
from datetime import date
from unittest.mock import MagicMock

import pytest

from desk.journal import Journal
from desk.sync import reconcile, sync_orders
from tests.test_risk import make_idea


@pytest.fixture
def j():
    return Journal(":memory:")


def pending(j, order="o1"):
    iid = j.log_idea(make_idea(70.0), underlying="SPY", decision="taken", reasons=[], order_id=order)
    return j.add_pending(iid, order)


def status(j, p):
    return j.conn.execute("select * from positions where id=?", (p,)).fetchone()


def client_with(order):
    c = MagicMock()
    c.get_order.return_value = order
    return c


def test_sync_marks_filled_only_on_broker_fill(j):
    p = pending(j)
    ev = sync_orders(j, client_with({"status": "filled", "filled_avg_price": "-0.29",
                                     "filled_at": "2026-11-03T15:00:00Z"}))
    r = status(j, p)
    assert r["status"] == "open" and r["entry_price"] == 0.29
    assert ev == [f"filled:{p}"]


def test_sync_leaves_pending_when_broker_unreachable(j):
    p = pending(j)
    assert sync_orders(j, client_with(None)) == []
    assert status(j, p)["status"] == "pending"


def test_sync_cancels_only_on_terminal_status(j):
    p = pending(j)
    assert sync_orders(j, client_with({"status": "new"})) == []
    assert status(j, p)["status"] == "pending"
    assert sync_orders(j, client_with({"status": "expired"})) == [f"cancelled:{p}"]
    assert status(j, p)["status"] == "cancelled"


def test_sync_closing_filled_computes_pnl(j):
    p = pending(j)
    sync_orders(j, client_with({"status": "filled", "filled_avg_price": "-0.30"}))
    j.mark_closing(p, "x1", "take_profit")
    ev = sync_orders(j, client_with({"status": "filled", "filled_avg_price": "0.15",
                                     "filled_at": "2026-11-03T16:00:00Z"}))
    r = status(j, p)
    assert r["status"] == "closed" and r["exit_price"] == 0.15 and r["pnl"] == 15.0
    assert ev == [f"closed:{p}"]


def test_sync_closing_unfilled_reverts_to_open(j):
    p = pending(j)
    sync_orders(j, client_with({"status": "filled", "filled_avg_price": "-0.30"}))
    j.mark_closing(p, "x1", "stop")
    ev = sync_orders(j, client_with({"status": "canceled"}))
    r = status(j, p)
    assert r["status"] == "open" and r["entry_price"] == 0.30 and r["exit_order_id"] is None
    assert ev == [f"exit_unfilled:{p}"]


def test_sync_closing_unreachable_changes_nothing(j):
    p = pending(j)
    sync_orders(j, client_with({"status": "filled", "filled_avg_price": "-0.30"}))
    j.mark_closing(p, "x1", "stop")
    assert sync_orders(j, client_with(None)) == []
    assert status(j, p)["status"] == "closing"


def open_pos(j):
    p = pending(j)
    sync_orders(j, client_with({"status": "filled", "filled_avg_price": "-0.30"}))
    return p


def test_reconcile_flags_leg_quantity_mismatch(j):
    open_pos(j)
    c = MagicMock()
    c.positions.return_value = [{"symbol": "L", "qty": "1"}]
    out = reconcile(j, c, ["SPY"])
    assert out == [{"symbol": "S", "expected": -1, "broker": 0}]


def test_reconcile_clean_and_universe_filter(j):
    open_pos(j)
    c = MagicMock()
    c.positions.return_value = [
        {"symbol": "S", "qty": "-1"}, {"symbol": "L", "qty": "1"},
        {"symbol": "TSLA261204P00100000", "qty": "3"},
    ]
    assert reconcile(j, c, ["SPY"]) == []


def test_reconcile_flags_unexpected_broker_position(j):
    c = MagicMock()
    c.positions.return_value = [{"symbol": "SPY261204P00505000", "qty": "-1"}]
    assert reconcile(j, c, ["SPY"]) == [
        {"symbol": "SPY261204P00505000", "expected": 0, "broker": -1}]


def test_reconcile_broker_unreachable(j):
    c = MagicMock()
    c.positions.return_value = None
    assert reconcile(j, c, ["SPY"]) == [{"error": "broker_unreachable"}]
