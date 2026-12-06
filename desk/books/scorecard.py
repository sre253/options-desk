"""The daily scorecard message (spec 6.8, milestone 2 Task 9), from book_days rows only.

Per account with a row on the day: the day's realised P&L (closed trades) and marked P&L
(trades still open at the replay end, at their last mark: unrealised), per DAY (X4: a trade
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


def build(store, day: date) -> str:
    rows = store.book_days(day)
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["account"], []).append(r)
    today = {a: rs[-1] for a, rs in by.items() if rs[-1]["day"] == day.isoformat()}
    L = [f"options-desk books scorecard {day.isoformat()}", ""]
    if not today:
        return "\n".join(L + ["no book days recorded"])
    L.append("account: day realised · day marked (unrealised) | cumulative realised (marked "
             "total) since first day | trades day (total) | W/L day | breaches total")
    for a in sorted(today):
        rs, d = by[a], today[a]
        cum = round(sum(_real(r) for r in rs), 2)
        cum_marked = round(sum(_marked(r) for r in rs), 2)
        trades = sum(r["trades"] or 0 for r in rs)
        breaches = sum(r["breach"] or 0 for r in rs)
        L.append(f"{a}: {money(_real(d))} · marked {money(_marked(d))} | {money(cum)} "
                 f"(marked {money(cum_marked)}) since {rs[0]['day']} | {d['trades']} ({trades}) "
                 f"| {d['wins']}/{d['losses']} | {breaches}")
    own = [a for a in sorted(today) if a.startswith(OWN_PREFIXES)]
    if own:
        L += ["", "Own books vs " + " and ".join(COMPARATORS)
              + " (day realised P&L, own minus comparator; own marked beside):"]
        for a in own:
            mine = _real(today[a])
            parts = []
            for c in COMPARATORS:
                if c in today:
                    theirs = _real(today[c])
                    parts.append(f"{c} {money(theirs)} (diff {money(round(mine - theirs, 2))})")
                else:
                    parts.append(f"{c} n/a")
            L.append(f"{a}: {money(mine)} (marked {money(_marked(today[a]))}) | "
                     + " | ".join(parts))
    carried = _carried(store, day)
    if carried:
        L += ["", "Carried to the next session (open positions, marked since entry):"]
        for a, rows in sorted(carried.items()):
            marked = round(sum(r.get("prev_pnl") or 0.0 for r in rows), 2)
            L.append(f"{a} carried: {len(rows)} open, marked {money(marked)}")
    return "\n".join(L)


def _carried(store, day: date) -> dict:
    """account -> its book_carry rows of the day (none: an old store without the table)."""
    try:
        return {a: rs for a, rs in store.carry(day).items() if rs}
    except (AttributeError, sqlite3.OperationalError):
        return {}
