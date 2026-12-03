"""Parser for RC / OptionT1 Telegram alerts: entries, exits, expiry resolution, exit linking.

Pure functions and frozen dataclasses; no I/O.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from desk.books.calendar import is_session

ET = ZoneInfo("America/New_York")
_SYMS = r"spxw?|xsp|ndx|rut|spy|qqq|iwm"
_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_WD = r"mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?"


@dataclass(frozen=True)
class EntryAlert:
    underlying: str
    right: Literal["C", "P"]
    short: float
    long: float
    expiry_rule: str
    credit: float | None
    flags: frozenset[str]


@dataclass(frozen=True)
class ExitAlert:
    scope: Literal["strikes", "underlying_side", "generic"]
    underlying: str | None
    right: str | None
    short: float | None
    long: float | None
    expiry_rule: str | None


@dataclass(frozen=True)
class OpenRef:
    key: str
    underlying: str
    right: str
    short: float
    long: float
    expiry: date
    opened_at: datetime


_ENTRY = re.compile(
    rf"sell\s+(?:({_SYMS})\s*)?\$?(\d{{3,5}}(?:\.\d)?)\s*([cp])\b.{{0,15}}?"
    rf"buy\s*(?:(?:{_SYMS})\s*)?\$?(\d{{3,5}}(?:\.\d)?)\s*([cp])\b",
    re.I | re.S,
)
_CREDIT = re.compile(
    r"collect\s*\$?\s*(\d+(?:\.\d+)?)(?:\s*(?:to|-)\s*\$?(\d+(?:\.\d+)?))?", re.I)
_EXPIRY = re.compile(
    rf"\bfor\s+(today|tomorrow|tmrw|\d{{1,2}}/\d{{1,2}}|{_WD})\b", re.I)
_FLAGS = {
    "double_size": re.compile(r"double\s+size", re.I),
    "dont_miss": re.compile(r"don['’]?t\s+miss", re.I),
    "high_risk": re.compile(r"high[\s-]+risk", re.I),
    "low_risk": re.compile(r"low[\s-]+risk", re.I),
}
_SIDE = r"(bear\s+call|bull\s+put)s?"
_STRIKES_EXIT = re.compile(
    rf"(?:\d{{1,3}}%\s+on|close)\s+(?:({_SYMS})\s+)?(\d{{3,5}}(?:\.\d)?)\s*/\s*(\d{{3,5}}(?:\.\d)?)\s+{_SIDE}\b",
    re.I,
)
_GENERIC_EXIT = re.compile(
    r"\b(?:book\s+(?:gains?|profits?)|take\s+(?:gains?|profits?|loss(?:es)?)"
    r"|close\s+(?:all|remaining|it|them|the\s+trade|positions?)"
    r"|exit\s+(?:all|now|the\s+trade|positions?))\b",
    re.I,
)
_SIDE_EXIT = re.compile(rf"\b({_SYMS})\s+{_SIDE}\b", re.I)
_SIDE_EXPIRY = re.compile(
    rf"^\W{{0,3}}(?:for\s+|exp(?:iry|iring)?\s+)?(today|tomorrow|tmrw|\d{{1,2}}/\d{{1,2}}|{_WD})\b", re.I)


def _norm_symbol(sym: str) -> str:
    sym = sym.upper()
    return "SPX" if sym.startswith("SPX") else sym


def _norm_expiry(raw: str) -> str:
    raw = raw.lower()
    if raw == "tmrw":
        return "tomorrow"
    if raw in ("today", "tomorrow") or "/" in raw:
        return raw
    for name in _WEEKDAYS:
        if name.startswith(raw[:3]):
            return name
    return raw


def _credit(text: str) -> float | None:
    m = _CREDIT.search(text)
    if not m:
        return None
    vals = []
    for g in (m.group(1), m.group(2)):
        if g is None:
            continue
        v = float(g)
        vals.append(v if ("." in g and v < 50) else v / 100.0)
    return round(min(vals), 4)


def parse(text: str) -> list[EntryAlert | ExitAlert]:
    found: list[tuple[int, EntryAlert | ExitAlert]] = []

    # entries
    matches = list(_ENTRY.finditer(text))
    for i, m in enumerate(matches):
        sym, k1, r1, k2, r2 = m.groups()
        short, long_ = float(k1), float(k2)
        right = r1.upper()
        if r1.upper() != r2.upper():
            continue
        if (right == "C" and long_ <= short) or (right == "P" and long_ >= short):
            continue
        if sym:
            und = _norm_symbol(sym)
        elif short > 2000:
            und = "SPX"
        else:
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        seg = text[m.end():end]
        ex = _EXPIRY.search(seg)
        flags = frozenset(f for f, rx in _FLAGS.items() if rx.search(seg))
        found.append((m.start(), EntryAlert(
            und, right, short, long_, _norm_expiry(ex.group(1)) if ex else "today",
            _credit(seg), flags)))

    # exits with explicit strikes
    masked = text
    for m in _STRIKES_EXIT.finditer(text):
        sym, k1, k2, side = m.groups()
        right = "C" if side.lower().startswith("bear") else "P"
        found.append((m.start(), ExitAlert(
            "strikes", _norm_symbol(sym) if sym else None, right,
            float(k1), float(k2), None)))
        masked = masked[:m.start()] + " " * (m.end() - m.start()) + masked[m.end():]

    # generic / underlying-side exit (first phrase only)
    g = _GENERIC_EXIT.search(masked)
    if g:
        s = _SIDE_EXIT.search(masked, g.start())
        if s:
            rest = masked[s.end():s.end() + 30]
            ex = _SIDE_EXPIRY.search(rest)
            found.append((g.start(), ExitAlert(
                "underlying_side", _norm_symbol(s.group(1)),
                "C" if s.group(2).lower().startswith("bear") else "P",
                None, None, _norm_expiry(ex.group(1)) if ex else None)))
        else:
            found.append((g.start(), ExitAlert("generic", None, None, None, None, None)))

    found.sort(key=lambda t: t[0])
    return [a for _, a in found]


def resolve_expiry(rule: str, received_at: datetime,
                   sessions: Callable[[date], bool] = is_session) -> date:
    local = received_at.astimezone(ET)
    day = local.date()
    after_close = local.hour >= 16
    rule = rule.lower()

    def next_after(d: date) -> date:
        d += timedelta(days=1)
        while not sessions(d):
            d += timedelta(days=1)
        return d

    if rule == "today":
        if not after_close and sessions(day):
            return day
        return next_after(day)
    if rule == "tomorrow":
        return next_after(day)
    if "/" in rule:
        mo, dd = (int(x) for x in rule.split("/"))
        d = date(day.year, mo, dd)
        if d < day - timedelta(days=30):
            d = date(day.year + 1, mo, dd)
        return d
    if rule in _WEEKDAYS:
        start = day + timedelta(days=1) if after_close else day
        cand = start + timedelta(days=(_WEEKDAYS.index(rule) - start.weekday()) % 7)
        while True:
            if sessions(cand):
                return cand
            prior = cand - timedelta(days=1)
            while not sessions(prior):
                prior -= timedelta(days=1)
            if prior >= start:
                return prior
            cand += timedelta(days=7)
    raise ValueError(f"unknown expiry rule: {rule!r}")


def link_exit(exit: ExitAlert, open_trades: list[OpenRef],
              received_at: datetime | None = None,
              sessions: Callable[[date], bool] = is_session) -> tuple[list[str], bool]:
    """Return (trade keys to close, inferred). Keys are sorted for determinism."""
    if exit.scope == "strikes":
        keys = [t.key for t in open_trades
                if t.short == exit.short and t.long == exit.long
                and (exit.right is None or t.right == exit.right)
                and (exit.underlying is None or t.underlying == exit.underlying)]
        return sorted(keys), False
    if exit.scope == "underlying_side":
        sel = [t for t in open_trades
               if t.underlying == exit.underlying and t.right == exit.right]
        rule = exit.expiry_rule
        if rule:
            if received_at is not None:
                want = resolve_expiry(rule, received_at, sessions)
                sel = [t for t in sel if t.expiry == want]
            elif "/" in rule:
                mo, dd = (int(x) for x in rule.split("/"))
                sel = [t for t in sel if (t.expiry.month, t.expiry.day) == (mo, dd)]
            elif rule in _WEEKDAYS:
                sel = [t for t in sel if t.expiry.weekday() == _WEEKDAYS.index(rule)]
            # today/tomorrow cannot be resolved without received_at: unfiltered
        return sorted(t.key for t in sel), False
    if not open_trades:
        return [], True
    latest = max(sorted(open_trades, key=lambda t: t.key), key=lambda t: t.opened_at)
    keys = [t.key for t in open_trades
            if t.underlying == latest.underlying and t.expiry == latest.expiry]
    return sorted(keys), True
