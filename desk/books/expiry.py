"""The books' expiry resolution (X5): alerts_rc.resolve_alert_expiry, except that a dated
expiry written on a non-session day (a weekend or market holiday, e.g. "for 12/6" on a Sunday,
a typo for Monday) rolls to the next session day on or after it. The roll is accepted only when
the rolled date is on or after the trading day the alert belongs to (its posted ET date, or the
next session day when posted after that day's close or on a non-session day), and the contract
had not expired at receipt. A dated expiry on a past SESSION day still raises, and relative
rules (today, tomorrow, weekdays) are unchanged. v0.2 keeps resolve_alert_expiry as it is."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from desk.alerts_rc import resolve_alert_expiry
from desk.books.calendar import early_close, is_session
from desk.books.sim import ET


def written_date(rule: str | None, posted_at: datetime) -> date | None:
    """The date a dated rule ("12/6", "12/06") names, read on the posted ET date (the year as
    alerts_rc.resolve_expiry infers it), or None: not a dated rule, or not a real date."""
    if not rule or "/" not in rule:
        return None
    day = posted_at.astimezone(ET).date()
    try:
        mo, dd = (int(x) for x in rule.split("/"))
        d = date(day.year, mo, dd)
        if d < day - timedelta(days=30):
            d = date(day.year + 1, mo, dd)
    except ValueError:
        return None
    return d


def _close(day: date) -> time:
    return early_close(day) or time(16, 0)


def _on_or_after(d: date) -> date:
    while not is_session(d):
        d += timedelta(days=1)
    return d


def alert_day(posted_at: datetime) -> date:
    """The trading day an alert belongs to: its posted ET date if a session day posted before
    its close, else the next session day."""
    local = posted_at.astimezone(ET)
    day = local.date()
    if is_session(day) and local.time() < _close(day):
        return day
    return _on_or_after(day + timedelta(days=1))


def resolve_books_expiry(rule: str | None, posted_at: datetime,
                         read_at: datetime) -> tuple[date, date | None]:
    """(expiry, written): written is the date as written when it was rolled, else None.
    ValueError as resolve_alert_expiry when it cannot be resolved (or the roll is refused)."""
    written = written_date(rule, posted_at)
    if written is None or is_session(written):
        return resolve_alert_expiry(rule, posted_at, read_at), None
    rolled = _on_or_after(written)
    if rolled < alert_day(posted_at):
        raise ValueError(f"dated expiry already past: {rule!r}")
    local = read_at.astimezone(ET)
    if rolled < local.date() or (rolled == local.date() and local.time() >= _close(rolled)):
        raise ValueError("expired before receipt")
    return rolled, written
