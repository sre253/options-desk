"""Chart-setup backtest driver.

Usage:
    python scripts/backtest.py stage1                       # in-sample, every candidate
    python scripts/backtest.py stage2 [--rerun-reason TEXT] # held-out, run once
    python scripts/backtest.py combined                     # trim the passers as one book
    python scripts/backtest.py chart TICKER DAY SETUP       # render one example signal

Common flags: --fee-per-contract (0.03), --cache (data/history.db), --out (backtests/),
--tickers A,B,C (overrides data/watchlist.json), --earnings (data/earnings.csv),
--no-earnings (run without an earnings blackout; loud warning).
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from desk.backtest import run
from desk.backtest.calendar import EarningsCalendar, split_factor
from desk.backtest.fills import FillModel
from desk.backtest.metrics import Metrics, summarize
from desk.backtest.proof import (HELD_OUT, IN_SAMPLE, KIND, HeldOutAlreadyRun, Ledger,
                                 combined_trim, final_pass, guard_held_out, in_sample_pass,
                                 select_for_held_out, structure_of)
from desk.backtest.report import ReportRow, write_report
from desk.backtest.simulate import DEFAULT_EXIT_PARAMS
from desk.setups.candidates import enumerate_candidates, scan
from desk.ta.indicators import features

WARMUP_START = date(2023, 1, 1)  # sma200 is ready by IN_SAMPLE start (2024-02-01)
FULL = (IN_SAMPLE[0], HELD_OUT[1])


class CliError(Exception):
    """A user-facing error: printed to stderr, exit code 1."""


# ---- seams tests replace ------------------------------------------------------------------
def make_history(args):
    from desk.backtest.history import History
    from desk.broker.alpaca import AlpacaClient
    from desk.config import Settings

    Path(args.cache).parent.mkdir(parents=True, exist_ok=True)
    return History(AlpacaClient(Settings()), args.cache)


def candidates():
    return enumerate_candidates()


def data_end() -> date:
    """Yesterday: the cache never stores a partial current-day bar."""
    return date.today() - timedelta(days=1)


# ---- inputs -------------------------------------------------------------------------------
def load_tickers(args) -> list[str]:
    if args.tickers:
        return [t.strip().upper() for t in args.tickers.split(",") if t.strip()]
    path = Path(args.watchlist)
    if not path.exists():
        raise CliError(f"no tickers: {path} (watchlist) not found and --tickers not given; "
                       "run scripts/measure_liquidity.py first")
    tickers = json.loads(path.read_text()).get("in") or []
    if not tickers:
        raise CliError(f"no tickers: {path} (watchlist) has an empty 'in' list")
    return tickers


def load_earnings(args):
    if args.no_earnings:
        print("WARNING: --no-earnings: running WITHOUT an earnings blackout; single-stock "
              "results may include trades held through earnings", file=sys.stderr)
        return None
    path = Path(args.earnings)
    if not path.exists():
        raise CliError(f"earnings calendar {path} not found; run scripts/fetch_earnings.py "
                       "or pass --no-earnings")
    return EarningsCalendar.from_csv(str(path))


def build_context(args, tickers: list[str], earnings) -> tuple[run.Context, list[str]]:
    history = make_history(args)
    end = data_end()
    feats, raws, factors, ok = {}, {}, {}, []
    for t in tickers:
        adj = history.stock_bars(t, WARMUP_START, end, "all")
        raw = history.stock_bars(t, WARMUP_START, end, "raw")
        if adj.empty or raw.empty:
            print(f"warning: {t}: no stock bars, skipped", file=sys.stderr)
            continue
        feats[t], raws[t], factors[t] = features(adj), raw, split_factor(adj, raw)
        ok.append(t)
    if not ok:
        raise CliError("no stock bars for any ticker")
    ctx = run.Context(history, earnings, FillModel(fee_per_contract=args.fee_per_contract),
                      dict(DEFAULT_EXIT_PARAMS), feats, raws, factors)
    return ctx, ok


def settings_lines(args, tickers, earnings, stage: str, skips: Counter | None = None) -> dict:
    out = {"Stage": stage,
           "Fee per contract per leg per side": f"${args.fee_per_contract:.3f}",
           "Tickers": ", ".join(tickers),
           "Earnings blackout": "OFF (--no-earnings)" if earnings is None else args.earnings,
           "Data end": data_end().isoformat()}
    if skips:
        out["Skipped signals"] = ", ".join(f"{k}={v}" for k, v in sorted(skips.items()))
    return out


# ---- ledger helpers -----------------------------------------------------------------------
def _metrics(d: dict) -> Metrics:
    return Metrics(**{**d, "pnl_by_year": {int(k): v for k, v in d["pnl_by_year"].items()}})


def _latest(ledger: Ledger, stage: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for line in ledger._lines():
        if line.get("stage") == stage:
            out[line["candidate_id"]] = line
    return out


def _verdict(ok: bool, reasons: list[str]) -> str:
    if ok:
        return "PASS"
    if reasons == ["insufficient_evidence"]:
        return "insufficient evidence"
    return "FAIL: " + ", ".join(reasons)


def _out(args, name: str) -> Path:
    p = Path(args.out) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


# ---- subcommands --------------------------------------------------------------------------
def cmd_stage1(args, ledger: Ledger) -> int:
    tickers = load_tickers(args)
    earnings = load_earnings(args)
    ctx, tickers = build_context(args, tickers, earnings)
    cands = candidates()
    rows, all_skips = [], Counter()
    for i, c in enumerate(cands, 1):
        trades, skips = run.signal_level(c, tickers, *IN_SAMPLE, ctx)
        all_skips.update(skips)
        m = summarize(trades)
        structure = structure_of(c.setup)
        ok, reasons = in_sample_pass(m, KIND[structure])
        ledger.record("stage1", c, m, ok, reasons, note=json.dumps(dict(skips)))
        rows.append(ReportRow(c, structure, m, None, None, _verdict(ok, reasons)))
        print(f"[{i}/{len(cands)}] {c.id} {c.setup} n={m.n} win={m.win_rate:.0%} "
              f"{'PASS' if ok else 'fail'}", flush=True)
    path = _out(args, "report-stage1.md")
    write_report(path, rows, settings_lines(args, tickers, earnings, "1 (in-sample only)",
                                            all_skips))
    print(f"wrote {path}; {sum(r.verdict == 'PASS' for r in rows)} of {len(rows)} passed")
    return 0


def cmd_stage2(args, ledger: Ledger) -> int:
    stage1 = _latest(ledger, "stage1")
    if not stage1:
        raise CliError("no stage1 results in the ledger; run stage1 first")
    tickers = load_tickers(args)
    earnings = load_earnings(args)
    try:
        guard_held_out(ledger, args.rerun_reason)
    except HeldOutAlreadyRun:
        print("held-out already run; pass --rerun-reason TEXT to evaluate it again",
              file=sys.stderr)
        return 1
    by_id = {c.id: c for c in candidates()}
    results, is_metrics = [], {}
    for cid, line in stage1.items():
        if cid in by_id and line["metrics"] is not None:
            c, m = by_id[cid], _metrics(line["metrics"])
            is_metrics[cid] = m
            results.append((c, m, KIND[structure_of(c.setup)]))
    selected = sorted(select_for_held_out(results), key=lambda c: (c.setup, c.id))
    print(f"{len(selected)} candidates selected for the held-out window")

    ctx, tickers = build_context(args, tickers, earnings)
    rows = []
    try:
        for i, c in enumerate(selected, 1):
            structure = structure_of(c.setup)
            ho, _ = run.signal_level(c, tickers, *HELD_OUT, ctx)
            full, _ = run.signal_level(c, tickers, *FULL, ctx)
            m_ho, m_all = summarize(ho), summarize(full)
            dd = run.portfolio(full)
            ok, reasons = final_pass(m_all, m_ho, dd, KIND[structure])
            note = {"all_n": m_all.n, "all_pnl": m_all.pnl, "max_dd": dd.max_drawdown_frac,
                    "kill_switch_day": dd.kill_switch_day}
            ledger.record("stage2", c, m_ho, ok, reasons, note=json.dumps(note, default=str))
            rows.append(ReportRow(c, structure, is_metrics[c.id], m_ho, dd.max_drawdown_frac,
                                  _verdict(ok, reasons)))
            print(f"[{i}/{len(selected)}] {c.id} {c.setup} HO n={m_ho.n} "
                  f"win={m_ho.win_rate:.0%} {_verdict(ok, reasons)}", flush=True)
    finally:
        # Mark even if the run dies part-way: any held-out result seen counts as a look.
        ledger.mark_held_out([c.id for c in selected], args.rerun_reason)
    path = _out(args, "report-stage2.md")
    stage = "2 (held-out)" + (f"; rerun: {args.rerun_reason}" if args.rerun_reason else "")
    write_report(path, rows, settings_lines(args, tickers, earnings, stage))
    print(f"wrote {path}; {sum(r.verdict == 'PASS' for r in rows)} of {len(rows)} passed")
    return 0


def cmd_combined(args, ledger: Ledger) -> int:
    runs = [l for l in ledger._lines() if l.get("stage") == "held_out_run"]
    if not runs:
        raise CliError("no held-out run in the ledger; run stage2 first")
    stage2 = _latest(ledger, "stage2")
    by_id = {c.id: c for c in candidates()}
    passed = [stage2[cid] for cid in runs[-1]["candidate_ids"]
              if cid in stage2 and stage2[cid]["passed"] and cid in by_id]
    path = _out(args, "report-combined.md")
    lines = ["# Combined portfolio trim", "",
             f"- Fee per contract per leg per side: ${args.fee_per_contract:.3f}",
             f"- Window: {FULL[0]} to {FULL[1]}", f"- Stage-2 passers: {len(passed)}", ""]
    if not passed:
        lines += ["## Kept", "", "(none: no candidate passed stage 2)"]
        path.write_text("\n".join(lines) + "\n")
        print(f"wrote {path}; no stage-2 passers")
        return 0
    tickers = load_tickers(args)
    earnings = load_earnings(args)
    ctx, tickers = build_context(args, tickers, earnings)
    passers = []
    for line in passed:
        c = by_id[line["candidate_id"]]
        trades, _ = run.signal_level(c, tickers, *FULL, ctx)
        passers.append((c, trades, line["metrics"]["expectancy"]))
    kept = combined_trim(passers, run.portfolio)
    kept_ids = {c.id for c in kept}
    book = run.portfolio([t for c, ts, _ in passers if c.id in kept_ids for t in ts])

    def item(c, exp):
        return f"- {c.setup} [{'+'.join(c.filters) or 'none'}] {c.id} (HO expectancy ${exp:,.2f})"

    lines += ["## Kept", ""] + [item(c, e) for c, _, e in passers if c.id in kept_ids]
    lines += ["", "## Dropped", ""] + ([item(c, e) for c, _, e in passers if c.id not in kept_ids]
                                       or ["(none)"])
    lines += ["", "## Kept book ($500 start)", "",
              f"- Final equity: ${book.final_equity:,.2f}",
              f"- Max drawdown: {book.max_drawdown_frac * 100:.1f}%",
              f"- Kill switch: {book.kill_switch_day or 'never'}",
              f"- Trades taken: {book.taken}; blocked: "
              + (", ".join(f"{k}={v}" for k, v in sorted(book.blocked.items())) or "none")]
    path.write_text("\n".join(lines) + "\n")
    print(f"wrote {path}; kept {len(kept)} of {len(passers)}")
    return 0


def cmd_chart(args, ledger: Ledger) -> int:
    logging.getLogger("matplotlib.font_manager").setLevel(logging.WARNING)
    from desk import charts

    ticker, setup = args.ticker.upper(), args.setup
    try:
        day = date.fromisoformat(args.day)
    except ValueError:
        raise CliError(f"bad DAY {args.day!r}; use YYYY-MM-DD") from None
    cands = [c for c in candidates() if c.setup == setup and not c.filters]
    if not cands:
        raise CliError(f"unknown setup {setup!r}")
    adj = make_history(args).stock_bars(ticker, WARMUP_START, data_end(), "all")
    feats = features(adj)
    df = feats.loc[feats.index <= pd.Timestamp(day)]
    if df.empty or df.index[-1].date() != day:
        raise CliError(f"{ticker} has no bar on {day}")
    for c in cands:
        sigs = scan(df, ticker, c, start=len(df) - 1)
        if sigs:
            path = _out(args, f"charts/{ticker}-{setup}-{day.isoformat()}.png")
            charts.render(df, sigs[0], path)
            print(f"wrote {path} ({c.id}): {sigs[0].note}")
            return 0
    raise CliError(f"no {setup} signal for {ticker} on {day}")


# ---- entry point --------------------------------------------------------------------------
def parse_args(argv):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--fee-per-contract", type=float, default=0.03)
    common.add_argument("--cache", default="data/history.db")
    common.add_argument("--out", default="backtests/")
    common.add_argument("--tickers", help="comma-separated; overrides the watchlist")
    common.add_argument("--watchlist", default="data/watchlist.json")
    common.add_argument("--earnings", default="data/earnings.csv")
    common.add_argument("--no-earnings", action="store_true")

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stage1", parents=[common])
    s2 = sub.add_parser("stage2", parents=[common])
    s2.add_argument("--rerun-reason")
    sub.add_parser("combined", parents=[common])
    ch = sub.add_parser("chart", parents=[common])
    ch.add_argument("ticker")
    ch.add_argument("day")
    ch.add_argument("setup")
    return ap.parse_args(argv)


COMMANDS = {"stage1": cmd_stage1, "stage2": cmd_stage2, "combined": cmd_combined,
            "chart": cmd_chart}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ledger = Ledger(Path(args.out) / "ledger.jsonl")
    try:
        return COMMANDS[args.cmd](args, ledger)
    except CliError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
