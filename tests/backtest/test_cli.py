import importlib.util
import json
import math
import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from desk.backtest.history import Contract
from desk.backtest.watchlist import ChainRow, liquid
from desk.broker.alpaca import parse_occ
from desk.setups.candidates import enumerate_candidates

_spec = importlib.util.spec_from_file_location(
    "backtest_cli", Path(__file__).resolve().parents[2] / "scripts" / "backtest.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)


# ---- liquidity filter ------------------------------------------------------------------
def _row(t, dte, bid, ask, delta, oi, base=date(2026, 11, 5)):
    return ChainRow(t, base + timedelta(days=dte), dte, bid, ask, delta, oi)


def test_liquid_filter_rules(tmp_path):
    rows = [
        # GOOD: tight and deep at 38 DTE; a wide, thin 10-DTE expiry is ignored.
        *[_row("GOOD", 38, 1.00, 1.04, d, 500) for d in (0.2, -0.3, 0.45)],
        *[_row("GOOD", 10, 1.00, 3.00, d, 1) for d in (0.2, -0.3, 0.45)],
        # CHEAP: spread 0.05 on a 0.20 mid passes via the $0.05 floor.
        *[_row("CHEAP", 40, 0.18, 0.23, d, 100) for d in (0.2, 0.3, 0.4)],
        # WIDE: spread 0.30 on a ~2.00 mid > 0.10 * mid.
        *[_row("WIDE", 37, 1.85, 2.15, d, 900) for d in (0.2, 0.3, 0.4)],
        # THIN: tight but median OI 40 < 50.
        *[_row("THIN", 38, 1.00, 1.02, d, oi) for d, oi in ((0.2, 10), (0.3, 40), (0.4, 900))],
        # FAR: only out-of-band deltas (0.05 and 0.80) are tight and deep.
        _row("FAR", 38, 1.00, 1.01, 0.05, 900), _row("FAR", 38, 1.00, 1.01, -0.80, 900),
        _row("FAR", 38, 1.00, 1.01, None, 900),
    ]
    out = tmp_path / "data" / "watchlist.json"
    keep = liquid(rows, out=out, tickers=["GOOD", "CHEAP", "WIDE", "THIN", "FAR", "NONE"])
    assert keep == ["GOOD", "CHEAP"]
    doc = json.loads(out.read_text())
    assert doc["in"] == ["GOOD", "CHEAP"]
    assert doc["out"] == ["WIDE", "THIN", "FAR", "NONE"]
    t = doc["tickers"]
    assert t["GOOD"]["dte"] == 38 and t["GOOD"]["median_oi"] == 500 and t["GOOD"]["in"]
    assert t["CHEAP"]["spread_limit"] == 0.05
    assert t["WIDE"]["reasons"] == ["wide_spread"]
    assert t["THIN"]["reasons"] == ["low_oi"]
    assert t["FAR"]["reasons"] == ["no_strikes_in_delta_band"]
    assert t["NONE"]["reasons"] == ["no_chain"]
    assert liquid(rows) == ["GOOD", "CHEAP"]  # no out path: nothing written, rows' order


# ---- fake history ----------------------------------------------------------------------
TICKERS = ("SPY", "QQQ", "IWM")
BASE = {"SPY": 100.0, "QQQ": 150.0, "IWM": 60.0}
DAY0 = date(2023, 1, 2)


def _path(ticker, seed):
    rng = random.Random(seed)
    px, out = BASE[ticker], {}
    for ts in pd.bdate_range(DAY0, date.today() + timedelta(days=400)):
        px *= math.exp(0.0006 + 0.012 * rng.gauss(0, 1))
        out[ts.date()] = px
    return out


PATHS = {t: _path(t, i) for i, t in enumerate(TICKERS)}


def _spot(ticker, day):
    return PATHS[ticker][day]


def _opt_price(right, strike, spot, dte):
    intrinsic = max(0.0, strike - spot) if right == "put" else max(0.0, spot - strike)
    tv = 0.05 * spot * (max(dte, 0) / 38) ** 2 * math.exp(-abs(strike - spot) / (0.02 * spot))
    return round(intrinsic + tv, 2)


def _occ(root, expiry, right, strike):
    return f"{root}{expiry:%y%m%d}{'C' if right == 'call' else 'P'}{int(round(strike * 1000)):08d}"


class FakeHistory:
    """Synthetic 3-ticker dataset: trending, oscillating closes; options priced by formula."""

    def stock_bars(self, symbol, start, end, adjustment):
        idx = pd.bdate_range(start, end)
        c = [_spot(symbol, ts.date()) for ts in idx]
        df = pd.DataFrame({"open": c, "high": [x * 1.005 for x in c],
                           "low": [x * 0.995 for x in c], "close": c,
                           "volume": [1e6] * len(c)}, index=idx)
        return df.astype(float)

    def expiries(self, underlying, start, end):
        # weekly Fridays only (no 3rd-Friday monthlies), so expiry choice is "nearest" and the
        # synthetic results these workflow tests rely on stay stable; monthly-first choice is
        # covered by the construct tests
        return [ts.date() for ts in pd.date_range(start, end, freq="W-FRI")
                if not 15 <= ts.day <= 21]

    def contracts(self, underlying, expiry, right):
        b = BASE[underlying]
        return [Contract(_occ(underlying, expiry, right, k), underlying, expiry, right, float(k))
                for k in range(int(0.5 * b), int(2.5 * b))]

    def option_bars(self, symbols, start, end):
        out = {}
        idx = pd.bdate_range(start, min(end, date.today() - timedelta(days=1)))
        for sym in symbols:
            root, expiry, right, strike = parse_occ(sym)
            px = [_opt_price(right, strike, _spot(root, ts.date()), (expiry - ts.date()).days)
                  for ts in idx]
            out[sym] = pd.DataFrame({"close": px, "volume": [10.0] * len(idx)}, index=idx)
        return out


SUBSET = [c for c in enumerate_candidates() if c.setup in ("bb_lower", "bb_upper") and not c.filters]
OPTION_IDS = {c.id for c in SUBSET if c.vehicle == "option"}


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(bt, "make_history", lambda args: FakeHistory())
    monkeypatch.setattr(bt, "candidates", lambda: list(SUBSET))
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "watchlist.json").write_text(json.dumps({"in": list(TICKERS)}))
    (tmp_path / "data" / "earnings.csv").write_text("symbol,date\n")

    def call(*argv):
        code = bt.main(list(argv))
        return code, capsys.readouterr()
    return call


def _ledger(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]


def test_cli_stage1_then_stage2_on_fake_history(cli, tmp_path):
    code, cap = cli("stage1")
    assert code == 0, cap.err
    report = (tmp_path / "backtests" / "report-stage1.md").read_text()
    assert report.count("| bb_lower | option |") == 2 and report.count("| bb_upper | option |") == 2
    assert report.count("| bb_lower | stock |") == 1
    lines = _ledger(tmp_path / "backtests" / "ledger.jsonl")
    s1 = [l for l in lines if l["stage"] == "stage1"]
    assert len(s1) == len(SUBSET)
    assert any(l["metrics"]["n"] > 0 for l in s1)
    assert len(cap.out.strip().splitlines()) >= len(SUBSET)  # one progress line each

    code, cap = cli("stage2")
    assert code == 0, cap.err
    assert (tmp_path / "backtests" / "report-stage2.md").exists()
    lines = _ledger(tmp_path / "backtests" / "ledger.jsonl")
    runs = [l for l in lines if l["stage"] == "held_out_run"]
    assert len(runs) == 1
    passers = {l["candidate_id"] for l in s1 if l["passed"]}
    assert runs[0]["candidate_ids"] and set(runs[0]["candidate_ids"]) <= passers
    s2 = [l for l in lines if l["stage"] == "stage2"]
    assert [l["candidate_id"] for l in s2] == runs[0]["candidate_ids"]
    winners = [l["candidate_id"] for l in s2 if l["passed"]]
    assert winners and "| PASS |" in (tmp_path / "backtests" / "report-stage2.md").read_text()

    code, cap = cli("stage2")
    assert code != 0
    assert "held-out already run" in cap.err
    assert len([l for l in _ledger(tmp_path / "backtests" / "ledger.jsonl")
                if l["stage"] == "held_out_run"]) == 1

    code, cap = cli("stage2", "--rerun-reason", "fixed a fill bug")
    assert code == 0, cap.err

    code, cap = cli("combined")
    assert code == 0, cap.err
    combined = (tmp_path / "backtests" / "report-combined.md").read_text()
    kept = combined.split("## Kept\n")[1].split("## Dropped")[0]
    assert all(cid in combined for cid in winners) and any(cid in kept for cid in winners)


def test_cli_fee_flag_changes_pnl(cli, tmp_path):
    assert cli("stage1", "--fee-per-contract", "0", "--out", "lo")[0] == 0
    assert cli("stage1", "--fee-per-contract", "0.5", "--out", "hi")[0] == 0
    lo = {l["candidate_id"]: l["metrics"] for l in _ledger(tmp_path / "lo" / "ledger.jsonl")
          if l["stage"] == "stage1"}
    hi = {l["candidate_id"]: l["metrics"] for l in _ledger(tmp_path / "hi" / "ledger.jsonl")
          if l["stage"] == "stage1"}
    traded = [cid for cid, m in lo.items() if m["n"] > 0 and cid in OPTION_IDS]
    assert traded  # stocks pay no commission: only option candidates must move
    for cid in traded:
        assert hi[cid]["n"] == lo[cid]["n"]
        assert hi[cid]["pnl"] < lo[cid]["pnl"]


def test_cli_requires_tickers_and_earnings(cli, tmp_path):
    (tmp_path / "data" / "earnings.csv").unlink()
    code, cap = cli("stage1")
    assert code != 0 and "earnings" in cap.err
    (tmp_path / "data" / "watchlist.json").unlink()
    code, cap = cli("stage1", "--no-earnings")
    assert code != 0 and "watchlist" in cap.err


def test_cli_chart_renders_signal_day(cli, tmp_path):
    hist = FakeHistory()
    df = bt.features(hist.stock_bars("SPY", bt.WARMUP_START, date(2024, 12, 31), "all"))
    cand = next(c for c in SUBSET if c.setup == "bb_lower")
    day = next(s.day for s in bt.scan(df, "SPY", cand) if s.day >= date(2024, 6, 1))
    code, cap = cli("chart", "SPY", day.isoformat(), "bb_lower")
    assert code == 0, cap.err
    assert (tmp_path / "backtests" / "charts" / f"SPY-bb_lower-{day.isoformat()}.png").exists()
    code, cap = cli("chart", "SPY", "2024-06-01", "bb_lower")  # a Saturday: no bar
    assert code != 0


# ---- held-out discipline -------------------------------------------------------------------
def _runs(path):
    p = Path(path)
    return [l for l in _ledger(p) if l["stage"] == "held_out_run"] if p.exists() else []


def test_held_out_marker_survives_a_fresh_out_dir(cli, tmp_path):
    assert cli("stage1", "--out", "a")[0] == 0
    code, cap = cli("stage2", "--out", "a")
    assert code == 0, cap.err
    assert len(_runs(tmp_path / "data" / "held_out.jsonl")) == 1
    assert cli("stage1", "--out", "b")[0] == 0
    code, cap = cli("stage2", "--out", "b")  # fresh ledger, no rerun reason: refused
    assert code == 1 and "held-out already run" in cap.err
    assert _runs(tmp_path / "b" / "ledger.jsonl") == []
    assert len(_runs(tmp_path / "data" / "held_out.jsonl")) == 1
    # An explicit marker path is honoured too.
    code, cap = cli("stage2", "--out", "b", "--held-out-marker", "data/other.jsonl")
    assert code == 0, cap.err
    assert len(_runs(tmp_path / "data" / "other.jsonl")) == 1


def test_stage2_with_no_passers_does_not_touch_held_out(cli, tmp_path, monkeypatch):
    assert cli("stage1", "--fee-per-contract", "50", "--out", "z")[0] == 0
    s1 = [l for l in _ledger(tmp_path / "z" / "ledger.jsonl") if l["stage"] == "stage1"]
    assert s1 and not any(l["passed"] for l in s1)

    def no_data(args):
        raise AssertionError("held-out data loaded")
    monkeypatch.setattr(bt, "make_history", no_data)
    code, cap = cli("stage2", "--fee-per-contract", "50", "--out", "z")
    assert code == 0, cap.err
    assert "no candidates passed stage 1; held-out not touched" in cap.out
    assert not (tmp_path / "data" / "held_out.jsonl").exists()
    assert _runs(tmp_path / "z" / "ledger.jsonl") == []


def test_stage1_writes_settings_header(cli, tmp_path):
    assert cli("stage1")[0] == 0
    head = [l for l in _ledger(tmp_path / "backtests" / "ledger.jsonl")
            if l["stage"] == "stage1_settings"]
    assert len(head) == 1
    h = head[0]
    assert h["tickers"] == sorted(TICKERS) and h["fee_per_contract"] == 0.03
    assert h["earnings"] == "data/earnings.csv" and len(h["earnings_sha256"]) == 64
    assert h["data_end"] == (date.today() - timedelta(days=1)).isoformat()
    assert "git_commit" in h


def test_stage2_refuses_settings_that_differ_from_stage1(cli, tmp_path):
    assert cli("stage1")[0] == 0
    marker = tmp_path / "data" / "held_out.jsonl"
    code, cap = cli("stage2", "--fee-per-contract", "0.5")
    assert code == 1 and "fee_per_contract" in cap.err and not marker.exists()
    code, cap = cli("stage2", "--tickers", "SPY,QQQ")
    assert code == 1 and "tickers" in cap.err and not marker.exists()
    code, cap = cli("stage2", "--no-earnings")
    assert code == 1 and "earnings" in cap.err and not marker.exists()
    (tmp_path / "data" / "earnings.csv").write_text("symbol,date\nAAPL,2026-01-29\n")
    code, cap = cli("stage2")
    assert code == 1 and "earnings" in cap.err and not marker.exists()
    # --rerun-reason only authorises another held-out look; it no longer waives a mismatch
    code, cap = cli("stage2", "--rerun-reason", "calendar refreshed after stage1")
    assert code == 1 and "--accept-settings-mismatch" in cap.err and not marker.exists()
    code, cap = cli("stage2", "--accept-settings-mismatch", "calendar refreshed after stage1")
    assert code == 0, cap.err
    assert "WARNING: continuing despite the mismatch" in cap.err
    assert _runs(marker)[0]["rerun_reason"] is None  # the first look is not a rerun
    report = (tmp_path / "backtests" / "report-stage2.md").read_text()
    assert "settings mismatch accepted: calendar refreshed after stage1" in report
    assert "rerun:" not in report


def test_stage2_refuses_notional_mismatch(cli, tmp_path):
    assert cli("stage1")[0] == 0
    h = [l for l in _ledger(tmp_path / "backtests" / "ledger.jsonl")
         if l["stage"] == "stage1_settings"][0]
    assert h["notional"] == 25_000.0 and h["owner_equity"] == 2_000.0
    assert h["limits"] == {"PER_TRADE": 0.05, "OPEN_RISK": 0.30, "DAILY_LOSS": 0.05,
                           "KILL_FRAC": 0.75, "PER_TICKER": 0.10}
    marker = tmp_path / "data" / "held_out.jsonl"
    code, cap = cli("stage2", "--notional", "50000")
    assert code == 1 and "notional" in cap.err and not marker.exists()
    code, cap = cli("stage2", "--owner-equity", "5000")
    assert code == 1 and "owner_equity" in cap.err and not marker.exists()
    led = tmp_path / "backtests" / "ledger.jsonl"
    lines = _ledger(led)
    for l in lines:
        if l["stage"] == "stage1_settings":
            l["limits"] = {**l["limits"], "PER_TRADE": 0.02}
    led.write_text("\n".join(json.dumps(l) for l in lines) + "\n")
    code, cap = cli("stage2")
    assert code == 1 and "limits" in cap.err and not marker.exists()
    code, cap = cli("stage2", "--accept-settings-mismatch", "limits changed on purpose")
    assert code == 0, cap.err


def test_stage2_on_a_later_day_uses_stage1_data_end(cli, tmp_path, monkeypatch):
    assert cli("stage1")[0] == 0
    led = tmp_path / "backtests" / "ledger.jsonl"
    s1_end = [l for l in _ledger(led) if l["stage"] == "stage1_settings"][0]["data_end"]
    later = date.fromisoformat(s1_end) + timedelta(days=9)
    monkeypatch.setattr(bt, "data_end", lambda: later)
    ends = []

    class Recording(FakeHistory):
        def stock_bars(self, symbol, start, end, adjustment):
            ends.append(end)
            return super().stock_bars(symbol, start, end, adjustment)
    monkeypatch.setattr(bt, "make_history", lambda args: Recording())
    code, cap = cli("stage2")  # no --rerun-reason needed
    assert code == 0, cap.err
    assert "settings differ" not in cap.err
    assert ends and set(ends) == {date.fromisoformat(s1_end)}
    assert f"- Data end: {s1_end}" in (tmp_path / "backtests" / "report-stage2.md").read_text()
    ends.clear()
    code, cap = cli("combined")
    assert code == 0, cap.err
    assert set(ends) <= {date.fromisoformat(s1_end)}
    assert f"- Data end: {s1_end}" in (tmp_path / "backtests" / "report-combined.md").read_text()


def test_combined_refuses_sizing_mismatch(cli, tmp_path):
    assert cli("stage1")[0] == 0
    assert cli("stage2")[0] == 0
    out = tmp_path / "backtests" / "report-combined.md"
    code, cap = cli("combined", "--notional", "50000")
    assert code == 1 and "notional" in cap.err and not out.exists()
    code, cap = cli("combined", "--owner-equity", "5000")
    assert code == 1 and "owner_equity" in cap.err and not out.exists()
    led = tmp_path / "backtests" / "ledger.jsonl"
    lines = _ledger(led)
    for l in lines:
        if l["stage"] == "stage1_settings":
            l["limits"] = {**l["limits"], "OPEN_RISK": 0.5}
    led.write_text("\n".join(json.dumps(l) for l in lines) + "\n")
    code, cap = cli("combined")
    assert code == 1 and "limits" in cap.err and not out.exists()
    code, cap = cli("combined", "--accept-settings-mismatch", "limits changed on purpose")
    assert code == 0, cap.err
    assert "WARNING: continuing despite the mismatch" in cap.err and out.exists()


def test_cli_stock_candidates_present_in_stage1_report(cli, tmp_path):
    code, cap = cli("stage1", "--notional", "30000")
    assert code == 0, cap.err
    stock_ids = {c.id for c in SUBSET if c.vehicle == "stock"}
    s1 = {l["candidate_id"]: l for l in _ledger(tmp_path / "backtests" / "ledger.jsonl")
          if l["stage"] == "stage1"}
    assert stock_ids and stock_ids <= set(s1)
    m = s1[next(iter(stock_ids))]["metrics"]
    assert m["n"] > 0 and m["avg_r"] != 0.0 and m["return_pct"] is not None
    report = (tmp_path / "backtests" / "report-stage1.md").read_text()
    row = next(l for l in report.splitlines() if l.startswith("| bb_lower | stock |"))
    assert "| none | none | stock_long |" in row and " taken / " in row and " unaffordable, " in row
    assert "- NOTIONAL_START: $30,000" in report and "- OWNER_EQUITY: $2,000" in report
    assert "PER_TICKER 10%" in report


def test_stage2_refuses_ledger_without_settings_header(cli, tmp_path):
    assert cli("stage1")[0] == 0
    led = tmp_path / "backtests" / "ledger.jsonl"
    led.write_text("\n".join(json.dumps(l) for l in _ledger(led)
                             if l["stage"] != "stage1_settings") + "\n")
    code, cap = cli("stage2")
    assert code == 1 and "no stage1 settings" in cap.err


def test_cli_warns_for_non_etf_without_earnings(capsys):
    from desk.backtest.calendar import EarningsCalendar
    cal = EarningsCalendar({"MSFT": [date(2026, 1, 28)]})
    bt.warn_missing_earnings(["SPY", "MSFT", "AAPL", "NVDA"], cal)
    err = capsys.readouterr().err
    assert "AAPL" in err and "NVDA" in err
    assert "MSFT" not in err and "SPY" not in err
    bt.warn_missing_earnings(["AAPL"], None)  # --no-earnings already warned loudly
    assert capsys.readouterr().err == ""


def test_stage1_report_has_skip_and_stale_columns(cli, tmp_path):
    assert cli("stage1")[0] == 0
    report = (tmp_path / "backtests" / "report-stage1.md").read_text()
    assert "| Stale exits | Top skips | Verdict |" in report
    assert "Trades are assigned to windows by entry date" in report


# ---- expiry prefetch -----------------------------------------------------------------------
def test_build_context_prefetches_expiries_once_per_ticker(cli, monkeypatch):
    calls = []

    class Counting(FakeHistory):
        def expiries(self, underlying, start, end):
            calls.append((underlying, start, end))
            return super().expiries(underlying, start, end)
    monkeypatch.setattr(bt, "make_history", lambda args: Counting())
    args = bt.parse_args(["stage1"])
    bt.build_context(args, ["SPY", "QQQ"], None)
    for t in ("SPY", "QQQ"):
        spans = sorted((s, e) for u, s, e in calls if u == t)
        assert spans[0][0] == bt.EXPIRY_PREFETCH[0] and spans[-1][1] == bt.EXPIRY_PREFETCH[1]
        assert all(b[0] == a[1] + timedelta(days=1) for a, b in zip(spans, spans[1:]))


def test_prefetched_expiries_serve_nearby_entry_days_without_refetch(tmp_path):
    from types import SimpleNamespace

    from desk.backtest.construct import _nearest_expiry
    from desk.backtest.history import History

    fridays = [ts.date().isoformat() for ts in pd.date_range("2024-01-05", "2027-01-29",
                                                               freq="W-FRI")]

    class Client:
        def __init__(self):
            self.calls = 0
            self.s = SimpleNamespace(ALPACA_TRADING_URL="t", ALPACA_DATA_URL="d")

        def _call(self, method, base, path, *, params=None, **kw):
            self.calls += 1
            lo, hi = params["expiration_date_gte"], params["expiration_date_lte"]
            rows = [{"symbol": f"AAPL{e[2:4]}{e[5:7]}{e[8:10]}P00150000",
                     "underlying_symbol": "AAPL", "expiration_date": e, "type": "put",
                     "strike_price": "150"} for e in fridays if lo <= e <= hi]
            return True, {"option_contracts": rows if params["status"] == "active" else [],
                          "next_page_token": None}

    client = Client()
    h = History(client, str(tmp_path / "h.db"), today=lambda: date(2026, 11, 5))
    bt.prefetch_expiries(h, "AAPL")
    n = client.calls
    assert n > 0
    for entry in (date(2024, 2, 1), date(2025, 6, 2), date(2025, 6, 3), date(2026, 10, 30)):
        assert _nearest_expiry(h, "AAPL", entry, 38) is not None
    assert client.calls == n  # every lookup was a cache hit (file or this run's memory)


def test_report_shows_spy_buy_and_hold(cli, tmp_path):
    code, cap = cli("stage1")
    assert code == 0, cap.err
    report = (tmp_path / "backtests" / "report-stage1.md").read_text()
    assert "- SPY buy-and-hold (in-sample):" in report
    assert "%" in report.split("- SPY buy-and-hold (in-sample):")[1].splitlines()[0]


def _force_stock_pass(tmp_path):
    """Append a stage1 line marking the bb_lower stock candidate as passed (latest wins)."""
    path = tmp_path / "backtests" / "ledger.jsonl"
    stock = next(c for c in SUBSET if c.vehicle == "stock" and c.setup == "bb_lower")
    line = next(l for l in _ledger(path) if l.get("candidate_id") == stock.id)
    with path.open("a") as f:
        f.write(json.dumps({**line, "passed": True, "reasons": []}) + "\n")
    return stock


def test_stage1_mirror_runs_option_versions_of_stock_passers(cli, tmp_path):
    from desk.setups.candidates import mirror_candidates
    assert cli("stage1")[0] == 0
    stock = _force_stock_pass(tmp_path)
    code, cap = cli("stage1-mirror")
    assert code == 0, cap.err
    report = (tmp_path / "backtests" / "report-stage1-mirror.md").read_text()
    assert report.count("| bb_lower | call_spread |") == 1
    assert report.count("| bb_lower | put_wide |") == 2
    lines = [l for l in _ledger(tmp_path / "backtests" / "ledger.jsonl") if l.get("stage") == "stage1"]
    mirror_ids = {c.id for c in mirror_candidates([stock])}
    assert mirror_ids <= {l["candidate_id"] for l in lines}
    # stage2 / combined must be able to resolve the mirror ids
    from desk.backtest.proof import Ledger
    known = {c.id for c in bt.known_candidates(Ledger(tmp_path / "backtests" / "ledger.jsonl"))}
    assert mirror_ids <= known


def test_stage1_mirror_with_no_stock_passers_does_nothing(cli, tmp_path):
    assert cli("stage1")[0] == 0
    path = tmp_path / "backtests" / "ledger.jsonl"
    with path.open("a") as f:  # make sure no stock candidate is marked passed
        for l in _ledger(path):
            if l.get("stage") == "stage1" and l.get("vehicle") == "stock":
                f.write(json.dumps({**l, "passed": False}) + "\n")
    code, cap = cli("stage1-mirror")
    assert code == 0 and "no stock setups passed stage 1" in cap.out
    assert not (tmp_path / "backtests" / "report-stage1-mirror.md").exists()



def test_stage1_mirror_refused_after_held_out_look(cli, tmp_path):
    assert cli("stage1")[0] == 0
    _force_stock_pass(tmp_path)
    assert cli("stage2")[0] == 0  # the one held-out look
    code, cap = cli("stage1-mirror")
    assert code == 1 and "held-out" in cap.err
    assert not (tmp_path / "backtests" / "report-stage1-mirror.md").exists()


def test_mirror_lines_from_an_older_stage1_are_ignored(cli, tmp_path):
    from desk.backtest.proof import Ledger
    from desk.setups.candidates import mirror_candidates
    assert cli("stage1")[0] == 0
    stock = _force_stock_pass(tmp_path)
    assert cli("stage1-mirror")[0] == 0
    mirror_ids = {c.id for c in mirror_candidates([stock])}
    led = Ledger(tmp_path / "backtests" / "ledger.jsonl")
    assert mirror_ids <= set(bt.current_stage1(led))
    assert cli("stage1")[0] == 0  # a fresh stage1 supersedes the old mirror results
    assert not (mirror_ids & set(bt.current_stage1(led)))


def test_option_source_is_recorded_and_checked(cli, tmp_path):
    assert cli("stage1", "--option-source", "alpaca")[0] == 0
    h = [l for l in _ledger(tmp_path / "backtests" / "ledger.jsonl") if l["stage"] == "stage1_settings"][-1]
    assert h["option_source"] == "alpaca"
    report = (tmp_path / "backtests" / "report-stage1.md").read_text()
    assert "- Option prices: Alpaca daily bars + slippage estimate" in report
    marker = tmp_path / "data" / "held_out.jsonl"
    code, cap = cli("stage2", "--option-source", "theta")
    assert code == 1 and "option_source" in cap.err and not marker.exists()


def test_theta_source_wraps_the_alpaca_history(monkeypatch, tmp_path):
    import types
    monkeypatch.chdir(tmp_path)
    made = {}

    class FakeClient:
        def __init__(self, **kw):
            made["kw"] = kw
    monkeypatch.setitem(__import__("sys").modules, "thetadata", types.SimpleNamespace(ThetaClient=FakeClient))
    monkeypatch.setattr(bt, "alpaca_history", lambda args: "alpaca-history")
    args = bt.parse_args(["stage1", "--option-source", "theta", "--cache", str(tmp_path / "h.db")])
    h = bt.make_history(args)
    from desk.backtest.theta import ThetaOptionHistory
    assert isinstance(h, ThetaOptionHistory) and h.base == "alpaca-history"
    assert made["kw"]["dataframe_type"] == "pandas"


def test_stage1_option_subset_keeps_stocks_and_only_winners_option_versions(cli, tmp_path):
    assert cli("stage1")[0] == 0
    prior = tmp_path / "backtests" / "ledger.jsonl"
    stock = _force_stock_pass(tmp_path)  # marks the bb_lower stock candidate as passed
    code, cap = cli("stage1", "--out", "narrow", "--option-subset-from", str(prior))
    assert code == 0, cap.err
    lines = _ledger(tmp_path / "narrow" / "ledger.jsonl")
    s1 = [l for l in lines if l["stage"] == "stage1"]
    vehicles = {l["vehicle"] for l in s1}
    assert "stock" in vehicles
    opts = [l for l in s1 if l["vehicle"] == "option"]
    assert opts and all(l["setup"] == stock.setup and l["filters"] == list(stock.filters) for l in opts)
    stock_params = dict(stock.params)
    assert all({k: v for k, v in l["params"].items() if k not in ("buffer_atr", "dte")} == stock_params
               for l in opts)
    header = [l for l in lines if l["stage"] == "stage1_settings"][-1]
    assert header["option_subset_from"] == str(prior)
