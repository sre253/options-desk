"""Simulated fill model and marks shared by every paper book. Pure functions, no I/O."""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Callable, Literal
from zoneinfo import ZoneInfo

from desk.books.calendar import early_close, is_session, next_session
from desk.books.model import Quote, is_live

ET = ZoneInfo("America/New_York")
OPEN = time(9, 30)
CLOSE = time(16, 0)
EPS = 1e-9


@dataclass(frozen=True)
class Leg:
    symbol: str
    side: Literal["sell", "buy"]
    qty: int = 1


@dataclass(frozen=True)
class Order:
    id: str
    account: str
    legs: list[Leg]
    limit: float
    is_credit: bool
    created_at: datetime
    deadline: datetime
    purpose: Literal["open", "close"]
    ref: str
    any_hours: bool = False     # R43: t1_follow orders may fill outside regular hours


def settlement_time(day) -> datetime:
    """A day's settlement time: its close (early close honoured) + 15 min."""
    return datetime.combine(day, early_close(day) or CLOSE, ET) + timedelta(minutes=15)


def combo_quote(legs: list[Leg], quotes: dict[str, Quote],
                *, credit: bool | None = None) -> tuple[float, float] | None:
    """(bid, ask) of the combo; credit orientation unless the buys outweigh the sells."""
    qs = []
    for leg in legs:
        quote = quotes.get(leg.symbol)
        if quote is None:
            return None
        qs.append((leg, quote))
    if credit is None:
        sell_mid = sum(l.qty * (x.bid + x.ask) / 2 for l, x in qs if l.side == "sell")
        buy_mid = sum(l.qty * (x.bid + x.ask) / 2 for l, x in qs if l.side == "buy")
        credit = sell_mid >= buy_mid
    near, far = ("sell", "buy") if credit else ("buy", "sell")
    bid = (sum(l.qty * x.bid for l, x in qs if l.side == near)
           - sum(l.qty * x.ask for l, x in qs if l.side == far))
    ask = (sum(l.qty * x.ask for l, x in qs if l.side == near)
           - sum(l.qty * x.bid for l, x in qs if l.side == far))
    return bid, ask


def _check_f(f: float) -> None:
    if not 0 <= f <= 1:
        raise ValueError(f"improvement fraction must be in [0, 1], got {f}")


def is_regular_hours(ts: datetime, sessions: Callable = is_session) -> bool:
    """True if ts falls in 09:30 to 16:00 ET (early close honoured) on a session day."""
    if ts.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    local = ts.astimezone(ET)
    day = local.date()
    if not sessions(day):
        return False
    close = early_close(day) or CLOSE
    return OPEN <= local.timetz().replace(tzinfo=None) < close


def executable_credit(bid: float, ask: float, f: float = 0.5) -> float:
    _check_f(f)
    return bid + f * (ask - bid)


def executable_debit(bid: float, ask: float, f: float = 0.5) -> float:
    _check_f(f)
    return ask - f * (ask - bid)


def legs_live(order: Order, now: datetime, quotes: dict[str, Quote],
              delay_s: float = 2.0, max_age_s: float = 5.0) -> bool:
    """R33: now is at least submission + delay and every leg's quote is live at now (observed
    within max_age_s) and was observed at or after submission + delay."""
    earliest = order.created_at + timedelta(seconds=delay_s)
    if now < earliest:
        return False
    for leg in order.legs:
        quote = quotes.get(leg.symbol)
        if not is_live(quote, now, max_age_s) or quote.last_seen < earliest:
            return False
    return True


def try_fill(order: Order, now: datetime, quotes: dict[str, Quote],
             delay_s: float = 2.0, max_age_s: float = 5.0, f: float = 0.5,
             sessions: Callable = is_session) -> float | None:
    """Fill price (the limit) or None. `quotes` holds the latest observed quote per symbol at now.
    Every leg's quote must be live at now (observed within max_age_s) and observed at or after
    submission + delay; the exchange quoteTime may be older (a quiet leg). Regular hours only
    (R16) unless the order is `any_hours` (R43, t1_follow)."""
    _check_f(f)
    if now > order.deadline:
        return None
    if not order.any_hours and not is_regular_hours(now, sessions):
        return None
    if not legs_live(order, now, quotes, delay_s, max_age_s):
        return None
    cq = combo_quote(order.legs, quotes, credit=order.is_credit)
    if cq is None:
        return None
    bid, ask = cq
    if ask < bid:
        return None
    if order.is_credit:
        ok = executable_credit(bid, ask, f) >= order.limit - EPS
    else:
        ok = executable_debit(bid, ask, f) <= order.limit + EPS
    return order.limit if ok else None


def mark_to_close(legs: list[Leg], quotes: dict[str, Quote], now: datetime,
                  max_age_s: float = 5.0) -> tuple[float | None, bool]:
    """Natural cost to close an open position (sell legs at ask, buy legs at bid) and a stale flag."""
    cost = 0.0
    stale = False
    for leg in legs:
        quote = quotes.get(leg.symbol)
        if quote is None:
            return None, True
        if not is_live(quote, now, max_age_s):
            stale = True
        cost += leg.qty * (quote.ask if leg.side == "sell" else -quote.bid)
    return cost, stale


def entry_deadline(received_at: datetime, sessions: Callable = is_session,
                   minutes: int = 10) -> datetime:
    """received_at + minutes during regular hours, else next regular open + minutes."""
    if received_at.tzinfo is None:
        raise ValueError("received_at must be timezone-aware")
    local = received_at.astimezone(ET)
    day = local.date()
    if is_regular_hours(local, sessions):
        return local + timedelta(minutes=minutes)
    if sessions(day) and local.timetz().replace(tzinfo=None) < OPEN:
        return datetime.combine(day, OPEN, tzinfo=ET) + timedelta(minutes=minutes)
    return (datetime.combine(_next_session_day(day, sessions), OPEN, tzinfo=ET)
            + timedelta(minutes=minutes))


DECISION = time(9, 30)      # owner 2026-12-08: the open (R42 had 09:45)


def _next_session_day(day, sessions: Callable):
    nxt = day
    while True:
        nxt = next_session(nxt)
        if sessions(nxt):
            return nxt


def held_until(received_at: datetime, sessions: Callable = is_session) -> datetime | None:
    """R42 (amended 2026-12-08): t1_disciplined decides an entry received before 09:30 ET of a
    session day (pre-open), or after that session's close, overnight or on a non-session day, at
    09:30 ET of the next session. None: received 09:30 to the close, decided at receipt."""
    if received_at.tzinfo is None:
        raise ValueError("received_at must be timezone-aware")
    local = received_at.astimezone(ET)
    day = local.date()
    t = local.timetz().replace(tzinfo=None)
    if sessions(day):
        if t < DECISION:
            return datetime.combine(day, DECISION, tzinfo=ET)
        if t < (early_close(day) or CLOSE):
            return None
    return datetime.combine(_next_session_day(day, sessions), DECISION, tzinfo=ET)
