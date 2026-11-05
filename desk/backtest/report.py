"""Markdown report the owner reads."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from desk.backtest.metrics import Metrics
from desk.backtest.proof import HELD_OUT, IN_SAMPLE
from desk.backtest.simulate import TradeResult
from desk.setups.candidates import Candidate

DASH = "—"


@dataclass(frozen=True)
class ReportRow:
    candidate: Candidate
    structure: str
    in_sample: Metrics
    held_out: Metrics | None
    max_dd: float | None  # fraction of peak equity
    verdict: str  # PASS | FAIL: reasons | insufficient evidence
    stale_exit_share: float | None = None  # share of the row's trades that exited on a stale day
    top_skips: str = ""  # the 3 most common skip reasons, e.g. "no_strike=12, over_cap=3"


def stale_exit_share(trades: list[TradeResult]) -> float | None:
    return sum(t.exit_stale for t in trades) / len(trades) if trades else None


def top_skips(skips: Counter, k: int = 3) -> str:
    ranked = sorted(skips.items(), key=lambda kv: (-kv[1], kv[0]))[:k]
    return ", ".join(f"{r}={n}" for r, n in ranked)


def _m(m: Metrics | None) -> list[str]:
    if m is None:
        return [DASH, DASH, DASH]
    return [str(m.n), f"{m.win_rate * 100:.0f}%", f"${m.pnl:,.0f}"]


def write_report(path, rows: list[ReportRow], settings: dict) -> None:
    lines = [
        "# Chart-setup backtest report", "",
        f"- IN_SAMPLE: {IN_SAMPLE[0]} to {IN_SAMPLE[1]}",
        f"- HELD_OUT: {HELD_OUT[0]} to {HELD_OUT[1]}",
        "- Trades are assigned to windows by entry date; in-sample trades entered late in "
        "Dec 2025 may exit on Jan 2026 prices.",
    ]
    lines += [f"- {k}: {v}" for k, v in settings.items()]
    lines += [f"- Candidates tried: {len(rows)}", "",
              "| Setup | Filters | Params | Structure | IS n | IS win% | IS P&L "
              "| HO n | HO win% | HO P&L | Max DD % | Stale exits | Top skips | Verdict |",
              "|" + "---|" * 14]
    for r in rows:
        c = r.candidate
        dd = DASH if r.max_dd is None else f"{r.max_dd * 100:.1f}%"
        stale = DASH if r.stale_exit_share is None else f"{r.stale_exit_share * 100:.0f}%"
        cells = [c.setup, "+".join(c.filters) or "none",
                 ", ".join(f"{k}={v}" for k, v in c.params), r.structure,
                 *_m(r.in_sample), *_m(r.held_out), dd, stale, r.top_skips or DASH, r.verdict]
        lines.append("| " + " | ".join(cells) + " |")
    Path(path).write_text("\n".join(lines) + "\n")
