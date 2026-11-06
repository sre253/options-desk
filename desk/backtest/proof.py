"""Proof bars, held-out discipline and the append-only candidate ledger."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

from desk.backtest.metrics import Metrics
from desk.backtest.run import PortfolioResult
from desk.backtest.simulate import TradeResult
from desk.setups.candidates import Candidate

IN_SAMPLE = (date(2024, 2, 1), date(2025, 12, 31))
HELD_OUT = (date(2026, 1, 1), date(2026, 10, 31))
MIN_TRADES_TOTAL = 30
MIN_TRADES_HELD_OUT = 10
MIN_TRADES_IN_SAMPLE = 20
WIN_BAR = {"credit": 0.65, "debit": 0.45}
KIND = {"put_credit": "credit", "call_credit": "credit", "iron_condor": "credit",
        "call_debit": "debit", "put_debit": "debit", "stock_long": "debit"}

STRUCTURE_OF = {
    "double_bottom": "put_credit", "triple_bottom": "put_credit", "range_floor": "put_credit",
    "hammer_support": "put_credit", "bb_lower": "put_credit", "golden_cross": "put_credit",
    "double_top": "call_credit", "triple_top": "call_credit", "range_ceiling": "call_credit",
    "star_resistance": "call_credit", "bb_upper": "call_credit", "death_cross": "call_credit",
    "range_condor": "iron_condor",
    "breakout_up": "call_debit", "cup_handle": "call_debit",
    "breakdown": "put_debit",
}


_VEHICLE_STRUCTURE = {"stock": "stock_long", "call_spread": "call_debit", "put_wide": "put_credit"}


def structure_of(setup_name: str, vehicle: str = "option") -> str:
    return _VEHICLE_STRUCTURE.get(vehicle) or STRUCTURE_OF[setup_name]


class HeldOutAlreadyRun(RuntimeError):
    pass


def in_sample_pass(m: Metrics, kind: str) -> tuple[bool, list[str]]:
    reasons = []
    if m.n < MIN_TRADES_IN_SAMPLE:
        reasons.append("few_trades")
    if m.win_rate < WIN_BAR[kind]:
        reasons.append("win_rate")
    if not m.pnl > 0:
        reasons.append("pnl")
    if not m.pnl_by_year.get(2024, 0.0) > 0:
        reasons.append("pnl_2024")
    if not m.pnl_by_year.get(2025, 0.0) > 0:
        reasons.append("pnl_2025")
    return not reasons, reasons


def select_for_held_out(results: list[tuple[Candidate, Metrics, str]]) -> list[Candidate]:
    """One in-sample passer per (setup, filters, vehicle): best expectancy, ties to lower id."""
    best: dict[tuple, tuple[Candidate, Metrics]] = {}
    for cand, m, kind in results:
        if not in_sample_pass(m, kind)[0]:
            continue
        key = (cand.setup, cand.filters, cand.vehicle)
        cur = best.get(key)
        if cur is None or (-m.expectancy, cand.id) < (-cur[1].expectancy, cur[0].id):
            best[key] = (cand, m)
    return [c for c, _ in best.values()]


def final_pass(m_all: Metrics, m_ho: Metrics, dd: PortfolioResult,
               kind: str) -> tuple[bool, list[str]]:
    if m_ho.n < MIN_TRADES_HELD_OUT:
        return False, ["insufficient_evidence"]
    reasons = []
    if m_all.n < MIN_TRADES_TOTAL:
        reasons.append("few_trades")
    if m_ho.win_rate < WIN_BAR[kind]:
        reasons.append("win_rate")
    if not m_ho.pnl > 0:
        reasons.append("pnl")
    if not m_all.pnl > 0:
        reasons.append("pnl_all")
    if dd.kill_switch_day is not None:
        reasons.append("kill_switch")
    return not reasons, reasons


def combined_trim(passers: list[tuple[Candidate, list[TradeResult], float]],
                  run_portfolio: Callable[[list[TradeResult]], PortfolioResult]) -> list[Candidate]:
    """Drop the lowest held-out-expectancy candidate until the merged book avoids the kill switch."""
    keep = list(passers)
    while keep:
        merged = [t for _, trades, _ in keep for t in trades]
        if run_portfolio(merged).kill_switch_day is None:
            break
        keep.remove(min(keep, key=lambda p: (p[2], p[0].id)))
    return [c for c, _, _ in keep]


class Ledger:
    """Append-only JSONL log of every candidate tried."""

    def __init__(self, path):
        self.path = Path(path)

    def _append(self, obj: dict) -> None:
        obj = {"ts": datetime.now(timezone.utc).isoformat(), **obj}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(obj, default=str) + "\n")

    def _lines(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(x) for x in self.path.read_text().splitlines() if x.strip()]

    def record(self, stage: str, candidate: Candidate, metrics: Metrics | None,
               passed: bool, reasons: list[str], note: str = "") -> None:
        self._append({"stage": stage, "candidate_id": candidate.id, "setup": candidate.setup,
                      "vehicle": candidate.vehicle, "filters": list(candidate.filters),
                      "params": dict(candidate.params),
                      "metrics": asdict(metrics) if metrics is not None else None,
                      "passed": passed, "reasons": list(reasons), "note": note})

    def record_settings(self, stage: str, settings: dict) -> None:
        self._append({"stage": stage, **settings})

    def latest(self, stage: str) -> dict | None:
        lines = [l for l in self._lines() if l.get("stage") == stage]
        return lines[-1] if lines else None

    def held_out_done(self) -> bool:
        return any(l.get("stage") == "held_out_run" for l in self._lines())

    def mark_held_out(self, candidate_ids: list[str], rerun_reason: str | None) -> None:
        self._append({"stage": "held_out_run", "candidate_ids": list(candidate_ids),
                      "rerun_reason": rerun_reason})


def guard_held_out(ledger: Ledger, rerun_reason: str | None, *others: Ledger) -> None:
    """Refuse a second held-out evaluation unless a reason is given (and record it).

    The held-out window counts as seen if any of the given ledgers records a run.
    """
    ledgers = (ledger, *others)
    if not any(l.held_out_done() for l in ledgers):
        return
    if not rerun_reason:
        raise HeldOutAlreadyRun("held-out window already evaluated; a rerun_reason is required")
    for l in ledgers:
        l._append({"stage": "held_out_rerun_approved", "rerun_reason": rerun_reason})
