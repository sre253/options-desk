"""Agreement mode: an alert is tradeable only when the regex parser (desk.alerts_rc) and the
LLM extractor (desk.alerts_llm) both produced it. Everything else is a reason string for review.

Not wired into followers/recorder yet (separate decision).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace

from desk import alerts_rc
from desk.alerts_rc import EntryAlert, ExitAlert

Alert = EntryAlert | ExitAlert
LlmFn = Callable[[str], tuple[list[Alert], str]]
CREDIT_TOL = 0.005
_DATE = re.compile(r"(\d{1,2})/(\d{1,2})")


def _rule(r: str | None) -> str | None:
    """Compare dates by value: "12/03" and "12/3" are the same expiry."""
    if r is None:
        return None
    m = _DATE.fullmatch(r)
    return f"{int(m.group(1))}/{int(m.group(2))}" if m else r


def _same_spread(a: EntryAlert, b: EntryAlert) -> bool:
    return (a.underlying, a.right, a.short, a.long) == (b.underlying, b.right, b.short, b.long)


def entries_agree(a: EntryAlert, b: EntryAlert) -> bool:
    if not _same_spread(a, b) or _rule(a.expiry_rule) != _rule(b.expiry_rule):
        return False
    if ("am_settled" in a.flags) != ("am_settled" in b.flags):
        return False                # AM vs PM settlement is a different contract
    if a.credit is None or b.credit is None:
        return a.credit is None and b.credit is None
    return abs(a.credit - b.credit) <= CREDIT_TOL + 1e-9


def exits_agree(a: ExitAlert, b: ExitAlert) -> bool:
    if a.scope != b.scope:
        return False
    if a.scope == "strikes":
        if a.right != b.right:
            return False
        if a.right is None:         # side unknown: the strike order is unknown too
            if {a.short, a.long} != {b.short, b.long}:
                return False
        elif (a.short, a.long) != (b.short, b.long):
            return False
        # an underlying written by only one side narrows nothing the strikes don't already
        return a.underlying is None or b.underlying is None or a.underlying == b.underlying
    if a.scope == "underlying_side":
        return ((a.underlying, a.right, _rule(a.expiry_rule))
                == (b.underlying, b.right, _rule(b.expiry_rule)))
    return True


def parse_agreed(text: str, *, llm: LlmFn) -> tuple[list[Alert], list[str]]:
    """(alerts both parsers produced, in the regex parser's order; disagreement reasons).

    The regex parser's alert is the one returned (it carries the extra headline flags); a strikes
    exit whose underlying only the LLM wrote gets that underlying, so it never links wider.
    Reasons: llm_failed, llm_skipped, disagree_entry, regex_only_entry, llm_only_entry,
    disagree_exit, regex_only_exit, llm_only_exit."""
    rx = alerts_rc.parse(text)
    ll, status = llm(text)
    if status != "ok":
        reason = "llm_failed" if status == "llm_failed" else "llm_skipped"
        return [], ([reason] if rx or status == "llm_failed" else [])
    agreed: list[Alert] = []
    reasons: list[str] = []
    left = list(ll)
    for a in rx:
        same = exits_agree if isinstance(a, ExitAlert) else entries_agree
        hit = next((b for b in left if type(b) is type(a) and same(a, b)), None)
        if hit is not None:
            left.remove(hit)
            if isinstance(a, ExitAlert) and a.scope == "strikes" and a.underlying is None:
                a = replace(a, underlying=hit.underlying)   # never link wider than either read
            agreed.append(a)
            continue
        if isinstance(a, EntryAlert):
            near = next((b for b in left if isinstance(b, EntryAlert) and _same_spread(a, b)), None)
        else:
            near = next((b for b in left if isinstance(b, ExitAlert) and b.scope == a.scope), None)
        kind = "entry" if isinstance(a, EntryAlert) else "exit"
        if near is not None:
            left.remove(near)
            reasons.append(f"disagree_{kind}")
        else:
            reasons.append(f"regex_only_{kind}")
    for b in left:
        reasons.append("llm_only_entry" if isinstance(b, EntryAlert) else "llm_only_exit")
    return agreed, reasons
