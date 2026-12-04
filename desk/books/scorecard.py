"""The daily scorecard message (spec 6.8, milestone 2 Task 9), from book_days rows only.

Per account with a row on the day: the day's P&L, cumulative P&L since its first day, trades
(day and cumulative), wins/losses on the day and cap breaches (cumulative). Then each own
book's day P&L against t1_follow/10k and rc_follow/10k. Plain text, numbers only.
"""
from __future__ import annotations

from datetime import date

COMPARATORS = ("t1_follow/10k", "rc_follow/10k")
OWN_PREFIXES = ("rc_fade", "premium")


def _money(x: float) -> str:
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


def build(store, day: date) -> str:
    rows = store.book_days(day)
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["account"], []).append(r)
    today = {a: rs[-1] for a, rs in by.items() if rs[-1]["day"] == day.isoformat()}
    L = [f"options-desk books scorecard {day.isoformat()}", ""]
    if not today:
        return "\n".join(L + ["no book days recorded"])
    L.append("account: day P&L | cumulative since first day | trades day (total) | "
             "W/L day | breaches total")
    for a in sorted(today):
        rs, d = by[a], today[a]
        cum = round(sum(r["pnl"] or 0.0 for r in rs), 2)
        trades = sum(r["trades"] or 0 for r in rs)
        breaches = sum(r["breach"] or 0 for r in rs)
        L.append(f"{a}: {_money(d['pnl'] or 0.0)} | {_money(cum)} since {rs[0]['day']} | "
                 f"{d['trades']} ({trades}) | {d['wins']}/{d['losses']} | {breaches}")
    own = [a for a in sorted(today) if a.startswith(OWN_PREFIXES)]
    if own:
        L += ["", "Own books vs " + " and ".join(COMPARATORS) + " (day P&L, own minus comparator):"]
        for a in own:
            mine = today[a]["pnl"] or 0.0
            parts = []
            for c in COMPARATORS:
                if c in today:
                    theirs = today[c]["pnl"] or 0.0
                    parts.append(f"{c} {_money(theirs)} (diff {_money(round(mine - theirs, 2))})")
                else:
                    parts.append(f"{c} n/a")
            L.append(f"{a}: {_money(mine)} | " + " | ".join(parts))
    return "\n".join(L)
