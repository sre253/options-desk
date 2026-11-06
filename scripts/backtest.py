"""Chart-setup backtest driver.

Usage:
    python scripts/backtest.py stage1                       # in-sample, every candidate
    python scripts/backtest.py stage2 [--rerun-reason TEXT] # held-out, run once
    python scripts/backtest.py combined                     # trim the passers as one book
    python scripts/backtest.py chart TICKER DAY SETUP       # render one example signal

Common flags: --fee-per-contract (0.03), --cache (data/history.db), --out (backtests/),
--notional (25000: the equity trades are sized and replayed at),
--owner-equity (2000: the owner's account, for the "$2k view" column),
--tickers A,B,C (overrides data/watchlist.json), --earnings (data/earnings.csv),
--no-earnings (run without an earnings blackout; loud warning),
--held-out-marker (data/held_out.jsonl: records every held-out look, whatever --out is).

stage2 refuses to run (exit 1) if its tickers, fee, earnings calendar, git commit, limits,
notional or owner equity differ from the latest stage1 settings, unless --rerun-reason is
given; combined does the same for limits, notional and owner equity. Both load data only
through stage1's data end, so a later run sees the same history.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from desk.backtest import limits, run
from desk.backtest.calendar import ETFS, EarningsCalendar, split_factor
from desk.backtest.fills import FillModel
from desk.backtest.metrics import Metrics, summarize
from desk.backtest.proof import (HELD_OUT, IN_SAMPLE, KIND, HeldOutAlreadyRun, Ledger,
                                 combined_trim, final_pass, guard_held_out, in_sample_pass,
                                 select_for_held_out, structure_of)
from desk.backtest.report import (ReportRow, owner_view, stale_exit_share, top_skips,
                                  write_report)
from desk.backtest.simulate import DEFAULT_EXIT_PARAMS
from desk.setups.candidates import enumerate_candidates, mirror_candidates, scan
from desk.ta.indicators import features

WARMUP_START = date(2023, 1, 1)  # sma200 is ready by IN_SAMPLE start (2024-02-01)
FULL = (IN_SAMPLE[0], HELD_OUT[1])
HELD_OUT_MARKER = "data/held_out.jsonl"
# Expiries any entry in FULL can pick (DTE + tolerance), fetched once per ticker in chunks
# small enough to stay under the contracts endpoint's page cap.
EXPIRY_PREFETCH = (IN_SAMPLE[0], HELD_OUT[1] + timedelta(days=60))
PREFETCH_CHUNK = timedelta(days=31)


class CliError(Exception):
    """A user-facing error: printed to stderr, exit code 1."""


# ---- seams tests replace ------------------------------------------------------------------
def alpaca_history(args):
    from desk.backtest.history import History
    from desk.broker.alpaca import AlpacaClient
    from desk.config import Settings

    Path(args.cache).parent.mkdir(parents=True, exist_ok=True)
    return History(AlpacaClient(Settings()), args.cache)


OPTION_SOURCE_LABEL = {"theta": "ThetaData EOD bid/ask (sell at bid, buy at ask)",
                       "alpaca": "Alpaca daily bars + slippage estimate"}


def make_history(args):
    """Stock bars, contracts and expiries from Alpaca; option prices from --option-source."""
    base = alpaca_history(args)
    if getattr(args, "option_source", "theta") != "theta":
        return base
    from thetadata import ThetaClient

    from desk.backtest.theta import ThetaOptionHistory
    # the client reads THETADATA_API_KEY from .env; the key is never logged
    client = ThetaClient(dotenv_path=".env", dataframe_type="pandas")
    return ThetaOptionHistory(base, client, args.cache)


def candidates():
    return enumerate_candidates()


def current_stage1(ledger: Ledger) -> dict[str, dict]:
    """Latest stage-1 line per candidate, counting only lines written after the latest
    stage1_settings record, so results (incl. mirrors) from an older stage1 run never mix in."""
    lines = ledger._lines()
    starts = [i for i, l in enumerate(lines) if l.get("stage") == "stage1_settings"]
    out: dict[str, dict] = {}
    for line in lines[(starts[-1] + 1) if starts else 0:]:
        if line.get("stage") == "stage1":
            out[line["candidate_id"]] = line
    return out


def option_subset(cands: list, prior: Ledger) -> list:
    """All stock candidates, plus the option candidates whose setup, filters and detector params
    match a stock candidate that passed stage 1 in `prior` (a finished stage-1 ledger)."""
    winners = {(c.setup, c.filters, _detector_params(c)) for c in stock_passers(prior)}
    if not winners:
        raise CliError(f"no passing stock candidates in {prior.path}")
    return [c for c in cands if c.vehicle == "stock"
            or (c.vehicle == "option" and (c.setup, c.filters, _detector_params(c)) in winners)]


def _detector_params(c) -> tuple:
    return tuple(sorted((k, v) for k, v in c.params if k not in ("buffer_atr", "dte", "candidate_id")))


def stock_passers(ledger: Ledger) -> list:
    stage1 = current_stage1(ledger)
    return [c for c in candidates()
            if c.vehicle == "stock" and stage1.get(c.id, {}).get("passed")]


def known_candidates(ledger: Ledger) -> list:
    """Every candidate stage2/combined may meet: the enumerated set plus the option mirrors of
    the stock setups that passed stage 1 (spec §8.4)."""
    return candidates() + mirror_candidates(stock_passers(ledger))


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


def warn_missing_earnings(tickers: list[str], earnings) -> None:
    """A non-ETF with no calendar entry is blocked on every entry (unknown means unsafe)."""
    if earnings is None:
        return
    for t in tickers:
        if t not in ETFS and not earnings.has(t):
            print(f"WARNING: {t}: no earnings calendar entry; every {t} entry will be skipped "
                  "as earnings_blackout. Re-run scripts/fetch_earnings.py for it.", file=sys.stderr)


def prefetch_expiries(history, ticker: str) -> None:
    start, last = EXPIRY_PREFETCH
    while start <= last:
        end = min(start + PREFETCH_CHUNK - timedelta(days=1), last)
        history.expiries(ticker, start, end)
        start = end + timedelta(days=1)


def build_context(args, tickers: list[str], earnings,
                  end: date | None = None) -> tuple[run.Context, list[str]]:
    """Load bars through `end` (default data_end(); stage2/combined pass stage1's)."""
    history = make_history(args)
    end = end or data_end()
    feats, raws, factors, ok = {}, {}, {}, []
    for t in tickers:
        adj = history.stock_bars(t, WARMUP_START, end, "all")
        raw = history.stock_bars(t, WARMUP_START, end, "raw")
        if adj.empty or raw.empty:
            print(f"warning: {t}: no stock bars, skipped", file=sys.stderr)
            continue
        feats[t], raws[t], factors[t] = features(adj), raw, split_factor(adj, raw)
        prefetch_expiries(history, t)
        ok.append(t)
    if not ok:
        raise CliError("no stock bars for any ticker")
    ctx = run.Context(history, earnings, FillModel(fee_per_contract=args.fee_per_contract),
                      dict(DEFAULT_EXIT_PARAMS), feats, raws, factors, equity=args.notional)
    return ctx, ok


def benchmark_lines(ctx, windows: dict) -> dict:
    """SPY buy-and-hold over each window, so every setup can be judged against just holding."""
    from desk.backtest.metrics import buy_and_hold
    spy = ctx.feature_frames.get("SPY") if ctx is not None else None
    out = {}
    for label, (start, end) in windows.items():
        key = f"SPY buy-and-hold ({label})"
        if spy is None:
            out[key] = "n/a (SPY not loaded)"
            continue
        r = buy_and_hold(spy, start, end)
        if r is None:
            out[key] = "n/a (no SPY bars in window)"
            continue
        w = spy.index[(spy.index >= pd.Timestamp(start)) & (spy.index <= pd.Timestamp(end))]
        out[key] = (f"{r:+.1%} fully invested, {w[0].date()} to {w[-1].date()} "
                    "(strategies run under risk limits)")
    return out


def settings_lines(args, tickers, earnings, stage: str, skips: Counter | None = None,
                   end: date | None = None) -> dict:
    out = {"Stage": stage,
           "Option prices": OPTION_SOURCE_LABEL[args.option_source],
           "Fee per contract per leg per side": f"${args.fee_per_contract:.3f}",
           "Tickers": ", ".join(tickers),
           "Earnings blackout": "OFF (--no-earnings)" if earnings is None else args.earnings,
           "Data end": (end or data_end()).isoformat()}
    if skips:
        out["Skipped signals"] = ", ".join(f"{k}={v}" for k, v in sorted(skips.items()))
    return out


# ---- stage1/stage2 consistency ------------------------------------------------------------
def git_commit() -> str | None:
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                             timeout=5, cwd=Path(__file__).resolve().parent)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


LIMIT_NAMES = ("PER_TRADE", "OPEN_RISK", "DAILY_LOSS", "KILL_FRAC", "PER_TICKER")


def run_settings(args, tickers: list[str], earnings) -> dict:
    """What a stage-2 run must share with the stage-1 run that selected its candidates."""
    path = None if earnings is None else Path(args.earnings)
    return {"tickers": sorted(tickers), "fee_per_contract": args.fee_per_contract,
            "earnings": "none" if path is None else str(path),
            "earnings_sha256": None if path is None else hashlib.sha256(path.read_bytes()).hexdigest(),
            "data_end": data_end().isoformat(), "git_commit": git_commit(),
            "option_source": args.option_source, **sizing_settings(args)}


def sizing_settings(args) -> dict:
    return {"limits": {n: getattr(limits, n) for n in LIMIT_NAMES},
            "notional": args.notional, "owner_equity": args.owner_equity}


def _num_differs(a, b) -> bool:
    return a is None or not math.isclose(a, b, abs_tol=1e-12)


def _no_stage1_settings() -> list[str]:
    return ["no stage1 settings in the ledger (stage1 predates them); re-run stage1"]


def sizing_mismatch(stage1: dict | None, now: dict) -> list[str]:
    """Limits, notional and owner equity: what every sized replay must share with stage1."""
    if stage1 is None:
        return _no_stage1_settings()
    out = []
    if stage1.get("limits") != now["limits"]:
        out.append(f"limits: stage1 {stage1.get('limits')} vs now {now['limits']}")
    for key in ("notional", "owner_equity"):
        if _num_differs(stage1.get(key), now[key]):
            out.append(f"{key}: stage1 {stage1.get(key)} vs now {now[key]}")
    return out


def settings_mismatch(stage1: dict | None, now: dict) -> list[str]:
    """data_end is not compared: stage2 loads data through stage1's data_end instead."""
    if stage1 is None:
        return _no_stage1_settings()
    out = sizing_mismatch(stage1, now)
    if stage1.get("git_commit") != now["git_commit"]:
        out.append(f"git_commit: stage1 {stage1.get('git_commit')} vs now {now['git_commit']}")
    if stage1.get("option_source", "alpaca") != now["option_source"]:
        out.append(f"option_source: stage1 {stage1.get('option_source', 'alpaca')} "
                   f"vs now {now['option_source']}")
    if stage1.get("tickers") != now["tickers"]:
        out.append(f"tickers: stage1 {','.join(stage1.get('tickers') or [])} "
                   f"vs now {','.join(now['tickers'])}")
    fee = stage1.get("fee_per_contract")
    if fee is None or not math.isclose(fee, now["fee_per_contract"], abs_tol=1e-12):
        out.append(f"fee_per_contract: stage1 {fee} vs now {now['fee_per_contract']}")
    if stage1.get("earnings_sha256") != now["earnings_sha256"]:
        out.append(f"earnings: stage1 {stage1.get('earnings')} "
                   f"(sha256 {str(stage1.get('earnings_sha256'))[:12]}) vs now {now['earnings']} "
                   f"(sha256 {str(now['earnings_sha256'])[:12]})")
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


def stage1_data_end(stage1_settings: dict | None) -> date | None:
    """The data end stage1 ran with; None (use data_end()) if it was not recorded."""
    end = (stage1_settings or {}).get("data_end")
    return date.fromisoformat(end) if end else None


def refuse_on_mismatch(diffs: list[str], args, cmd: str) -> bool:
    """Print the differences; True if the command must stop. Only --accept-settings-mismatch
    waives this; --rerun-reason is reserved for authorising another held-out look."""
    if not diffs:
        return False
    for d in diffs:
        print(f"settings differ from stage1: {d}", file=sys.stderr)
    reason = getattr(args, "accept_settings_mismatch", None)
    if not reason:
        print(f"refusing {cmd}: re-run stage1 with these settings, or pass "
              "--accept-settings-mismatch TEXT", file=sys.stderr)
        return True
    print(f"WARNING: continuing despite the mismatch (--accept-settings-mismatch {reason!r})",
          file=sys.stderr)
    return False


def _verdict(ok: bool, reasons: list[str]) -> str:
    if ok:
        return "PASS"
    if reasons == ["insufficient_evidence"]:
        return "insufficient evidence"
    return "FAIL: " + ", ".join(reasons)


def _with_returns(m: Metrics, trades, args) -> tuple[Metrics, run.PortfolioResult]:
    """m with return_pct from the trades replayed at the notional, and the owner-size replay."""
    notional = run.portfolio(trades, start_equity=args.notional)
    return (replace(m, return_pct=notional.return_pct),
            run.portfolio(trades, start_equity=args.owner_equity))


def _out(args, name: str) -> Path:
    p = Path(args.out) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


# ---- subcommands --------------------------------------------------------------------------
def evaluate_in_sample(cands, tickers, ctx, args, ledger: Ledger):
    """Stage-1 evaluation of `cands`: in-sample metrics, proof bars, ledger line, report row."""
    rows, all_skips = [], Counter()
    for i, c in enumerate(cands, 1):
        trades, skips = run.signal_level(c, tickers, *IN_SAMPLE, ctx)
        all_skips.update(skips)
        m, owner = _with_returns(summarize(trades), trades, args)
        structure = structure_of(c.setup, c.vehicle)
        ok, reasons = in_sample_pass(m, KIND[structure])
        ledger.record("stage1", c, m, ok, reasons, note=json.dumps(dict(skips)))
        rows.append(ReportRow(c, structure, m, None, None, _verdict(ok, reasons),
                              stale_exit_share(trades), top_skips(skips), owner_view(owner)))
        print(f"[{i}/{len(cands)}] {c.id} {c.setup} {c.vehicle} n={m.n} win={m.win_rate:.0%} "
              f"{'PASS' if ok else 'fail'}", flush=True)
    return rows, all_skips


def cmd_stage1_mirror(args, ledger: Ledger) -> int:
    """Option mirrors of the stock setups that passed stage 1, evaluated in-sample only and
    recorded as stage-1 results, so the one held-out look (stage2) covers them too."""
    if not current_stage1(ledger):
        raise CliError("no stage1 results in the ledger; run stage1 first")
    if Ledger(Path(args.held_out_marker)).held_out_done() or ledger.held_out_done():
        print("refusing stage1-mirror: the held-out window has already been looked at; new "
              "candidates added now could be shaped by it", file=sys.stderr)
        return 1
    cands = mirror_candidates(stock_passers(ledger))
    if not cands:
        print("no stock setups passed stage 1; nothing to mirror")
        return 0
    tickers = load_tickers(args)
    earnings = load_earnings(args)
    warn_missing_earnings(tickers, earnings)
    s1_settings = ledger.latest("stage1_settings")
    if refuse_on_mismatch(settings_mismatch(s1_settings, run_settings(args, tickers, earnings)),
                          args, "stage1-mirror"):
        return 1
    end = stage1_data_end(s1_settings)
    ctx, tickers = build_context(args, tickers, earnings, end)
    rows, all_skips = evaluate_in_sample(cands, tickers, ctx, args, ledger)
    path = _out(args, "report-stage1-mirror.md")
    write_report(path, rows, {**settings_lines(args, tickers, earnings,
                                               "1 (in-sample only; option mirrors)", all_skips,
                                               end=end),
                              **benchmark_lines(ctx, {"in-sample": IN_SAMPLE})},
                 args.notional, args.owner_equity)
    print(f"wrote {path}; {sum(r.verdict == 'PASS' for r in rows)} of {len(rows)} passed")
    return 0


def cmd_stage1(args, ledger: Ledger) -> int:
    tickers = load_tickers(args)
    earnings = load_earnings(args)
    warn_missing_earnings(tickers, earnings)
    settings = run_settings(args, tickers, earnings)
    ctx, tickers = build_context(args, tickers, earnings)
    ledger.record_settings("stage1_settings", {**settings, "tickers_used": tickers,
                                               "option_subset_from": args.option_subset_from})
    cands = candidates()
    if args.option_subset_from:
        cands = option_subset(cands, Ledger(Path(args.option_subset_from)))
        print(f"option subset: {len(cands)} candidates (all stock + option versions of the "
              f"stock winners in {args.option_subset_from})")
    rows, all_skips = evaluate_in_sample(cands, tickers, ctx, args, ledger)
    path = _out(args, "report-stage1.md")
    write_report(path, rows, {**settings_lines(args, tickers, earnings, "1 (in-sample only)",
                                               all_skips),
                              **benchmark_lines(ctx, {"in-sample": IN_SAMPLE})},
                 args.notional, args.owner_equity)
    print(f"wrote {path}; {sum(r.verdict == 'PASS' for r in rows)} of {len(rows)} passed")
    return 0


def cmd_stage2(args, ledger: Ledger) -> int:
    stage1 = current_stage1(ledger)
    if not stage1:
        raise CliError("no stage1 results in the ledger; run stage1 first")
    tickers = load_tickers(args)
    earnings = load_earnings(args)
    warn_missing_earnings(tickers, earnings)
    s1_settings = ledger.latest("stage1_settings")
    if refuse_on_mismatch(settings_mismatch(s1_settings, run_settings(args, tickers, earnings)),
                          args, "stage2"):
        return 1
    end = stage1_data_end(s1_settings)
    by_id = {c.id: c for c in known_candidates(ledger)}
    results, is_metrics = [], {}
    for cid, line in stage1.items():
        if cid in by_id and line["metrics"] is not None:
            c, m = by_id[cid], _metrics(line["metrics"])
            is_metrics[cid] = m
            results.append((c, m, KIND[structure_of(c.setup, c.vehicle)]))
    selected = sorted(select_for_held_out(results), key=lambda c: (c.setup, c.id))
    if not selected:
        print("no candidates passed stage 1; held-out not touched")
        return 0
    marker = Ledger(Path(args.held_out_marker))
    try:
        guard_held_out(marker, args.rerun_reason, ledger)
    except HeldOutAlreadyRun:
        print(f"held-out already run (see {marker.path}); pass --rerun-reason TEXT to "
              "evaluate it again", file=sys.stderr)
        return 1
    print(f"{len(selected)} candidates selected for the held-out window")

    ctx, tickers = build_context(args, tickers, earnings, end)
    rows = []
    try:
        for i, c in enumerate(selected, 1):
            structure = structure_of(c.setup, c.vehicle)
            ho, ho_skips = run.signal_level(c, tickers, *HELD_OUT, ctx)
            full, _ = run.signal_level(c, tickers, *FULL, ctx)
            (m_ho, owner), m_all = _with_returns(summarize(ho), ho, args), summarize(full)
            dd = run.portfolio(full, start_equity=args.notional)
            ok, reasons = final_pass(m_all, m_ho, dd, KIND[structure])
            note = {"all_n": m_all.n, "all_pnl": m_all.pnl, "max_dd": dd.max_drawdown_frac,
                    "kill_switch_day": dd.kill_switch_day}
            ledger.record("stage2", c, m_ho, ok, reasons, note=json.dumps(note, default=str))
            rows.append(ReportRow(c, structure, is_metrics[c.id], m_ho, dd.max_drawdown_frac,
                                  _verdict(ok, reasons), stale_exit_share(ho),
                                  top_skips(ho_skips), owner_view(owner)))
            print(f"[{i}/{len(selected)}] {c.id} {c.setup} HO n={m_ho.n} "
                  f"win={m_ho.win_rate:.0%} {_verdict(ok, reasons)}", flush=True)
    finally:
        # Mark even if the run dies part-way: any held-out result seen counts as a look.
        # The marker sits at a fixed path so a fresh --out cannot reset it.
        ids = [c.id for c in selected]
        marker.mark_held_out(ids, args.rerun_reason)
        ledger.mark_held_out(ids, args.rerun_reason)
    path = _out(args, "report-stage2.md")
    stage = "2 (held-out)" + (f"; rerun: {args.rerun_reason}" if args.rerun_reason else "")
    if getattr(args, "accept_settings_mismatch", None):
        stage += f"; settings mismatch accepted: {args.accept_settings_mismatch}"
    write_report(path, rows, {**settings_lines(args, tickers, earnings, stage, end=end),
                              **benchmark_lines(ctx, {"in-sample": IN_SAMPLE,
                                                      "held-out": HELD_OUT})},
                 args.notional, args.owner_equity)
    print(f"wrote {path}; {sum(r.verdict == 'PASS' for r in rows)} of {len(rows)} passed")
    return 0


def cmd_combined(args, ledger: Ledger) -> int:
    runs = [l for l in ledger._lines() if l.get("stage") == "held_out_run"]
    if not runs:
        raise CliError("no held-out run in the ledger; run stage2 first")
    s1_settings = ledger.latest("stage1_settings")
    if refuse_on_mismatch(sizing_mismatch(s1_settings, sizing_settings(args)), args, "combined"):
        return 1
    end = stage1_data_end(s1_settings)
    stage2 = _latest(ledger, "stage2")
    by_id = {c.id: c for c in known_candidates(ledger)}
    passed = [stage2[cid] for cid in runs[-1]["candidate_ids"]
              if cid in stage2 and stage2[cid]["passed"] and cid in by_id]
    path = _out(args, "report-combined.md")
    lines = ["# Combined portfolio trim", "",
             f"- Fee per contract per leg per side: ${args.fee_per_contract:.3f}",
             f"- Notional start: ${args.notional:,.0f}",
             f"- Data end: {(end or data_end()).isoformat()}",
             f"- Window: {FULL[0]} to {FULL[1]}", f"- Stage-2 passers: {len(passed)}", ""]
    if not passed:
        lines += ["## Kept", "", "(none: no candidate passed stage 2)"]
        path.write_text("\n".join(lines) + "\n")
        print(f"wrote {path}; no stage-2 passers")
        return 0
    tickers = load_tickers(args)
    earnings = load_earnings(args)
    warn_missing_earnings(tickers, earnings)
    ctx, tickers = build_context(args, tickers, earnings, end)
    passers = []
    for line in passed:
        c = by_id[line["candidate_id"]]
        trades, _ = run.signal_level(c, tickers, *FULL, ctx)
        passers.append((c, trades, line["metrics"]["expectancy"]))

    def at_notional(trades):
        return run.portfolio(trades, start_equity=args.notional)
    kept = combined_trim(passers, at_notional)
    kept_ids = {c.id for c in kept}
    book = at_notional([t for c, ts, _ in passers if c.id in kept_ids for t in ts])

    def item(c, exp):
        return (f"- {c.setup} ({c.vehicle}) [{'+'.join(c.filters) or 'none'}] {c.id} "
                f"(HO expectancy ${exp:,.2f})")

    lines += ["## Kept", ""] + [item(c, e) for c, _, e in passers if c.id in kept_ids]
    lines += ["", "## Dropped", ""] + ([item(c, e) for c, _, e in passers if c.id not in kept_ids]
                                       or ["(none)"])
    lines += ["", f"## Kept book (${args.notional:,.0f} start)", "",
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
def _positive(text: str) -> float:
    x = float(text)
    if not x > 0:
        raise argparse.ArgumentTypeError(f"must be > 0, got {text}")
    return x


def parse_args(argv):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--fee-per-contract", type=float, default=0.03)
    common.add_argument("--cache", default="data/history.db")
    common.add_argument("--option-source", choices=("theta", "alpaca"), default="theta",
                        help="option prices: ThetaData EOD bid/ask (default) or Alpaca bars")
    common.add_argument("--out", default="backtests/")
    common.add_argument("--tickers", help="comma-separated; overrides the watchlist")
    common.add_argument("--watchlist", default="data/watchlist.json")
    common.add_argument("--earnings", default="data/earnings.csv")
    common.add_argument("--no-earnings", action="store_true")
    common.add_argument("--notional", type=_positive, default=limits.NOTIONAL_START,
                        help="equity trades are sized and replayed at")
    common.add_argument("--owner-equity", type=_positive, default=limits.OWNER_EQUITY,
                        help="the owner's account, for the owner-view column")
    common.add_argument("--held-out-marker", default=HELD_OUT_MARKER,
                        help="fixed record of held-out looks; independent of --out")

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s1 = sub.add_parser("stage1", parents=[common])
    s1.add_argument("--option-subset-from", metavar="LEDGER",
                    help="only option versions of the stock winners in this finished stage-1 ledger")
    sm = sub.add_parser("stage1-mirror", parents=[common],
                        help="option versions of the stock setups that passed stage1")
    sm.add_argument("--accept-settings-mismatch", metavar="TEXT",
                    help="continue despite a settings mismatch with stage1 (reason recorded)")
    s2 = sub.add_parser("stage2", parents=[common])
    s2.add_argument("--rerun-reason", help="authorise another held-out look (reason recorded)")
    s2.add_argument("--accept-settings-mismatch", metavar="TEXT",
                    help="continue despite a settings mismatch with stage1 (reason recorded)")
    cb = sub.add_parser("combined", parents=[common])
    cb.add_argument("--accept-settings-mismatch", metavar="TEXT",
                    help="continue despite a sizing mismatch with stage1 (reason recorded)")
    ch = sub.add_parser("chart", parents=[common])
    ch.add_argument("ticker")
    ch.add_argument("day")
    ch.add_argument("setup")
    return ap.parse_args(argv)


COMMANDS = {"stage1": cmd_stage1, "stage1-mirror": cmd_stage1_mirror, "stage2": cmd_stage2,
            "combined": cmd_combined,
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
