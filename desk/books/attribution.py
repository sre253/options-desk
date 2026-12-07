"""Explains the P&L difference between a follower book and a disciplined book for one day.

Sign convention: differences are disciplined minus follower. follower_only holds the follower's
raw P&L on alerts only the follower filled; it enters total_diff as -follower_only.
Pure logic, no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass

from desk.alerts_rc import EntryAlert, parse
from desk.books.expiry import resolve_books_expiry
from desk.books.followers import AlertKey, alert_key
from desk.books.replay import BookResult

__all__ = ["AlertDiff", "Attribution", "Funnel", "attribute", "funnel", "reconcile"]


@dataclass(frozen=True)
class AlertDiff:
    key: AlertKey
    group: str                  # follower_only | disciplined_only | both_filled
    follower: float | None      # P&L, None if that book did not fill
    disciplined: float | None
    diff: float                 # contribution to total_diff


@dataclass(frozen=True)
class Attribution:
    follower_only: float        # follower's raw P&L (contributes -follower_only to total_diff)
    disciplined_only: float
    both_filled: float          # sum of (disciplined - follower)
    total_diff: float
    per_alert: list[AlertDiff]


@dataclass(frozen=True)
class Funnel:
    received: int
    supported: int
    affordable: int
    filled: int
    closed: int


def _pnls(res: BookResult, cutoff_marks: dict | None) -> dict[AlertKey, float]:
    """Per-trade P&L of the day. An open trade is (entry - mark) x 100 x qty minus commissions
    already paid; the mark is the cutoff mark, else the result's own final mark. A trade carried
    in from an earlier day counts only its day's share (less its P&L at that day's end)."""
    marks = res.open_marks if cutoff_marks is None else cutoff_marks
    out = {}
    for t in res.trades:
        pnl = t.pnl or 0.0
        if t.closed_at is None and t.key in marks:
            qty = res.open_qty.get(t.key, 1)
            last = res.open_marks.get(t.key, t.exit if t.exit is not None else t.entry)
            paid = (t.entry - last) * 100 * qty - pnl       # commissions already paid
            pnl = (t.entry - marks[t.key]) * 100 * qty - paid
        out[t.key] = round(pnl - (t.prev_pnl or 0.0), 2)
    return out


def attribute(follow: BookResult, disc: BookResult,
              cutoff_marks: dict[AlertKey, float] | None = None) -> Attribution:
    f, d = _pnls(follow, cutoff_marks), _pnls(disc, cutoff_marks)
    rows, fo, do, both = [], 0.0, 0.0, 0.0
    for key in sorted(set(f) | set(d)):
        if key in f and key in d:
            diff = d[key] - f[key]
            both += diff
            rows.append(AlertDiff(key, "both_filled", f[key], d[key], round(diff, 2)))
        elif key in f:
            fo += f[key]
            rows.append(AlertDiff(key, "follower_only", f[key], None, round(-f[key], 2)))
        else:
            do += d[key]
            rows.append(AlertDiff(key, "disciplined_only", None, d[key], d[key]))
    fo, do, both = round(fo, 2), round(do, 2), round(both, 2)
    return Attribution(fo, do, both, round(-fo + do + both, 2), rows)


def equity_change(res: BookResult) -> float:
    """The day's equity change: from the first mark, or from e0 (the previous day's end) when
    the book carried positions in."""
    if any(t.prev_pnl is not None for t in res.trades) and res.equity:
        return res.equity[-1].equity - res.day.e0
    if len(res.equity) >= 2:
        return res.equity[-1].equity - res.equity[0].equity
    return 0.0


def reconcile(follow: BookResult, disc: BookResult, attr: Attribution) -> tuple[float, float, bool]:
    """(equity diff, residual vs total_diff, pass). Tolerance is $0.01 per attributed trade."""
    eq = round(equity_change(disc) - equity_change(follow), 2)
    residual = round(eq - attr.total_diff, 2)
    tol = 0.01 * len(attr.per_alert)
    return eq, residual, abs(residual) <= round(tol, 2) + 1e-9


def funnel(result: BookResult, events, channel: str | None = None) -> Funnel:
    """Coverage for one account. received: distinct non-duplicate `new` events; supported:
    entry alerts with a resolvable expiry and a plausible credit; affordable: entries the book accepted (follow: not
    unaffordable; disciplined: governor accepted); filled; closed (closed or settled)."""
    seen, received, entries = set(), 0, set()
    for ev in sorted((e for e in events if e.kind == "new"
                      and (channel is None or e.channel == channel)),
                     key=lambda e: (e.read_at, e.id)):
        if (ev.channel, ev.message_id) in seen:
            continue
        seen.add((ev.channel, ev.message_id))
        received += 1
        n = 0
        for a in parse(ev.text):
            if not isinstance(a, EntryAlert):
                continue
            key = alert_key(ev.channel, ev.message_id, ev.id, n)
            n += 1
            if "credit_implausible" in a.flags:     # skipped by every book (R37)
                continue
            try:
                resolve_books_expiry(a.expiry_rule, ev.posted_at, ev.read_at)   # rolled (X5)
            except ValueError:
                continue
            entries.add(key)
    accepted = {r.key for r in result.decisions if r.accepted}
    new = [t for t in result.trades if t.prev_pnl is None]     # carried-in trades: not today's
    return Funnel(received, len(entries), len(entries & accepted), len(new),
                  sum(1 for t in new if t.closed_at is not None))
