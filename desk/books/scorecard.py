"""The daily scorecard message (spec 6.8, milestone 2 Task 9), from book_days rows only.

Phone layout (owner, 2026-12-07). Per 10k account with a row on the day: the day's P&L (realised
plus marked, i.e. trades still open at their last mark), per DAY (X4: a trade
carried across days counts its P&L less its P&L at the previous day's end, so its daily shares
sum to its final P&L), cumulative realised P&L since its first day with the cumulative marked
total beside it, trades (day and cumulative), wins/losses on
the day and cap breaches (cumulative). Then each own book's realised day P&L against
t1_follow/10k and rc_follow/10k. Then, from book_carry, each account's positions carried out of
the day: "carried: N open, marked $X" (their P&L since entry at the last mark). Plain text,
numbers only.
"""
from __future__ import annotations

import sqlite3
from datetime import date

COMPARATORS = ("t1_follow/10k", "rc_follow/10k")
OWN_PREFIXES = ("rc_fade", "premium")


def money(x: float) -> str:
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


_money = money


def _real(r: dict) -> float:
    v = r.get("realised")
    return float(r["pnl"] or 0.0) if v is None else float(v)


def _marked(r: dict) -> float:
    return float(r.get("marked") or 0.0)


FOLLOW_PREFIXES = ("rc_follow", "t1_follow")
DISCIPLINED_PREFIXES = ("rc_disciplined", "t1_disciplined")
MAIN, SMALL = "10k", "1k"        # the phone view: 10k books in full, 1k on one line, others dropped


def header(day: date) -> str:
    return f"📊 Books · {day:%a %b} {day.day}"


def _short(d: str) -> str:
    x = date.fromisoformat(d)
    return f"{x:%b} {x.day}"


def _block(name: str, rs: list[dict], d: dict) -> list[str]:
    real, marked = _real(d), _marked(d)
    L = [f"{name}  {money(round(real + marked, 2))}"]
    trades = d["trades"] or 0
    L.append(f"  {trades} trade{'s' if trades != 1 else ''} · {d['wins']}W {d['losses']}L"
             if trades else "  no trades")
    if marked:
        L.append(f"  of which open {money(marked)}")
    cum = round(sum(_real(r) + _marked(r) for r in rs), 2)
    if len(rs) > 1 and cum != round(real + marked, 2):
        L.append(f"  since {_short(rs[0]['day'])}: {money(cum)}")
    if d["breach"]:
        L.append(f"  ⚠ {d['breach']} cap breach{'es' if d['breach'] != 1 else ''}")
    return L


def build(store, day: date) -> str:
    """Phone layout (owner, 2026-12-07): short lines, one block per 10k book (follow books always,
    others only when they traded or hold P&L), idle books on one line, 1k books on one line,
    no-limit copies left out, then positions carried overnight."""
    rows = store.book_days(day)
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["account"], []).append(r)
    today = {a: rs[-1] for a, rs in by.items() if rs[-1]["day"] == day.isoformat()}
    L = [header(day), ""]
    if not today:
        return "\n".join(L + ["no book days recorded"])
    main = {a.split("/")[0]: a for a in today if a.endswith("/" + MAIN)}
    sections = (("FOLLOW", FOLLOW_PREFIXES, True), ("OWN", OWN_PREFIXES, False),
                ("DISCIPLINED", DISCIPLINED_PREFIXES, False))
    for title, prefixes, always in sections:
        names = sorted(n for n in main if n.startswith(prefixes))
        if not names:
            continue
        active = [n for n in names if always or today[main[n]]["trades"]
                  or _real(today[main[n]]) or _marked(today[main[n]])]
        idle = [n for n in names if n not in active]
        L.append(title)
        for n in active:
            L += _block(n, by[main[n]], today[main[n]])
        if idle:
            L.append("No trades: " + ", ".join(idle))
        L.append("")
    carried = {a: rs for a, rs in _carried(store, day).items() if a.endswith("/" + MAIN)}
    if carried:
        L.append("OPEN OVERNIGHT")
        for a, rs in sorted(carried.items()):
            marked = round(sum(r.get("prev_pnl") or 0.0 for r in rs), 2)
            L.append(f"{a.split('/')[0]}: {len(rs)} open, {money(marked)}")
        L.append("")
    small = [(a.split("/")[0], round(_real(d) + _marked(d), 2)) for a, d in sorted(today.items())
             if a.endswith("/" + SMALL) and (d["trades"] or _real(d) or _marked(d))]
    if small:
        L.append("1K ACCOUNTS")
        L += [f"{n}  {money(v)}" for n, v in small]
    return "\n".join(L).rstrip()


def _carried(store, day: date) -> dict:
    """account -> its book_carry rows of the day (none: an old store without the table)."""
    try:
        return {a: rs for a, rs in store.carry(day).items() if rs}
    except (AttributeError, sqlite3.OperationalError):
        return {}
