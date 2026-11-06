"""Markdown report the owner reads."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from desk.backtest import limits
from desk.backtest.limits import NOTIONAL_START, OWNER_EQUITY
from desk.backtest.metrics import Metrics
from desk.backtest.proof import HELD_OUT, IN_SAMPLE
from desk.backtest.run import PortfolioResult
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
    owner_view: str = ""  # owner_view() of the row's trades replayed at the owner's equity


def stale_exit_share(trades: list[TradeResult]) -> float | None:
    return sum(t.exit_stale for t in trades) / len(trades) if trades else None


def top_skips(skips: Counter, k: int = 3) -> str:
    ranked = sorted(skips.items(), key=lambda kv: (-kv[1], kv[0]))[:k]
    return ", ".join(f"{r}={n}" for r, n in ranked)


def owner_view(p: PortfolioResult) -> str:
    """Trades taken vs too big for the account (per-trade limit or cash), and % return."""
    unaffordable = p.blocked.get("unaffordable", 0) + p.blocked.get("cash_limit", 0)
    return f"{p.taken} taken / {unaffordable} unaffordable, {p.return_pct:+.1%}"


def _m(m: Metrics | None) -> list[str]:
    if m is None:
        return [DASH] * 6
    ret = DASH if m.return_pct is None else f"{m.return_pct:+.1%}"
    return [str(m.n), f"{m.win_rate * 100:.0f}%", f"${m.pnl:,.0f}", f"{m.avg_r:+.2f}R",
            f"{m.median_r:+.2f}R", ret]


def _cell(x: str) -> str:
    return x.replace("|", "\\|")


def _limits_line() -> str:
    names = ("PER_TRADE", "OPEN_RISK", "DAILY_LOSS", "KILL_FRAC", "PER_TICKER")
    return "- Limits: " + ", ".join(f"{n} {getattr(limits, n):.0%}" for n in names)


def write_report(path, rows: list[ReportRow], settings: dict,
                 notional: float = NOTIONAL_START, owner_equity: float = OWNER_EQUITY) -> None:
    """Window metrics are summed over the candidate's trades at natural size; % return
    replays them through the portfolio at `notional`, the owner view at `owner_equity`."""
    lines = [
        "# Chart-setup backtest report", "",
        f"- IN_SAMPLE: {IN_SAMPLE[0]} to {IN_SAMPLE[1]}",
        f"- HELD_OUT: {HELD_OUT[0]} to {HELD_OUT[1]}",
        "- Trades are assigned to windows by entry date; in-sample trades entered late in "
        "Dec 2025 may exit on Jan 2026 prices.",
        _limits_line() + " (fractions of current equity)",
        "- P&L ($) = every signal at natural size with no portfolio limits; % return = the "
        "notional book with all limits, compounding — the two can differ in sign.",
        f"- NOTIONAL_START: ${notional:,.0f}",
        f"- OWNER_EQUITY: ${owner_equity:,.0f}",
    ]
    lines += [f"- {k}: {v}" for k, v in settings.items()]
    header = ["Setup", "Vehicle", "Filters", "Params", "Structure",
              "IS n", "IS win%", "IS P&L", "IS avg R", "IS median R", "IS % return (notional)",
              "HO n", "HO win%", "HO P&L", "HO avg R", "HO median R", "HO % return (notional)",
              f"${owner_equity / 1000:g}k view", "Max DD %", "Stale exits", "Top skips",
              "Verdict"]
    lines += [f"- Candidates tried: {len(rows)}", "",
              "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for r in rows:
        c = r.candidate
        dd = DASH if r.max_dd is None else f"{r.max_dd * 100:.1f}%"
        stale = DASH if r.stale_exit_share is None else f"{r.stale_exit_share * 100:.0f}%"
        cells = [c.setup, c.vehicle, "+".join(c.filters) or "none",
                 ", ".join(f"{k}={v}" for k, v in c.params) or "none", r.structure,
                 *_m(r.in_sample), *_m(r.held_out), r.owner_view or DASH, dd, stale,
                 r.top_skips or DASH, r.verdict]
        lines.append("| " + " | ".join(_cell(str(x)) for x in cells) + " |")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
