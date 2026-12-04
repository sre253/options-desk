"""Simulated paper account with a reserved daily cap and a breach ledger. Pure logic, no I/O."""
from dataclasses import dataclass, field
from datetime import date, datetime

from desk.books.costs import commission
from desk.books.model import Quote
from desk.books.sim import ET, Leg, Order, mark_to_close

EPS = 1e-9


@dataclass(frozen=True)
class Limits:
    balance: float | None
    per_trade: float | None
    daily_cap: float | None
    open_risk: float | None


VARIANTS = {"10k": Limits(10000, 200, 500, 3000),
            "1k": Limits(1000, 100, 100, 300),
            "unlimited": Limits(None, None, None, None)}


def parse_occ_schwab(symbol: str) -> tuple[str, date, str, float]:
    """'SPXW  261204C07400000' -> ('SPXW', date(2026,12,4), 'C', 7400.0)."""
    root = symbol[:6].strip()
    expiry = date(2000 + int(symbol[6:8]), int(symbol[8:10]), int(symbol[10:12]))
    return root, expiry, symbol[12], int(symbol[13:21]) / 1000


@dataclass
class Position:
    ref: str
    legs: list[Leg]
    width: float
    entry_credit: float
    opened_at: datetime
    expiry: date
    root: str
    style: str
    qty: int = 1
    last_cost: float | None = None

    @property
    def collateral(self) -> float:
        return (self.width - self.entry_credit) * 100 * self.qty

    @property
    def commissions(self) -> float:
        return 2 * commission(self.root, self.qty, len(self.legs))

    @property
    def max_loss(self) -> float:
        return self.collateral + self.commissions


@dataclass(frozen=True)
class EquityPoint:
    ts: datetime
    equity: float
    stale: bool


@dataclass(frozen=True)
class DayRecord:
    day: date
    e0: float
    entry_halts: int
    worst_marked_loss: float
    worst_with_working: float
    breach: bool


@dataclass
class _Day:
    e0: float
    halts: int = 0
    worst: float = 0.0
    worst_w: float = 0.0
    breach: bool = False


@dataclass
class _Working:
    order: Order
    max_loss: float
    collateral: float


class SimAccount:
    def __init__(self, name: str, limits: Limits):
        self.name = name
        self.limits = limits
        self.realised = 0.0
        self.adjustments = 0.0          # cumulative deposits less withdrawals
        self.positions: dict[str, Position] = {}
        self.working: dict[str, _Working] = {}
        self.closed: list[tuple[str, float, datetime, str]] = []
        self.equity_ledger: list[EquityPoint] = []
        self._e0 = float(limits.balance or 0.0)
        self._days: dict[date, _Day] = {}

    # --- cash and risk -------------------------------------------------
    def available_cash(self) -> float | None:
        if self.limits.balance is None:
            return None
        used = (sum(p.collateral for p in self.positions.values())
                + sum(w.collateral for w in self.working.values()))
        return self.limits.balance + self.adjustments + self.realised - used

    def can_afford(self, collateral: float) -> bool:
        cash = self.available_cash()
        return True if cash is None else collateral <= cash + EPS

    @staticmethod
    def _aware(ts: datetime) -> datetime:
        if ts.tzinfo is None:
            raise ValueError("timestamp must be timezone-aware")
        return ts

    def _day(self, ts: datetime) -> _Day:
        self._aware(ts)
        d = ts.astimezone(ET).date()
        if d not in self._days:
            self._days[d] = _Day(e0=self._e0)
        return self._days[d]

    def _evaluate(self, now: datetime, quotes: dict[str, Quote]):
        """(equity, stale, {ref: marked loss}, {ref: priced cost}) without side effects."""
        self._aware(now)
        equity = (self.limits.balance or 0.0) + self.adjustments + self.realised
        stale = False
        losses, costs = {}, {}   # costs holds priced costs only
        for ref, pos in self.positions.items():
            cost, is_stale = mark_to_close(pos.legs, quotes, now)
            if cost is None:
                stale = True
                cost = pos.last_cost if pos.last_cost is not None else pos.entry_credit
            else:
                cost /= pos.qty         # per-spread price; legs carry the position qty
                costs[ref] = cost       # priced, even if stale, is the newest information
                stale = stale or is_stale
            equity += (pos.entry_credit - cost) * 100 * pos.qty
            losses[ref] = max(0.0, (cost - pos.entry_credit) * 100 * pos.qty)
        return equity, stale, losses, costs

    def reserve_ok(self, new_max_loss: float, now: datetime, quotes: dict[str, Quote]) -> bool:
        cap = self.limits.daily_cap
        if cap is None:
            return True
        equity, _, losses, _ = self._evaluate(now, quotes)
        current = max(0.0, self._day(now).e0 - equity)
        reserved = (sum(max(0.0, p.max_loss - losses[r]) for r, p in self.positions.items())
                    + sum(w.max_loss for w in self.working.values()))
        ok = current + reserved + new_max_loss <= cap + EPS
        if not ok:
            self._day(now).halts += 1
        return ok

    # --- order lifecycle -----------------------------------------------
    def submit(self, order: Order, max_loss: float, collateral: float) -> None:
        self.working[order.id] = _Working(order, max_loss, collateral)

    def _drop_working(self, ref: str) -> None:
        for oid in [i for i, w in self.working.items() if w.order.ref == ref]:
            del self.working[oid]

    def cancel(self, order_id: str) -> None:
        self.working.pop(order_id, None)

    def open(self, order: Order, fill_price: float, ts: datetime) -> Position:
        self._aware(ts)
        self.working.pop(order.id, None)
        parsed = [parse_occ_schwab(leg.symbol) for leg in order.legs]
        root, expiry, right, _ = parsed[0]
        rights = {p[2] for p in parsed}
        # an iron condor's width is one side's: only one side can finish in the money
        width = max(max(p[3] for p in parsed if p[2] == r) - min(p[3] for p in parsed if p[2] == r)
                    for r in rights)
        style = ("iron_condor" if len(rights) == 2 else
                 "bull_put" if right == "P" else "bear_call")
        pos = Position(ref=order.ref, legs=list(order.legs), width=width,
                       entry_credit=fill_price, opened_at=ts, expiry=expiry, root=root,
                       style=style, qty=order.legs[0].qty)
        self.positions[pos.ref] = pos
        self.realised -= commission(root, pos.qty, len(pos.legs))
        return pos

    def close(self, ref: str, price: float, ts: datetime, reason: str) -> float:
        self._aware(ts)
        pos = self.positions.pop(ref)       # KeyError if unknown
        pnl = ((pos.entry_credit - price) * 100 * pos.qty
               - commission(pos.root, pos.qty, len(pos.legs)))
        self.realised += pnl
        self._drop_working(ref)
        self.closed.append((ref, pnl, ts, reason))
        return pnl

    def settle(self, ref: str, value: float, ts: datetime) -> float:
        self._aware(ts)
        pos = self.positions.pop(ref)       # KeyError if unknown
        cost = 0.0
        for leg in pos.legs:
            _, _, right, strike = parse_occ_schwab(leg.symbol)
            intrinsic = max(0.0, value - strike) if right == "C" else max(0.0, strike - value)
            cost += leg.qty * intrinsic * (1 if leg.side == "sell" else -1)
        pnl = (pos.entry_credit - cost / pos.qty) * 100 * pos.qty
        self.realised += pnl
        self._drop_working(ref)
        self.closed.append((ref, pnl, ts, "settle"))
        return pnl

    # --- marking and day ledger ----------------------------------------
    def refresh_marks(self, now: datetime, quotes: dict[str, Quote]) -> None:
        """Update positions' last marks only: no ledger point, no day-record effect."""
        _, _, _, costs = self._evaluate(now, quotes)
        for ref, cost in costs.items():
            self.positions[ref].last_cost = cost

    def mark(self, now: datetime, quotes: dict[str, Quote]) -> EquityPoint:
        equity, stale, _, costs = self._evaluate(now, quotes)
        for ref, cost in costs.items():
            self.positions[ref].last_cost = cost
        point = EquityPoint(now, equity, stale)
        self.equity_ledger.append(point)
        day = self._day(now)
        loss = max(0.0, day.e0 - equity)
        day.worst = max(day.worst, loss)
        day.worst_w = max(day.worst_w, loss + sum(w.max_loss for w in self.working.values()))
        cap = self.limits.daily_cap
        if cap is not None and day.e0 - equity > cap + EPS:
            day.breach = True
        return point

    def start_day(self, prev_close_equity: float, deposits: float = 0.0) -> None:
        self.adjustments += deposits
        self._e0 = prev_close_equity + deposits

    def day_record(self, day: date) -> DayRecord:
        if not isinstance(day, date) or isinstance(day, datetime):
            raise ValueError("day must be a date")
        d = self._days.get(day) or _Day(e0=self._e0)
        return DayRecord(day, d.e0, d.halts, d.worst, d.worst_w, d.breach)
