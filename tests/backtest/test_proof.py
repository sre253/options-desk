import json
from datetime import date

import pytest

from desk.backtest.metrics import Metrics
from desk.backtest.proof import (
    HeldOutAlreadyRun, Ledger, combined_trim, final_pass, guard_held_out,
    KIND, WIN_BAR, in_sample_pass, select_for_held_out, structure_of, STRUCTURE_OF)
from desk.backtest.report import ReportRow, write_report
from desk.backtest.run import PortfolioResult
from desk.setups.candidates import Candidate
from desk.setups.registry import SETUPS


def M(n=30, wr=0.7, pnl=100.0, y=None, exp=None):
    y = {2024: 50.0, 2025: 50.0} if y is None else y
    return Metrics(n, int(n * wr), wr, pnl, y, pnl / n if exp is None else exp, 5.0, -5.0, -20.0)


def PR(ks=None):
    return PortfolioResult(500.0, 500.0, 0.0, ks, 1, {}, 0.0)


def C(setup="double_bottom", filters=("trend",), **p):
    return Candidate(setup, tuple(filters), tuple(sorted(p.items())))


def test_structure_of_covers_registry():
    assert set(STRUCTURE_OF) == set(SETUPS)
    assert structure_of("breakdown") == "put_debit"


def test_in_sample_reasons_exact():
    ok, r = in_sample_pass(M(), "credit")
    assert ok and r == []
    ok, r = in_sample_pass(M(n=19, wr=0.5, pnl=-1.0, y={2024: -1.0}), "credit")
    assert not ok and r == ["few_trades", "win_rate", "pnl", "pnl_2024", "pnl_2025"]
    ok, r = in_sample_pass(M(wr=0.5), "debit")
    assert ok
    ok, r = in_sample_pass(M(wr=0.64), "credit")
    assert r == ["win_rate"]


def test_select_one_per_setup_filters():
    a, b = C(x=1), C(x=2)
    c = C(filters=("rsi",), x=1)
    d = C("hammer_support", x=1)
    bad = C(x=3)
    res = [(a, M(exp=1.0), "credit"), (b, M(exp=2.0), "credit"),
           (c, M(exp=0.5), "credit"), (d, M(exp=0.1), "credit"),
           (bad, M(n=5, exp=9.0), "credit")]
    got = select_for_held_out(res)
    assert {x.id for x in got} == {b.id, c.id, d.id}
    # tie goes to lower id
    t1, t2 = C(x=10), C(x=11)
    got = select_for_held_out([(t1, M(exp=1.0), "credit"), (t2, M(exp=1.0), "credit")])
    assert [g.id for g in got] == [min(t1.id, t2.id)]
    # A stock and an option version of the same setup + filters are selected separately.
    opt = Candidate("bb_lower", (), (("x", 1),))
    stk = Candidate("bb_lower", (), (("x", 1),), "stock")
    got = select_for_held_out([(opt, M(exp=1.0), "credit"), (stk, M(exp=0.5), "debit")])
    assert {g.id for g in got} == {opt.id, stk.id}


def test_final_pass_insufficient_evidence_when_ho_under_10():
    ok, r = final_pass(M(n=40), M(n=9), PR(), "credit")
    assert not ok and r == ["insufficient_evidence"]
    ok, r = final_pass(M(n=29), M(n=10), PR(), "credit")
    assert not ok and r == ["few_trades"]
    ok, r = final_pass(M(n=40), M(n=10), PR(), "credit")
    assert ok and r == []


def test_final_pass_requires_no_kill_switch():
    ok, r = final_pass(M(n=40), M(n=12), PR(date(2026, 3, 1)), "credit")
    assert not ok and r == ["kill_switch"]
    ok, r = final_pass(M(n=40), M(n=12, wr=0.5, pnl=-1.0), PR(), "credit")
    assert r == ["win_rate", "pnl"]


def test_final_pass_requires_full_window_pnl():
    ok, r = final_pass(M(n=40, pnl=-5.0), M(n=12, pnl=40.0), PR(), "credit")
    assert not ok and r == ["pnl_all"]
    ok, r = final_pass(M(n=40, pnl=0.0), M(n=12, wr=0.5, pnl=-1.0), PR(date(2026, 3, 1)), "credit")
    assert r == ["win_rate", "pnl", "pnl_all", "kill_switch"]


def test_combined_trim_drops_weakest_until_ok():
    a, b, c = C(x=1), C(x=2), C(x=3)

    class T:
        def __init__(self, cid): self.candidate_id = cid

    def run(trades):
        ids = {t.candidate_id for t in trades}
        return PR(date(2026, 1, 1) if len(ids) > 1 else None)

    passers = [(a, [T(a.id)], 3.0), (b, [T(b.id)], 1.0), (c, [T(c.id)], 2.0)]
    assert [x.id for x in combined_trim(passers, run)] == [a.id]
    assert combined_trim(passers, lambda t: PR()) == [a, b, c]
    assert combined_trim(passers, lambda t: PR(date(2026, 1, 1))) == []


def test_held_out_second_run_refused(tmp_path):
    led = Ledger(tmp_path / "ledger.jsonl")
    assert not led.held_out_done()
    guard_held_out(led, None)
    led.mark_held_out(["a"], None)
    assert led.held_out_done()
    with pytest.raises(HeldOutAlreadyRun):
        guard_held_out(led, None)
    guard_held_out(led, "bug fix in fills")
    led.mark_held_out(["a"], "bug fix in fills")
    lines = [json.loads(x) for x in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert any(l["stage"] == "held_out_run" and l["rerun_reason"] == "bug fix in fills"
               for l in lines)
    assert Ledger(tmp_path / "ledger.jsonl").held_out_done()


def test_ledger_record(tmp_path):
    led = Ledger(tmp_path / "l.jsonl")
    c = C(x=1)
    led.record("in_sample", c, M(), True, [], note="n")
    led.record("in_sample", c, None, False, ["few_trades"])
    l = [json.loads(x) for x in (tmp_path / "l.jsonl").read_text().splitlines()]
    assert l[0]["candidate_id"] == c.id and l[0]["metrics"]["n"] == 30
    assert l[1]["metrics"] is None and l[1]["reasons"] == ["few_trades"]
    assert l[0]["ts"].endswith("+00:00") and l[0]["params"] == {"x": 1}
    assert l[0]["vehicle"] == "option"
    led.record("in_sample", Candidate("bb_lower", (), (), "stock"), None, False, [])
    assert json.loads((tmp_path / "l.jsonl").read_text().splitlines()[-1])["vehicle"] == "stock"


def test_report_has_row_per_candidate_and_header(tmp_path):
    rows = [
        ReportRow(C(x=1), "put_credit", M(n=25, wr=0.72, pnl=123.4), M(n=12, wr=0.75, pnl=40.0),
                  0.1234, "PASS"),
        ReportRow(C("range_condor", x=2), "iron_condor", M(n=21), None, None, "FAIL: win_rate"),
    ]
    p = tmp_path / "r.md"
    write_report(p, rows, {"fee_per_contract": 0.03, "fills": "mid"})
    t = p.read_text()
    assert "2024-02-01" in t and "2026-10-31" in t and "0.03" in t and "mid" in t
    assert "Candidates tried: 2" in t
    body = [l for l in t.splitlines() if l.startswith("| ") and "double_bottom" in l or "range_condor" in l and l.startswith("| ")]
    assert len(body) == 2
    assert "| 72% | $123 |" in t and "12.3%" in t
    assert "—" in body[1] and "FAIL: win_rate" in t


def test_report_header_note_stale_share_and_top_skips(tmp_path):
    from collections import Counter

    from desk.backtest.report import stale_exit_share, top_skips
    from desk.backtest.simulate import TradeResult

    def tr(stale):
        return TradeResult("A", "c", "put_credit", date(2025, 6, 2), date(2025, 6, 5), "stop",
                           1.0, 10.0, (), stale)
    assert stale_exit_share([tr(True), tr(False), tr(False), tr(False)]) == 0.25
    assert stale_exit_share([]) is None
    sk = Counter(no_strike=12, over_cap=3, no_leg_bar=3, split_in_window=1)
    assert top_skips(sk) == "no_strike=12, no_leg_bar=3, over_cap=3"
    assert top_skips(Counter()) == ""
    rows = [ReportRow(C(x=1), "put_credit", M(), None, None, "PASS", 0.25, top_skips(sk)),
            ReportRow(C(x=2), "put_credit", M(), None, None, "PASS")]
    p = tmp_path / "r.md"
    write_report(p, rows, {})
    t = p.read_text()
    assert ("Trades are assigned to windows by entry date; in-sample trades entered late in "
            "Dec 2025 may exit on Jan 2026 prices.") in t
    assert "| Stale exits | Top skips | Verdict |" in t
    assert "| 25% | no_strike=12, no_leg_bar=3, over_cap=3 | PASS |" in t
    assert "| — | — | — | — | — | — | — | — | — | — | PASS |" in t  # HO x6, $2k, DD, stale, skips


def test_stock_graded_with_debit_bar():
    assert structure_of("breakout_up", "stock") == "stock_long"
    assert structure_of("breakout_up") == "call_debit"
    assert KIND["stock_long"] == "debit"
    assert WIN_BAR[KIND["stock_long"]] == 0.45
    ok, reasons = in_sample_pass(M(wr=0.5), KIND[structure_of("bb_lower", "stock")])
    assert "win_rate" not in reasons


def test_avg_r():
    from desk.backtest.metrics import summarize
    from desk.backtest.simulate import TradeResult

    def tr(pnl, max_loss):
        return TradeResult("A", "c", "stock_long", date(2025, 6, 2), date(2025, 6, 5), "stop",
                           pnl, max_loss, ())
    # R = pnl / max_loss (position totals): +2R, -1R, +0.5R; no-risk trade excluded from R.
    m = summarize([tr(200.0, 100.0), tr(-50.0, 50.0), tr(25.0, 50.0), tr(10.0, 0.0)])
    assert m.avg_r == pytest.approx((2.0 - 1.0 + 0.5) / 3)
    assert m.median_r == pytest.approx(0.5)
    # One tight-stop outlier drags avg R; the median stays with the typical trade.
    skewed = summarize([tr(-10.0, 10.0), tr(-10.0, 10.0), tr(5.0, 10.0), tr(500.0, 10.0)])
    assert skewed.avg_r == pytest.approx((-1 - 1 + 0.5 + 50) / 4)
    assert skewed.median_r == pytest.approx((-1 + 0.5) / 2)
    assert summarize([]).median_r == 0.0
    assert m.n == 4 and m.return_pct is None  # signal-level: no portfolio run yet
    assert summarize([]).avg_r == 0.0 and summarize([tr(5.0, 0.0)]).avg_r == 0.0


def test_report_has_vehicle_and_owner_view_columns(tmp_path):
    from collections import Counter
    from dataclasses import replace

    from desk.backtest.report import owner_view

    owner = PortfolioResult(2100.0, 2100.0, 0.0, None, 7, Counter(unaffordable=3, cash_limit=2,
                                                                  open_risk_cap=4), 0.05)
    assert owner_view(owner) == "7 taken / 5 unaffordable, +5.0%"
    stock = Candidate("bb_lower", (), (("k", "a|b"),), "stock")
    is_m = replace(M(), avg_r=0.4567, median_r=-0.25, return_pct=0.1234)
    rows = [ReportRow(stock, "stock_long", is_m, None, None, "PASS", owner_view=owner_view(owner)),
            ReportRow(C(x=1), "put_credit", M(), None, None, "FAIL: win|rate")]
    p = tmp_path / "nested" / "dir" / "r.md"  # parent created
    write_report(p, rows, {})
    t = p.read_text()
    head = next(l for l in t.splitlines() if l.startswith("| Setup"))
    cols = [c.strip() for c in head.strip("|").split("|")]
    assert cols[:2] == ["Setup", "Vehicle"]
    for name in ("IS avg R", "IS median R", "IS % return (notional)", "HO avg R",
                 "HO median R", "HO % return (notional)", "$2k view"):
        assert name in cols
    assert cols.index("IS median R") == cols.index("IS avg R") + 1
    assert cols.index("HO median R") == cols.index("HO avg R") + 1
    body = [l for l in t.splitlines() if l.startswith("| bb_lower") or l.startswith("| double")]
    assert len(body) == 2
    assert all(l.count(" | ") == len(cols) - 1 for l in body)  # '|' in cells is escaped
    assert "| bb_lower | stock |" in body[0] and "k=a\\|b" in body[0]
    assert "| +0.46R | -0.25R | +12.3% |" in body[0] and "| 7 taken / 5 unaffordable, +5.0% |" in body[0]
    assert "| double_bottom | option |" in body[1] and "FAIL: win\\|rate" in body[1]
    assert "- Limits: PER_TRADE 5%, OPEN_RISK 30%, DAILY_LOSS 5%, KILL_FRAC 75%, PER_TICKER 10%" in t
    assert "- NOTIONAL_START: $25,000" in t and "- OWNER_EQUITY: $2,000" in t
    assert ("- P&L ($) = every signal at natural size with no portfolio limits; % return = the "
            "notional book with all limits, compounding — the two can differ in sign.") in t
    write_report(p, rows, {}, notional=50_000.0, owner_equity=5_000.0)
    t = p.read_text()
    assert "- NOTIONAL_START: $50,000" in t and "- OWNER_EQUITY: $5,000" in t
    assert "| $5k view |" in t


def test_buy_and_hold_return():
    import pandas as pd
    from desk.backtest.metrics import buy_and_hold
    idx = pd.to_datetime(["2024-01-31", "2024-02-01", "2025-06-30", "2025-12-31", "2026-01-02"])
    df = pd.DataFrame({"close": [90.0, 100.0, 120.0, 142.8, 150.0]}, index=idx)
    # first close on/after start, last close on/before end
    assert buy_and_hold(df, date(2024, 2, 1), date(2025, 12, 31)) == pytest.approx(0.428)
    assert buy_and_hold(df, date(2024, 2, 1), date(2026, 12, 31)) == pytest.approx(0.5)
    assert buy_and_hold(df, date(2027, 1, 1), date(2027, 6, 1)) is None
