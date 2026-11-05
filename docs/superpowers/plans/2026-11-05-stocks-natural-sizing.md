# Stocks, Natural Sizing and Per-Ticker Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extend the chart-setup backtest with three things, then re-run stage 1:
- buy-only stock trades for bullish setups;
- option spreads sized at their natural width, under percentage loss limits on a notional account;
- per-ticker risk and conflict rules in place of one-trade-per-ticker, plus de-duplication of pattern instances.

**Architecture:**
- A new `desk/backtest/limits.py` holds the percentage limits.
- `Candidate` gains a `vehicle` ("option" or "stock").
- Option construction picks a natural width and a quantity.
- A new `desk/backtest/stock.py` builds and simulates stock trades into the same `TradeResult`.
- `signal_level` replaces self-stacking with pattern-instance de-duplication.
- `portfolio` is rewritten around the percentage limits, re-sizing each trade to the current equity.
- Metrics and the report add R-multiples, % return and a view of the owner's $2,000 account.

The live bot is not touched. `desk/risk.py` stays as is for v0.1.

**Tech Stack:** Python 3.11+, pandas, pytest. This plan uses the existing modules from plan `2026-11-05-chart-setups-backtest.md`.

**Spec:** `docs/superpowers/specs/2026-11-05-chart-setups-design.md` §8.1–8.3. They win over §3–§4.

## Global Constraints

- Do not modify the live-bot modules: `desk/runner.py`, `desk/sync.py`, `desk/journal.py`, `desk/__main__.py`, `desk/strategy/` and `desk/risk.py`.
- Tests:
  - Run with `/Users/srinum/Documents/Personal_Projects/.venv/bin/python -m pytest -q -p no:cacheprovider` in the foreground. 283 tests pass now.
  - Tests never touch the network.
- Limits are percentages of current equity (§8.2). The values, exactly:
  - `PER_TRADE = 0.05`, `OPEN_RISK = 0.30`, `DAILY_LOSS = 0.05`, `KILL_FRAC = 0.75`, `PER_TICKER = 0.10`
  - `NOTIONAL_START = 25_000.0`, `OWNER_EQUITY = 2_000.0`
- Stock trades:
  - Buy-only, bullish setups only.
  - Stop = `invalid_below`. Target = the setup's target if it has one, else entry + 2 × (entry − stop).
  - Time exit after 30 trading days.
  - Slippage is 0.05% of price per side, and commission is 0.
  - Whole shares only. Position cost ≤ 100% of equity.
- Option width: the long strike is the listed strike nearest to **1 × ATR14 (raw)** beyond the short strike, and at least one strike away. Quantity = floor(per-trade limit ÷ unit max loss). A quantity of 0 gives `Skip("over_cap")`.
- Per-ticker rules (§8.3):
  - The sum of open worst-case losses on a ticker must be ≤ 10% of equity, else the reason is `ticker_risk_cap`.
  - An opposite-direction idea on a ticker with an open trade is blocked as `conflicting_position`.
  - `iron_condor` is neutral and never conflicts.
- Pattern de-dup: for the same (ticker, candidate), a new signal is a new instance only if:
  - its level differs from the last instance's level by more than 0.5 × the signal's ATR, **or**
  - it comes after the last instance's trade has exited.

  The level is `floor` if set, else `ceiling`; for condors it is the pair.
- Proof bars are unchanged. `stock_long` is graded with the **debit** bars (win rate ≥ 0.45).
- The existing held-out discipline is unchanged.

## Review Focus

1. **Resizing must not leak the future.** The portfolio re-sizes each trade by the equity **on its entry day**, and only realised P&L up to that day counts. Pinned by `test_resize_uses_entry_day_equity` (Task 5).
2. **Scaled P&L must stay inside bounds.** With quantity q, pnl lies in `[−q·(unit_max_loss + unit fees), q·unit_max_gain]`. Pinned by `test_scaled_pnl_bounds` (Task 5).
3. **Stock gap-through-stop.** If the price opens below the stop, the stock exits at that day's close. The loss can then exceed the planned R, and must not be clamped to 1R. Pinned by `test_stock_gap_below_stop_realises_full_loss` (Task 3).
4. **Pattern de-dup must not drop genuinely new patterns,** such as a re-test at a new level two days later. Pinned by `test_new_level_is_new_instance` (Task 4).
5. **Unaffordable at $2,000 is reported, not hidden.** The $2,000 portfolio view counts trades whose unit max loss exceeds 5% of $2,000 as `unaffordable`. Pinned by `test_owner_view_counts_unaffordable` (Task 5).

---

### Task 1: Limits, the stock vehicle on candidates, and grading kind

**Files:**
- Create: `desk/backtest/limits.py`
- Modify: `desk/setups/candidates.py`, `desk/setups/registry.py` (if the grid lives there), `desk/backtest/proof.py`
- Test: `tests/setups/test_setups.py`, `tests/backtest/test_proof.py`, `tests/backtest/test_limits.py`

**Interfaces:**
- Produces:
  - `limits.py` constants (Global Constraints), plus `per_trade_limit(equity) -> float` (= 0.05·equity).
  - `Candidate(setup, filters, params, vehicle: Literal["option","stock"] = "option")`. `.id` hashes all four fields.
  - `enumerate_candidates()` returns the 322 option candidates plus stock candidates for each bullish setup: double_bottom, triple_bottom, range_floor, hammer_support, bb_lower, golden_cross, breakout_up and cup_handle.
    - Stock candidates carry only detector params, with no `buffer_atr` or `dte`.
    - The total is **399** (77 stock).
  - `proof.KIND["stock_long"] = "debit"`.
  - `proof.structure_of(setup, vehicle="option")` returns `"stock_long"` for stock.
- [ ] Tests:
  - `test_enumeration_count_399_and_77_stock`
  - `test_stock_candidates_only_bullish_and_no_construction_params`
  - `test_candidate_id_includes_vehicle`
  - `test_limits_values_exact`
  - `test_stock_graded_with_debit_bar`
- [ ] Run them and confirm they fail. Implement. Then run the suite and confirm it is green. Commit with `feat(backtest): % limits and stock vehicle on candidates`.

### Task 2: Natural option width and quantity

**Files:**
- Modify: `desk/backtest/construct.py`
- Test: `tests/backtest/test_construct.py`

**Interfaces:**
- `build(..., equity: float = NOTIONAL_START, ...)`:
  - The cap is `per_trade_limit(equity)`, which replaces `desk.risk.per_trade_cap`.
  - `Position` gains `qty: int`.
  - `entry_net`, `width`, `max_loss`, `max_gain` and `entry_fees` stay **per unit** (one spread).
- Width rules:
  - **Credit:** short strike as today. Long strike = the listed strike nearest `short ∓ atr_raw`, at least one strike away. Ties go to the narrower strike.
  - **Condor:** each side uses its own nearest-ATR width. `max_loss` = (max(side widths) − total net)·100.
  - **Debit:** long strike as today (first listed ≥ close for calls). Short strike = the highest listed ≤ `target_raw`, with no cap-driven shrinking.
- Quantity: `qty = floor(cap / max_loss)`. If `qty == 0`, the result is `Skip("over_cap")`. The existing credit checks stay (`credit_ge_width`, `credit_too_low`).
- [ ] Tests:
  - `test_credit_long_strike_nearest_one_atr`
  - `test_qty_fills_five_percent`
  - `test_over_cap_when_one_unit_exceeds_limit`
  - `test_debit_short_at_target_not_shrunk`
  - `test_condor_max_loss_uses_wider_side`

  Update the existing tests that assumed the $75 cap.
- [ ] Run, implement, then run the suite. Commit with `feat(backtest): natural spread width and quantity under 5% limit`.

### Task 3: Stock trades

**Files:**
- Create: `desk/backtest/stock.py`
- Modify: `desk/backtest/simulate.py` (add `qty` and `unit_max_loss` to `TradeResult`, and scale P&L by qty)
- Test: `tests/backtest/test_stock.py`, `tests/backtest/test_simulate.py`

**Interfaces:**
- `TradeResult` gains:
  - `qty: int = 1`
  - `unit_max_loss: float` (dollars per unit)
  - `direction: Literal["bull","bear","neutral"]`

  For option trades, `simulate` now multiplies `pnl` and `marks` by `pos.qty`, and fees by `pos.qty`. Direction comes from the structure: put_credit, call_debit and stock_long are bull; call_credit and put_debit are bear; iron_condor is neutral.
- `StockPosition(ticker, candidate_id, entry_day, entry_price, stop, target, qty, entry_fees=0.0)`
- `build_stock(signal, entry_day, raw_df, factor, equity=NOTIONAL_START, earnings=None) -> StockPosition | Skip`:
  - `entry_price = raw close on entry_day × (1 + 0.0005)`.
  - `stop` and `target` are converted with `to_raw`. When there is no target, use 2R.
  - The skip reasons are:
    - `no_stop` when `invalid_below` is None, or when `stop ≥ entry`;
    - `earnings_blackout` when an earnings date falls within the 30 trading days after entry_day;
    - `over_cap` when `qty = min(floor(cap/(entry−stop)), floor(equity/entry))` is 0.
- `simulate_stock(pos, raw_df) -> TradeResult`. It checks each trading day after entry, in this order:
  1. **Stop:** the raw close is ≤ stop, so exit at `close × (1 − 0.0005)` (`stop`).
  2. **Target:** the raw close is ≥ target, so exit at `close × (1 − 0.0005)` (`target`).
  3. **Time exit:** the 30th trading day is reached (`time_exit`).
  4. **End of data:** `data_end`.

  Other fields:
  - `pnl = (exit − entry) × qty`
  - `max_loss = unit_max_loss × qty`, where `unit_max_loss = entry − stop`
  - `marks` are daily close-based
  - `structure = "stock_long"`
- [ ] Tests:
  - `test_stock_qty_from_risk_and_cash_cap`
  - `test_stock_2r_target_when_setup_has_none`
  - `test_stock_stop_exit`
  - `test_stock_target_exit`
  - `test_stock_time_exit_30_days`
  - `test_stock_gap_below_stop_realises_full_loss`
  - `test_option_pnl_scales_with_qty`
- [ ] Run, implement, then run the suite. Commit with `feat(backtest): buy-only stock trades`.

### Task 4: Pattern-instance de-dup and vehicle routing in signal_level

**Files:**
- Modify: `desk/backtest/run.py`
- Test: `tests/backtest/test_run.py`

**Interfaces:**
- `signal_level(candidate, tickers, start, end, ctx)` routes on `candidate.vehicle`:
  - **option:** `build` then `simulate`;
  - **stock:** `build_stock` then `simulate_stock`.

  The split check `split_in_window` applies to both vehicles.
- The current `busy_until` self-stacking rule is replaced by the de-dup rule in Global Constraints. Keep the state per (ticker, candidate): the last instance's level and its trade's exit_day.
- [ ] Tests:
  - `test_same_level_consecutive_days_is_one_instance`
  - `test_new_level_is_new_instance`
  - `test_same_level_after_exit_is_new_instance`
  - `test_stock_candidate_routes_to_stock_builder`
- [ ] Run, implement, then run the suite. Commit with `feat(backtest): pattern-instance de-dup; stock routing`.

### Task 5: Percentage-limit portfolio, re-sizing, and the owner view

**Files:**
- Modify: `desk/backtest/run.py`
- Test: `tests/backtest/test_run.py`

**Interfaces:**
- `portfolio(trades, start_equity=NOTIONAL_START) -> PortfolioResult`. It no longer uses `desk.risk.check`.
- For each entry, in the existing deterministic order, after that day's exits settle:
  - Compute `cap = PER_TRADE·equity`.
  - Compute `q = floor(cap / t.unit_max_loss)`. Stocks also get `min(q, floor(equity / entry_price_per_share))`; carry `unit_cost` on `TradeResult` for stocks, and use 0 for options.
  - If `q == 0`, block the entry as `unaffordable`.
  - Scale the trade's pnl and marks by `q / t.qty`.
- Blocks, in this order:
  1. `kill_switch` (sticky; MTM equity ≤ KILL_FRAC × peak, checked daily as now)
  2. `daily_loss_limit` (realised today + min(0, open marks) ≤ −DAILY_LOSS × equity)
  3. `open_risk_cap` (open worst-case + new > OPEN_RISK × equity)
  4. `ticker_risk_cap` (same-ticker open worst-case + new > PER_TICKER × equity)
  5. `conflicting_position`
- `PortfolioResult` gains:
  - `return_pct` (`final/start − 1`)
  - `max_drawdown_frac` (as now)
  - `blocked: Counter` including the new reasons
  - `taken: int`
- [ ] Tests:
  - `test_resize_uses_entry_day_equity`
  - `test_scaled_pnl_bounds`
  - `test_ticker_risk_cap_allows_two_blocks_third`
  - `test_conflicting_position_blocked_condor_exempt`
  - `test_owner_view_counts_unaffordable`, which runs the same trades at `start_equity=2000`

  Update the existing portfolio tests to the percentage limits.
- [ ] Run, implement, then run the suite. Commit with `feat(backtest): % limits portfolio with per-ticker and conflict rules`.

### Task 6: R-multiples, % return, report and CLI

**Files:**
- Modify: `desk/backtest/metrics.py`, `desk/backtest/report.py`, `desk/backtest/proof.py` (if needed), `scripts/backtest.py`
- Test: `tests/backtest/test_proof.py`, `tests/backtest/test_cli.py`

**Interfaces:**
- `Metrics` gains:
  - `avg_r: float` (mean of `pnl / max_loss`)
  - `return_pct: float | None` (filled from the portfolio run when one is available)
- New report columns: `vehicle`, `avg R`, `% return (notional)`, and `$2k view` (in the form `taken/unaffordable, % return`).
- The report header shows the limits, `NOTIONAL_START` and `OWNER_EQUITY`.
- CLI flags: `--notional` (default 25000) and `--owner-equity` (default 2000).
  - `stage1_settings` records the limits, the notional and the owner equity.
  - stage2 refuses a mismatch on these, as it already does for the fee.
  - stage1 also runs a per-candidate portfolio at the notional size and at the owner size, for the `% return` and `$2k view` columns.
- [ ] Tests:
  - `test_avg_r`
  - `test_report_has_vehicle_and_owner_view_columns`
  - `test_stage2_refuses_notional_mismatch`
  - `test_cli_stock_candidates_present_in_stage1_report` (using the fake history)
- [ ] Run, implement, then run the suite. Commit with `feat(backtest): R-multiples, % return, owner view in report and CLI`.

**After Task 6 (controller):**
1. Stop the old $500 stage-1 job if it is still running (`systemctl stop od-backtest-stage1`).
2. Archive its outputs to `backtests/superseded-500/`.
3. Deploy the new code and re-run stage 1 with the same 14 tickers. The cached history is reused.
4. Bring the report to the owner.
5. Stage 2 runs only after the owner has seen it.
