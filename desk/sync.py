"""Broker-truth sync: journal statuses change only on confirmed broker state."""
import json
import logging
import re
from datetime import datetime, timezone

from desk.config import get_settings

log = logging.getLogger(__name__)

_TERMINAL_UNFILLED = {"canceled", "cancelled", "expired", "rejected"}
_OCC_ROOT = re.compile(r"^([A-Z.]{1,6})\d{6}[CP]\d{8}$")


def _fill(order: dict) -> tuple[float, str]:
    price = abs(float(order["filled_avg_price"]))
    return price, order.get("filled_at") or datetime.now(timezone.utc).isoformat()


def sync_orders(journal, client) -> list[str]:
    events: list[str] = []
    for pos in journal.pending_positions():
        order = client.get_order(pos["entry_order_id"])
        if not order:
            continue
        st = order.get("status")
        try:
            if st == "filled":
                price, ts = _fill(order)
                journal.mark_open(pos["id"], price, ts)
                events.append(f"filled:{pos['id']}")
            elif st in _TERMINAL_UNFILLED:
                if journal.events_of("entry_reprice_cancel", order_id=pos["entry_order_id"]):
                    continue  # the desk cancelled it to reprice: the entry ladder resubmits
                journal.mark_cancelled(pos["id"])
                events.append(f"cancelled:{pos['id']}")
        except (KeyError, ValueError, TypeError) as e:
            log.warning("sync pending %s skipped: %s", pos["id"], type(e).__name__)
    for pos in journal.open_positions():
        if pos["status"] != "closing" or not pos.get("exit_order_id"):
            continue
        order = client.get_order(pos["exit_order_id"])
        if not order:
            continue
        st = order.get("status")
        try:
            if st == "filled":
                price, ts = _fill(order)
                pnl = round((pos["entry_price"] - price) * 100, 2)
                journal.mark_closed(pos["id"], price, ts, pnl)
                events.append(f"closed:{pos['id']}")
            elif st in _TERMINAL_UNFILLED:
                journal.revert_to_open(pos["id"])
                events.append(f"exit_unfilled:{pos['id']}")
        except (KeyError, ValueError, TypeError) as e:
            log.warning("sync closing %s skipped: %s", pos["id"], type(e).__name__)
    return events


def _root(symbol: str) -> str:
    m = _OCC_ROOT.match(symbol)
    return m.group(1) if m else symbol


def reconcile(journal, client, universe: list[str] | None = None) -> list[dict]:
    universe = list(universe if universe is not None else get_settings().UNIVERSE)
    expected: dict[str, int] = {}
    for pos in journal.open_positions():
        for leg in json.loads(pos.get("legs_json") or "[]"):
            expected[leg["symbol"]] = expected.get(leg["symbol"], 0) + (
                -1 if leg["side"] == "sell" else 1)
    held = client.positions()
    if held is None:
        return [{"error": "broker_unreachable"}]
    broker: dict[str, int] = {}
    for p in held:
        sym = p["symbol"]
        if _root(sym) in universe or sym in expected:
            broker[sym] = broker.get(sym, 0) + int(float(p["qty"]))
    out = []
    for sym in sorted(set(expected) | set(broker)):
        e, b = expected.get(sym, 0), broker.get(sym, 0)
        if e != b:
            out.append({"symbol": sym, "expected": e, "broker": b})
    return out
