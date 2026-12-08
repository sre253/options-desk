"""Pure entry/exit rules for the disciplined book. No I/O.

Positions are compared on the underlying, not the OCC root: SPX/SPXW -> SPX, NDX/NDXP -> NDX,
RUT/RUTW -> RUT, XSP -> XSP, ETFs as-is. So an SPX (AM) and an SPXW (PM) position at the same
strikes and expiry are the same underlying. Proposal.underlying and the losses_today keys use
the underlying name. Working close orders are ignored; only working entries count.
"""
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from desk.books.account import Position, SimAccount, parse_occ_schwab
from desk.books.calendar import Event, events_on, is_session
from desk.books.model import Quote
from desk.books.sim import ET, Leg

ROOT_TO_UNDERLYING = {"SPXW": "SPX", "NDXP": "NDX", "RUTW": "RUT"}
RELEASE_KINDS = {"CPI", "NFP", "PCE", "GDP"}


@dataclass(frozen=True)
class Proposal:
    ref: str
    underlying: str
    right: str          # "C" or "P"
    short: float
    long: float
    expiry: date
    legs: list[Leg]
    max_loss: float
    collateral: float
    is_0dte: bool
    # the other spreads of the same order, (right, short, long): an iron condor's call side.
    # Each is checked for overlap, widening and a closed side; max loss is the whole order's.
    also: tuple = ()


@dataclass(frozen=True)
class Decision:
    ok: bool
    reasons: tuple[str, ...]


def _et(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return now.astimezone(ET)


def underlying(root: str) -> str:
    return ROOT_TO_UNDERLYING.get(root, root)


def _shape(legs: list[Leg]):
    """(root, expiry, right, short strike, lo, hi) of a spread's legs."""
    parsed = [(parse_occ_schwab(leg.symbol), leg.side) for leg in legs]
    root, expiry, right, _ = parsed[0][0]
    strikes = [p[0][3] for p in parsed]
    short = next(p[0][3] for p in parsed if p[1] == "sell")
    return underlying(root), expiry, right, short, min(strikes), max(strikes)


def _shapes(legs: list[Leg]) -> list[tuple]:
    """One (underlying, expiry, right, short, lo, hi) per right: a spread gives one, an iron
    condor two."""
    by: dict[tuple, list] = {}
    for leg in legs:
        root, expiry, right, k = parse_occ_schwab(leg.symbol)
        by.setdefault((underlying(root), expiry, right), []).append((k, leg.side))
    out = []
    for (u, expiry, right), ks in by.items():
        strikes = [k for k, _ in ks]
        short = next((k for k, side in ks if side == "sell"), None)
        out.append((u, expiry, right, short, min(strikes), max(strikes)))
    return out


def _existing(account: SimAccount):
    """Per-right shapes and max losses of open positions and working entries."""
    for p in account.positions.values():
        yield _shapes(p.legs), p.max_loss
    for w in account.working.values():
        if w.order.purpose != "open":
            continue
        yield _shapes(w.order.legs), w.max_loss


def check_entry(account: SimAccount, proposal: Proposal, now: datetime,
                quotes: dict[str, Quote], events: list[Event],
                losses_today: dict[tuple[str, str], int]) -> Decision:
    et = _et(now)
    t = et.time()
    todays = events_on(et.date(), events)
    reasons: list[str] = []

    # owner 2026-12-08: no first-15-minutes block; entries are allowed from 09:30
    for e in todays:
        start = datetime.combine(e.day, e.time_et, ET) - timedelta(minutes=10)
        end = datetime.combine(e.day, e.time_et, ET) + timedelta(minutes=15)
        if start <= et <= end:
            reasons.append("event_window")
            break
    if any(e.kind == "FOMC" for e in todays) and t >= time(13, 45):
        reasons.append("fomc_after_1345")
    if proposal.is_0dte and t >= time(15, 0):
        reasons.append("0dte_after_1500")

    sides = ((proposal.right, proposal.short, proposal.long),) + tuple(proposal.also)
    overlap = widens = False
    open_ml = 0.0
    for shapes, ml in _existing(account):
        open_ml += ml
        for root, expiry, right, short, slo, shi in shapes:
            for p_right, p_short, p_long in sides:
                if (root, expiry, right) != (underlying(proposal.underlying), proposal.expiry,
                                             p_right):
                    continue
                lo, hi = min(p_short, p_long), max(p_short, p_long)
                if short == p_short:
                    overlap = True
                elif slo <= hi and lo <= shi:
                    widens = True
    if overlap:
        reasons.append("overlap_short_strike")
    if widens:
        reasons.append("widens_position")

    limits = account.limits
    if limits.per_trade is not None and proposal.max_loss > limits.per_trade:
        reasons.append("per_trade_cap")
    if limits.open_risk is not None and open_ml + proposal.max_loss > limits.open_risk:
        reasons.append("open_risk_cap")
    if not account.reserve_ok(proposal.max_loss, now, quotes):
        reasons.append("daily_cap")
    if any(losses_today.get((proposal.underlying, r), 0) >= 2 for r, _, _ in sides):
        reasons.append("side_closed_two_losses")
    if not account.can_afford(proposal.collateral):
        reasons.append("unaffordable")
    return Decision(not reasons, tuple(reasons))


def event_exit_due(position: Position, now: datetime, events: list[Event],
                   expected_move: float, spot: float | None, sessions=is_session) -> bool:
    """spot None/NaN (no live underlying quote): the distance test counts as met (fail safe)."""
    et = _et(now)
    today, t = et.date(), et.time()
    short = _shape(position.legs)[3]

    if any(e.kind == "FOMC" for e in events_on(today, events)) \
            and position.expiry == today and t >= time(14, 0):
        return True

    if t >= time(15, 45) and sessions(today):
        nxt = today + timedelta(days=1)
        while not sessions(nxt):
            nxt += timedelta(days=1)
        release = any(e.kind in RELEASE_KINDS for e in events_on(nxt, events))
        unknown = (spot is None or expected_move is None or math.isnan(spot)
                   or math.isnan(expected_move))
        if release and position.expiry >= nxt and (unknown or abs(short - spot) <= expected_move):
            return True
    return False
