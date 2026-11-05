# Chart Setups Backtest Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a daily-bar chart-setup library and a backtest that tests every setup side by side on real
Alpaca option prices. The backtest reports each one against the owner's proof bars, using strict
in-sample / held-out discipline. It also renders the chart images that alerts will use.

**Architecture:** This is a new library on top of the existing `desk` package.
- `desk/ta/` holds causal indicators and pattern detectors on pandas DataFrames.
- `desk/setups/` turns those detectors into `Signal`s (direction plus chart levels) and enumerates the
  candidates (setup × filters × params).
- `desk/backtest/` loads and caches Alpaca history in SQLite, builds option positions whose strikes sit at
  the chart levels, simulates each trade day by day with a fill and fee model, and runs a signal-level
  pass and a $500 portfolio pass using the existing `desk.risk.check`. It then grades the results against
  the proof bars and keeps a ledger of every candidate tried.
- `desk/charts.py` renders a signal as a PNG.

The live bot is not touched.

**Tech Stack:** Python 3.11+, pandas, numpy, mplfinance (charts), yfinance (earnings dates only), stdlib
sqlite3, pytest. The existing `requests` / `AlpacaClient` is used for Alpaca data.

**Spec:** `docs/superpowers/specs/2026-11-05-chart-setups-design.md` (amends
`docs/superpowers/specs/2026-11-03-options-desk-design.md`)

## Global Constraints

- Python `>=3.11`. The new deps go in an optional extra `backtest` in `pyproject.toml`:
  `pandas>=2.2`, `numpy>=1.26`, `mplfinance>=0.12.10b0`, `yfinance>=0.2.40`. Base `dependencies` stay
  unchanged.
- Do not modify the live-bot modules (`desk/runner.py`, `desk/sync.py`, `desk/journal.py`,
  `desk/__main__.py`, `desk/strategy/`). Reading or importing them is fine.
- Run tests with `/Users/srinum/Documents/Personal_Projects/.venv/bin/python -m pytest -q -p no:cacheprovider`
  from the worktree root. The whole suite must stay green.
- Tests never touch the network. Network code is tested with a fake client.
- Never print, log, or write API keys. The keys come from `desk.config.Settings` (`.env`).
- **Daily bars only. Signals use only bars up to and including the signal day.** Pivots count only once
  confirmed (§ Task 3).
- Per-trade loss cap = `desk.risk.per_trade_cap(equity)`, which is $75 at $500. Defined-risk structures
  only. Quantity is always 1.
- Windows (spec §4.5):
  - `IN_SAMPLE = (2024-02-01, 2025-12-31)`
  - `HELD_OUT = (2026-01-01, 2026-10-31)`
  - Trades are assigned to a window by entry date.
- Proof bars (spec §4.5):
  - Total trades ≥ 30 over the full window; held-out trades ≥ 10.
  - Win rate ≥ 0.65 for credit structures (put_credit, call_credit, iron_condor); ≥ 0.45 for debit
    structures (call_debit, put_debit).
  - Net P&L after fees > 0 overall, and > 0 in 2024 and in 2025 each.
  - The held-out window alone meets the win-rate and P&L > 0 bars.
  - The $500 portfolio run never reaches the kill switch (equity ≤ 0.75 × peak).
  - **A win means net P&L after fees > 0.**
- Fee default: `0.03` per contract per leg per side (Robinhood-style). It is configurable; the owner's
  Schwab rate is about `0.515`.

## Review Focus

1. **Lookahead.** A signal on day *i* must be identical whether the detector sees bars `[:i+1]` or the
   whole history. This is pinned by `test_no_lookahead_truncation_invariance` (Task 4).
2. **Stock splits.** Levels are computed on split-adjusted bars, but option strikes are in raw prices
   (NVDA 10:1 on 2024-06-10, AVGO 10:1 on 2024-07-15). Levels must be converted to raw prices on the entry
   day. Pinned by `test_levels_converted_to_raw_across_split` (Task 6).
3. **Missing option bars.** Strikes nobody traded that day have no bar. Entry needs a same-day bar on every
   leg. Exits on stale prices add a penalty. Pinned by `test_entry_skipped_without_leg_bar` (Task 6) and
   `test_stale_exit_penalised` (Task 7).
4. **Expiry on a non-trading day.** Settle using the underlying close on the last trading day on or before
   expiry, at intrinsic value. Pinned by `test_expiry_settles_intrinsic_last_trading_day` (Task 7).
5. **Peeking at held-out twice.** A second held-out run must be refused unless `--rerun-reason` is given,
   and the reason is written to the ledger. Pinned by `test_held_out_second_run_refused` (Task 9).

---

### Task 1: Dependencies and the cached history loader

**Files:**
- Modify: `pyproject.toml` (add the `backtest` extra and the `desk.backtest` / `desk.ta` /
  `desk.setups` packages, which the existing `desk*` include already covers)
- Create: `desk/backtest/__init__.py`, `desk/backtest/history.py`
- Test: `tests/backtest/test_history.py` (plus `tests/backtest/__init__.py`)

**Interfaces:**
- Consumes: `desk.broker.alpaca.AlpacaClient._call(method, base, path, params=...) -> (ok, json)`;
  `desk.broker.alpaca.parse_occ`; `Settings.ALPACA_TRADING_URL`, `Settings.ALPACA_DATA_URL`.
- Produces:
  - `Contract(symbol: str, underlying: str, expiry: date, right: Literal["call","put"], strike: float)`,
    a frozen dataclass.
  - `History(client, cache_path: str, max_per_minute: int = 180)` with these methods:
    - `stock_bars(symbol, start: date, end: date, adjustment: Literal["all","raw"]) -> pd.DataFrame`.
      The index is a `DatetimeIndex` of dates (tz-naive). Columns are `open, high, low, close, volume`
      (floats).
    - `contracts(underlying, expiry: date, right) -> list[Contract]`. This queries `status=active` and
      `status=inactive` and merges them.
    - `expiries(underlying, start: date, end: date) -> list[date]`, sorted.
    - `option_bars(symbols: list[str], start: date, end: date) -> dict[str, pd.DataFrame]`. Columns are
      `close, volume`. A symbol with no trades is an empty frame.

  Data endpoints:
  - stock bars: `/v2/stocks/{sym}/bars` with `timeframe=1Day`, `feed=sip`
  - contracts: `/v2/options/contracts`
  - option bars: `/v1beta1/options/bars` (batch up to 100 symbols)

  Follow `next_page_token` up to `desk.broker.alpaca.MAX_PAGES`.

- [ ] **Step 1: Write the failing tests** with a `FakeClient` that records calls and returns canned JSON.
  - `test_stock_bars_parses_and_caches`: the first call hits the client. A second identical call makes
    zero client calls. Assert the frame equals the canned bars and that `close` is a float.
  - `test_contracts_merges_active_and_inactive`: canned active and inactive pages. Assert the union is
    deduped by symbol and the `strike` values are parsed.
  - `test_option_bars_batches_100_and_empty_symbol`: 150 symbols makes 2 calls. A symbol absent from the
    response becomes an empty frame.
  - `test_pagination_follows_token_and_caps`: a repeating token stops and raises `HistoryError`, never
    loops forever.
  - `test_failed_call_raises_history_error`: `_call` returns `(False, None)`, so `HistoryError` is raised
    and nothing is cached.
- [ ] **Step 2:** Run `... -m pytest tests/backtest/test_history.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement `desk/backtest/history.py`.**
  - Cache: one SQLite file with tables `stock_bars(symbol, adjustment, day, o,h,l,c,v)`,
    `contracts(underlying, expiry, right, symbol, strike)`, `option_bars(symbol, day, close, volume)`, and
    `fetched(kind, key, start, end)` recording which ranges are complete, so cached ranges are never
    re-fetched.
  - Throttle with a sliding one-minute window.
  - `HistoryError(Exception)` is raised on any failed or looping fetch.
- [ ] **Step 4:** Run the tests. Expected: PASS. Then run the full suite: green.
- [ ] **Step 5: Commit** with `feat(backtest): cached Alpaca history loader`.

### Task 2: Causal indicators

**Files:**
- Create: `desk/ta/__init__.py`, `desk/ta/indicators.py`
- Test: `tests/ta/test_indicators.py` (plus `tests/ta/__init__.py`)

**Interfaces:**
- Produces (all pure; Series in, Series out, aligned to the input index, NaN during warm-up):
  - `sma(s, n)`
  - `ema(s, n)` with `adjust=False`
  - `atr(df, n=14)` with Wilder smoothing
  - `rsi(s, n=14)` with Wilder smoothing
  - `macd(s, fast=12, slow=26, signal=9) -> pd.DataFrame[macd, signal, hist]`
  - `reverse_macd(s, fast=12, slow=26, signal=9) -> pd.Series`
  - `bollinger(s, n=20, k=2.0) -> pd.DataFrame[mid, upper, lower]` (population std, `ddof=0`)
  - `heikin_ashi(df) -> pd.DataFrame[ha_open, ha_high, ha_low, ha_close]`
  - `features(df) -> pd.DataFrame`, which adds these columns: `sma20, sma50, sma200, atr14, rsi14,
    macd, macd_signal, macd_hist, rmacd, bb_mid, bb_upper, bb_lower, ha_open, ha_close, vol20` (where
    `vol20` = 20-day SMA of volume)

- [ ] **Step 1: Write the failing tests:**
  - `test_sma_ema_known_values`: on `[1..10]`, `sma(…,3).iloc[-1] == 9`, and `ema` matches pandas
    `ewm(span=n, adjust=False)`.
  - `test_rsi_all_up_is_100_and_flat_is_nan_or_50`
  - `test_bollinger_band_width`: on a constant series, upper == lower == mid.
  - `test_reverse_macd_price_flips_cross`: append the returned price `P` as the next close. The
    recomputed `macd - signal` on that bar is ≈ 0 (`abs < 1e-6`).
  - `test_heikin_ashi_first_and_recursive`
  - `test_features_causal`: `features(df.iloc[:k]).iloc[-1]` equals `features(df).iloc[k-1]` for
    k = 220, 300.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.** Reverse MACD is the next-bar close at which MACD equals its signal line. With
  `a_n = 2/(n+1)` and `E12, E26, S` taken at bar *i*:

  ```
  P = (S - (1 - a12)·E12 + (1 - a26)·E26) / (a12 - a26)
  ```

  Heikin-Ashi:
  - `ha_close = (o+h+l+c)/4`
  - `ha_open[0] = (o0+c0)/2`
  - `ha_open[i] = (ha_open[i-1] + ha_close[i-1])/2`
  - `ha_high = max(h, ha_open, ha_close)` and `ha_low = min(l, ha_open, ha_close)`
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(ta): causal indicators incl. reverse MACD and Heikin-Ashi`.

### Task 3: Pivots, levels and pattern detectors

**Files:**
- Create: `desk/ta/patterns.py`
- Test: `tests/ta/test_patterns.py`

**Interfaces:**
- Consumes: `features(df)` from Task 2.
- Produces (every function reads only rows `≤ i`; all levels are in the frame's own price units):
  - `pivots(df, i, k=3, lookback=120) -> tuple[list[Pivot], list[Pivot]]`, returning (lows, highs).
    `Pivot(idx: int, price: float)`. A pivot at bar *j* counts only if `j + k ≤ i` (confirmed).
  - `multi_touch(pivots, tol_frac=0.015, min_gap=10, max_gap=60, touches=2|3) -> Level | None`.
    `Level(price: float, touches: int, first_idx: int, last_idx: int)`. The level price is the mean of
    the touching pivots. The cluster is the most recent qualifying one.
  - `double_bottom(df, i, p)`, `triple_bottom(df, i, p)`, `double_top(df, i, p)`, `triple_top(df, i, p)`,
    each `-> Level | None`.
    - Bottoms require the highest high between the first and last touch to be at least
      `p["bounce_atr"] × atr14[i]` above the level. Tops mirror this.
    - The pattern is live on bar *i* only if `close[i]` is within `[level, level + p["near_atr"]·atr14[i]]`
      (bottoms), or the mirror for tops.
  - `trading_range(df, i, p) -> tuple[Level, Level] | None` (floor, ceiling).
    - Both have ≥ 2 touches in the last `p["range_bars"]` bars.
    - Every close in the last 20 bars lies within `[floor − 0.5·atr, ceiling + 0.5·atr]`.
    - `ceiling − floor ≥ p["min_height_atr"]·atr14[i]`.
  - `breakout(df, i, level: float, direction) -> bool`:
    - `close[i]` beyond the level by ≥ `0.25·atr14[i]`;
    - `volume[i] ≥ 1.5·vol20[i]`;
    - `close[i-1]` not beyond the level.
  - `hammer(df, i) -> bool` and `shooting_star(df, i) -> bool`.
    - Hammer: `body = max(|c−o|, 0.001·c)`; lower wick ≥ 2·body; upper wick ≤ 0.5·body;
      `close[i-5] > close[i]`.
    - Shooting star mirrors it.
  - `cup_handle(df, i, p) -> CupHandle | None`, where `CupHandle(rim: float, cup_low: float, handle_low: float)`.
    - Left rim = the max high in `[i-150, i-30]`.
    - Cup low is 12–35% below the left rim.
    - The right rim (max high after the cup low) is within 5% of the left rim.
    - After the right rim, the handle pulls back ≤ 12% over 5–25 bars, and the handle low stays above the
      cup's midpoint.
    - Trigger: `breakout(df, i, rim, "bull")`, where `rim = max(left, right)`.
  - `cross(df, i, fast="sma50", slow="sma200") -> Literal["golden","death"] | None`: a cross on bar *i*
    exactly.

- [ ] **Step 1: Write the failing tests** with hand-built frames (a helper `make_df(closes, highs=None,
  lows=None, vols=None)` in `tests/ta/conftest.py`):
  - `test_pivot_needs_k_bars_to_confirm`: a low at bar 50 is absent at `i=52` and present at `i=53`
    (k=3).
  - `test_double_bottom_detected_and_needs_bounce`: two lows at 100.0 and 100.8, 20 bars apart, with a 6
    ATR bounce between, gives a Level of ≈ 100.4. The same series with a 1 ATR bounce gives None.
  - `test_double_bottom_rejects_gap_outside_10_60`
  - `test_triple_top_requires_three_touches`
  - `test_range_floor_ceiling_and_min_height`
  - `test_breakout_needs_volume_and_fresh_cross`
  - `test_hammer_and_shooting_star_shapes`, including a zero-body (doji-like) candle that doesn't divide
    by zero
  - `test_cup_handle_happy_path_and_too_deep_rejected`: a depth of 40% gives None.
  - `test_golden_and_death_cross_exact_bar`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement** using the parameter names above. `p` is a plain dict and its keys are listed in
  Task 4's grids.
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(ta): confirmed pivots, multi-touch levels, chart patterns`.

### Task 4: Signals, setup registry, filters and candidate enumeration

**Files:**
- Create: `desk/setups/__init__.py`, `desk/setups/signal.py`, `desk/setups/registry.py`,
  `desk/setups/filters.py`, `desk/setups/candidates.py`
- Test: `tests/setups/test_setups.py` (plus `tests/setups/__init__.py`)

**Interfaces:**
- Consumes: Tasks 2–3.
- Produces:
  - `Signal`, a frozen dataclass:
    - `ticker: str`
    - `day: date` (the bar whose close confirmed it)
    - `setup: str`
    - `direction: Literal["bull","bear","neutral"]`
    - `structure: Literal["put_credit","call_credit","iron_condor","call_debit","put_debit"]`
    - `floor: float | None`, `ceiling: float | None`
    - `invalid_below: float | None`, `invalid_above: float | None`
    - `target: float | None`
    - `note: str`, one plain sentence such as "AAPL bounced off $212 support three times; selling puts
      below it."
  - `SetupSpec(name: str, detect: Callable[[pd.DataFrame, int, str, dict], Signal | None],
    grid: dict[str, list])`. The detector args are (features frame, i, ticker, params).
  - `SETUPS: dict[str, SetupSpec]` with exactly these names and mappings:

    | name | direction / structure | levels |
    |---|---|---|
    | `double_bottom`, `triple_bottom` | bull / put_credit | floor = level; invalid_below = level − 0.5·atr |
    | `double_top`, `triple_top` | bear / call_credit | ceiling = level; invalid_above = level + 0.5·atr |
    | `range_condor` | neutral / iron_condor | floor, ceiling; invalid both sides at ±0.5·atr |
    | `range_floor` | bull / put_credit | floor of the range (close in the lower third of the range) |
    | `range_ceiling` | bear / call_credit | ceiling of the range (close in the upper third) |
    | `breakout_up` | bull / call_debit | level = range ceiling or a double/triple-top level; target = level + (ceiling − floor) or + 3·atr; invalid_below = level − 0.25·atr |
    | `breakdown` | bear / put_debit | mirror of `breakout_up` |
    | `cup_handle` | bull / call_debit | target = rim + (rim − cup_low); invalid_below = handle_low |
    | `hammer_support` | bull / put_credit | a hammer whose low is within 0.5·atr of a ≥2-touch support level |
    | `star_resistance` | bear / call_credit | mirror of `hammer_support` |
    | `bb_lower` | bull / put_credit | `close ≤ bb_lower`; floor = min(low[i], bb_lower); target = bb_mid; invalid_below = floor − 0.5·atr |
    | `bb_upper` | bear / call_credit | mirror of `bb_lower` |
    | `golden_cross` | bull / put_credit | floor = nearest ≥2-touch support below close |
    | `death_cross` | bear / call_credit | ceiling = nearest ≥2-touch resistance above close |

    Grids (the complete list; nothing else is tuned):
    - Multi-touch setups (double/triple bottom/top): `near_atr ∈ {0.5, 1.5}`, with `bounce_atr = 3` fixed
    - Range setups: `range_bars ∈ {40, 60}`, with `min_height_atr = 4` fixed
    - All other detector params: a single fixed point
    - Every setup also takes `buffer_atr ∈ {0, 0.5}`. This is a construction param, passed through to
      Task 6.
    - `dte` is fixed per structure: credit structures 38, debit structures 30. These are also passed
      through to Task 6.
    - The total is `4·2·2·7 + 3·2·2·7 + 9·2·7 = 322` candidates, which fits under the cap of 400.
  - `FILTERS: dict[str, Callable[[pd.DataFrame, int, str], bool]]` (frame, i, direction). The names:
    - `trend`: bull needs `sma50 > sma200`; bear the reverse; neutral always passes.
    - `macd`: bull needs `macd > macd_signal`; bear the reverse.
    - `rmacd`: bull needs `close ≥ rmacd`; bear needs `close ≤ rmacd`.
    - `rsi`: bull needs `rsi14 ≤ 60`; bear needs `rsi14 ≥ 40`.
    - `heikin_ashi`: bull needs the last 2 HA candles green (`ha_close > ha_open`); bear the reverse.
    - `bb_inside`: neutral needs the close between the bands.
  - `FILTER_SETS = [(), ("trend",), ("macd",), ("rmacd",), ("rsi",), ("heikin_ashi",), ("trend","macd")]`
  - `Candidate(setup: str, filters: tuple[str, ...], params: tuple[tuple[str, object], ...])`, frozen,
    with a `.id` property (first 10 hex chars of the sha1 of the canonical JSON).
  - `enumerate_candidates(max_candidates: int = 400) -> list[Candidate]`. This is the full product of
    setup × FILTER_SETS × grid. It raises `ValueError` if the count exceeds `max_candidates`.
  - `scan(df_features, ticker, candidate) -> list[Signal]`. It returns signals for every bar *i* where
    the detector fires and all filters pass. Bars with NaN in any field the detector or filters use are
    skipped.

- [ ] **Step 1: Write the failing tests:**
  - `test_registry_names_exact`: `set(SETUPS) == {…all 16 names above…}`
  - `test_each_setup_fires_on_its_fixture`: one hand-built frame per pattern family, reusing the Task 3
    fixtures. Assert the structure and level fields per the table.
  - `test_filters_block_wrong_direction`
  - `test_enumeration_count_and_cap`: the count is exactly 322, and `max_candidates=10` raises.
  - `test_candidate_id_stable`: the same candidate gives the same id across runs, and the id is
    independent of dict ordering.
  - `test_no_lookahead_truncation_invariance`: on a 600-bar seeded random walk (`numpy.random.default_rng(7)`),
    for every candidate in a 20-candidate sample and every i in 250..599, the signals from
    `scan(features(df.iloc[:i+1]))` restricted to day i equal those from `scan(features(df))` on day i.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement** per the table.
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(setups): signal registry, filters, candidate enumeration`.

### Task 5: Earnings blackout and split factors

**Files:**
- Create: `desk/backtest/calendar.py`, `scripts/fetch_earnings.py`
- Test: `tests/backtest/test_calendar.py`

**Interfaces:**
- Produces:
  - `EarningsCalendar.from_csv(path) -> EarningsCalendar`. The CSV columns are `symbol,date` (ISO).
  - `EarningsCalendar.blocks(symbol, entry: date, until: date) -> bool`. True if any report date falls in
    `[entry, max(until, entry + 7 days)]`. Symbols in `ETFS = {"SPY","QQQ","IWM","DIA","XLF","XLE","XLK","GLD","SLV","TLT"}`
    are never blocked.
  - `EarningsCalendar.has(symbol) -> bool`. A non-ETF symbol missing from the calendar is treated as
    blocked by `blocks`, since unknown means unsafe.
  - `split_factor(adj: pd.DataFrame, raw: pd.DataFrame) -> pd.Series`, computed as `raw.close / adj.close`
    per day. `to_raw(level, factor, day) = level × factor[day]`.
  - `scripts/fetch_earnings.py --symbols … --out data/earnings.csv` uses
    `yfinance.Ticker(s).get_earnings_dates(limit=24)`, keeps dates from 2024-01-01 onwards, and writes the
    CSV. This is a network script and is not unit-tested.

- [ ] **Step 1: Write the failing tests:**
  - `test_blackout_window_and_min_7_days`
  - `test_etf_never_blocked`
  - `test_unknown_stock_blocked`
  - `test_split_factor_10_for_1`: the adjusted close is 100 and the raw close is 1000 before the split day,
    and both are 100 after it. The factor is 10 before and 1 after.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(backtest): earnings blackout and split factors`.

### Task 6: Fill model and level-to-strike construction

**Files:**
- Create: `desk/backtest/fills.py`, `desk/backtest/construct.py`
- Test: `tests/backtest/test_construct.py`

**Interfaces:**
- Consumes:
  - `History.contracts`, `History.expiries`, `History.option_bars` (Task 1)
  - `Signal` (Task 4)
  - `split_factor` / `to_raw` (Task 5)
  - `desk.risk.per_trade_cap`
- Produces:
  - `FillModel`, a frozen dataclass with these fields:
    - `slip_abs: float = 0.02`
    - `slip_frac: float = 0.05`
    - `stale_penalty: float = 0.05`
    - `fee_per_contract: float = 0.03`

    And these methods:
    - `leg(price, side, stale=False) -> float`. A sell gets `price − max(slip_abs, slip_frac·price)`, a
      buy gets `price + same`. When `stale`, the penalty is added against us as well. The result is floored
      at 0.00.
    - `fees(n_legs) -> float`, which equals `n_legs × fee_per_contract`.
  - `Position`, a frozen dataclass:
    - `ticker`, `candidate_id`, `structure`
    - `legs: tuple[LegSpec, ...]`, where `LegSpec(symbol, side, right, strike)`
    - `expiry: date`, `entry_day: date`
    - `entry_net: float`: positive is the credit received (credit structures) or the debit paid (debit
      structures), after slippage, per share
    - `width: float`, `max_loss: float` (dollars), `max_gain: float` (dollars)
    - `invalid_below_raw: float | None`, `invalid_above_raw: float | None`, `target_raw: float | None`
    - `entry_fees: float`
  - `Skip(reason: str)`. The reasons used are exactly: `no_expiry`, `no_strike`, `no_leg_bar`,
    `credit_ge_width`, `credit_too_low`, `over_cap`, `earnings_blackout`.
  - `build(signal, entry_day, history, factor, fills, params, equity=500.0, earnings=None) -> Position | Skip`

  Rules:
  - **Entry day:** the trading day after `signal.day`, priced at that day's option bar closes.
  - **Expiry:** the listed expiry nearest to `entry_day + params["dte"]`, within ±10 days, else `no_expiry`.
  - **Levels:** converted to raw with `to_raw` on `entry_day`.
  - **Buffer:** `buffer = params["buffer_atr"] × atr14_raw` on the signal day.
  - **put_credit:** short = the highest listed put strike ≤ `floor − buffer`. Long = the listed put strike
    below the short giving the **widest** spread with `max_loss ≤ cap`. Try widths in ascending order and
    keep the last that fits.
  - **call_credit:** the mirror, above `ceiling + buffer`.
  - **iron_condor:** both sides with equal width. `max_loss = (width − total_credit)·100`.
  - **Credit checks:**
    - `entry_net ≥ width` gives `credit_ge_width`.
    - `entry_net < 0.10` gives `credit_too_low`.
    - `max_loss = (width − entry_net)·100`
  - **call_debit:** long = the lowest listed call strike ≥ the raw close. Short = the highest listed strike
    ≤ `target_raw`, moved toward the long strike until `entry_net·100 ≤ cap`. If the short is not above the
    long, the result is `no_strike`. `max_loss = entry_net·100` and `max_gain = (width − entry_net)·100`.
  - **put_debit:** the mirror of call_debit.
  - **No leg bar:** any leg without a bar on `entry_day` gives `no_leg_bar`.
  - **Earnings:** if `earnings` is given and `earnings.blocks(ticker, entry_day, expiry)`, the result is
    `earnings_blackout`.

- [ ] **Step 1: Write the failing tests**, using a `FakeHistory` with a hand-made strike ladder and bars:
  - `test_put_credit_short_below_floor_and_widest_fitting_width`: floor $100, strikes every $1, and leg
    prices chosen so the $1 width fits the $75 cap and the $2 doesn't. Assert short 100 and long 99.
  - `test_buffer_moves_short_strike_down`
  - `test_call_credit_mirror`
  - `test_condor_max_loss_one_side`
  - `test_call_debit_targets_level_and_respects_cap`
  - `test_entry_skipped_without_leg_bar`: the result is `Skip("no_leg_bar")`.
  - `test_credit_ge_width_rejected`
  - `test_levels_converted_to_raw_across_split`: the adjusted floor is 100, the factor is 10 on
    entry_day, and the short strike is chosen near 1000.
  - `test_fill_slippage_and_fees`: with sell 1.00, buy 0.50 and default params, the net is
    `(1.00 − 0.05) − (0.50 + 0.025)` = 0.425, and the fees for 2 legs are 0.06.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(backtest): fill model and chart-level option construction`.

### Task 7: Day-by-day trade simulator

**Files:**
- Create: `desk/backtest/simulate.py`
- Test: `tests/backtest/test_simulate.py`

**Interfaces:**
- Consumes: `Position`, `FillModel` (Task 6); `History.option_bars`; the raw daily stock frame.
- Produces:
  - `TradeResult`, a frozen dataclass:
    - `ticker`, `candidate_id`, `structure`
    - `entry_day`, `exit_day`, `exit_reason: str`
    - `pnl: float`, net dollars after all fees
    - `max_loss: float`
    - `marks: tuple[tuple[date, float], ...]`: the unrealised P&L in dollars after each day's close,
      including the exit day
  - `simulate(pos, history, raw_df, fills, exit_params) -> TradeResult`

  The default `exit_params` are:
  - `{"tp_frac": 0.5, "stop_mult": 2.0, "debit_stop_frac": 0.5, "time_exit_days": 7}`

  Each trading day after the entry, the simulator checks these, in this order:
  1. **Expiry:** if the day is the last trading day on or before expiry, settle at intrinsic value from
     the raw close (`expiry`). No closing fees.
  2. **Chart invalidation:** the raw close is below `invalid_below_raw` or above `invalid_above_raw`
     (`invalidation`).
  3. **Money stop.**
     - Credit: the cost to close is ≥ `stop_mult × entry_net`.
     - Debit: the spread value is ≤ `debit_stop_frac × entry_net`.
     - Reason: `stop`.
  4. **Profit target.**
     - Credit: the cost to close is ≤ `tp_frac × entry_net`.
     - Debit: the raw close has reached `target_raw` (`target`).
  5. **Time exit:** `expiry − day ≤ time_exit_days` (`time_exit`).

  Pricing:
  - The cost to close uses `FillModel.leg` on each leg's close that day, with the sides reversed.
  - A leg with no bar that day uses its last known close with `stale=True`.
  - Closing fees are `fills.fees(n_legs)`.
  - `pnl = (credit − cost)·100 − fees` for credit structures, or `(value − debit)·100 − fees` for debit
    structures.

- [ ] **Step 1: Write the failing tests:**
  - `test_credit_take_profit`
  - `test_credit_money_stop`
  - `test_invalidation_beats_profit_on_same_day`
  - `test_debit_target_hit`
  - `test_time_exit`
  - `test_expiry_settles_intrinsic_last_trading_day`: the expiry falls on a Saturday, so it settles on
    Friday's close, and an ITM short put loses intrinsic value capped at the width.
  - `test_stale_exit_penalised`: compared with a fresh bar at the same price, the cost to close is higher
    by `stale_penalty` per stale leg.
  - `test_marks_cover_every_day_and_end_at_pnl_before_fees`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(backtest): day-by-day trade simulator`.

### Task 8: Signal-level runner, $500 portfolio runner and metrics

**Files:**
- Create: `desk/backtest/run.py`, `desk/backtest/metrics.py`
- Test: `tests/backtest/test_run.py`

**Interfaces:**
- Consumes: Tasks 1, 4–7; `desk.risk.check(idea, *, equity, peak_equity, open_risk, day_pnl,
  has_position_on_underlying, kill_switch_reset)`. `check` reads only `idea.max_loss`, so pass a
  `types.SimpleNamespace(max_loss=...)`.
- Produces:
  - `Context(history, earnings, fills, exit_params, feature_frames: dict[str, pd.DataFrame],
    raw_frames: dict[str, pd.DataFrame], factors: dict[str, pd.Series])`
  - `signal_level(candidate, tickers, start: date, end: date, ctx) -> tuple[list[TradeResult], Counter]`
    - Every signal whose entry day falls in `[start, end]` is built and simulated, with no portfolio caps.
    - At most one open trade per (ticker, candidate) at a time, so a setup doesn't stack on itself.
    - The `Counter` tallies `Skip` reasons.
  - `PortfolioResult(final_equity, peak_equity, max_drawdown_frac, kill_switch_day: date | None,
    taken: int, blocked: Counter)`
  - `portfolio(trades: list[TradeResult], start_equity=500.0) -> PortfolioResult`
    - Replay days in order. Exits settle before entries on the same day.
    - On each entry, call `risk.check`, where:
      - `open_risk` = the sum of max_loss of open trades;
      - `day_pnl` = realised today + `min(0, open marks today)`;
      - duplicate-underlying = any open trade on that ticker;
      - `kill_switch_reset=False`.
    - Once the kill switch trips, it stays tripped for the rest of the run.
  - `Metrics(n, wins, win_rate, pnl, pnl_by_year: dict[int, float], expectancy, avg_win, avg_loss,
    worst)`
  - `summarize(trades) -> Metrics`. A win is `pnl > 0`.

- [ ] **Step 1: Write the failing tests** with fake TradeResults and fake builders:
  - `test_signal_level_no_self_stacking`
  - `test_signal_level_counts_skips`
  - `test_portfolio_blocks_over_open_risk`: three $70 trades overlap, so at $500 the third is blocked with
    `open_risk_cap`.
  - `test_portfolio_daily_loss_blocks_rest_of_day`
  - `test_portfolio_kill_switch_trips_and_stays`
  - `test_summarize_win_is_net_positive`: a +$0.50 trade is a win and −$0.01 is a loss, and `pnl_by_year`
    is split by entry year.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(backtest): signal-level and $500 portfolio runners`.

### Task 9: Proof bars, held-out discipline, ledger and report

**Files:**
- Create: `desk/backtest/proof.py`, `desk/backtest/report.py`
- Test: `tests/backtest/test_proof.py`

**Interfaces:**
- Consumes: `Metrics`, `PortfolioResult`, `Candidate`.
- Produces:
  - Constants:
    - `IN_SAMPLE = (date(2024,2,1), date(2025,12,31))`
    - `HELD_OUT = (date(2026,1,1), date(2026,10,31))`
    - `MIN_TRADES_TOTAL = 30`, `MIN_TRADES_HELD_OUT = 10`, `MIN_TRADES_IN_SAMPLE = 20`
    - `WIN_BAR = {"credit": 0.65, "debit": 0.45}`
    - `KIND = {"put_credit":"credit","call_credit":"credit","iron_condor":"credit","call_debit":"debit","put_debit":"debit"}`
  - `in_sample_pass(m: Metrics, kind) -> tuple[bool, list[str]]`. It requires all of:
    - `n ≥ 20`;
    - the win rate meets the bar;
    - `pnl > 0`;
    - `pnl_by_year[2024] > 0` and `pnl_by_year[2025] > 0`.

    The failure reasons are exactly: `few_trades`, `win_rate`, `pnl`, `pnl_2024`, `pnl_2025`.
  - `select_for_held_out(results: list[tuple[Candidate, Metrics, str]]) -> list[Candidate]`.
    - Among the in-sample passers, keep **one per (setup, filters)**: the parameter point with the highest
      in-sample expectancy. Ties go to the lower candidate id.
  - `final_pass(m_all, m_ho, dd: PortfolioResult, kind) -> tuple[bool, list[str]]`. It requires all of:
    - `m_all.n ≥ 30`;
    - `m_ho.n ≥ 10` (otherwise the reason is `insufficient_evidence`);
    - the held-out win rate meets the bar;
    - `m_ho.pnl > 0`;
    - `dd.kill_switch_day is None`.
  - `combined_trim(passers: list[tuple[Candidate, list[TradeResult], float]], run_portfolio) -> list[Candidate]`.
    - The float is held-out expectancy.
    - Run the portfolio on all trades merged. While the kill switch trips, drop the lowest-expectancy
      candidate and rerun.
  - `Ledger(path)`:
    - `.record(stage, candidate, metrics, passed, reasons, note="")` appends one JSONL line with a UTC
      timestamp.
    - `.held_out_done() -> bool`
    - `.mark_held_out(candidate_ids, rerun_reason: str | None)`
  - `guard_held_out(ledger, rerun_reason: str | None)`. It raises `HeldOutAlreadyRun` if
    `ledger.held_out_done()` and no reason is given. Otherwise it records the reason.
  - `write_report(path, rows) -> None`. A markdown table with one row per candidate tried:
    - setup, filters, params, structure
    - in-sample n, win%, P&L
    - held-out n, win%, P&L (or "—" if not selected)
    - portfolio max DD %
    - verdict: `PASS`, `FAIL: reasons`, or `insufficient evidence`

    It also has a header with the windows, the fee and fill settings, and the candidate count.

- [ ] **Step 1: Write the failing tests:**
  - `test_in_sample_reasons_exact`
  - `test_select_one_per_setup_filters`
  - `test_final_pass_insufficient_evidence_when_ho_under_10`
  - `test_final_pass_requires_no_kill_switch`
  - `test_combined_trim_drops_weakest_until_ok`
  - `test_held_out_second_run_refused`: the first run passes and is recorded. A second run without a
    reason raises `HeldOutAlreadyRun`. A run with a reason passes, and the ledger line contains the
    reason.
  - `test_report_has_row_per_candidate_and_header`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(backtest): proof bars, held-out guard, ledger and report`.

### Task 10: Chart images

**Files:**
- Create: `desk/charts.py`
- Test: `tests/test_charts.py`

**Interfaces:**
- Consumes: `Signal`; a frame with OHLCV (and `features` columns if present).
- Produces: `render(df, signal, path, lookback=120) -> Path`. A PNG from mplfinance with:
  - candles and volume over the last `lookback` bars up to `signal.day`;
  - the `sma50` and `sma200` lines when present;
  - horizontal lines: floor and ceiling solid blue, invalidation dashed red, target dashed green;
  - the title `"{ticker} {setup} {day}"` and the subtitle `signal.note`.

  Use the headless `Agg` backend. It does not touch the network.

- [ ] **Step 1: Write the failing tests:**
  - `test_render_writes_png`: the file exists and starts with `b"\x89PNG"`.
  - `test_render_short_history_ok`: 30 bars with `lookback=120` raises no error.
  - `test_render_neutral_draws_both_levels`: the returned path exists for an iron_condor signal with
    floor and ceiling. The `render` helper exposes the drawn hlines via the `_last_hlines` module
    attribute, so assert it has 4 values: floor, ceiling, and two invalidation lines.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat: chart image rendering for signals`.

### Task 11: Watchlist liquidity check, backtest CLI and an end-to-end dry run

**Files:**
- Create: `desk/backtest/watchlist.py`, `scripts/measure_liquidity.py`, `scripts/backtest.py`
- Test: `tests/backtest/test_cli.py`

**Interfaces:**
- Consumes: everything above; `AlpacaClient.option_chain` (live snapshot) for the liquidity script.
- Produces:
  - `CANDIDATES = ["SPY","QQQ","IWM","DIA","XLF","XLE","XLK","GLD","SLV","TLT","AAPL","MSFT","NVDA","AMZN","META","GOOGL","AMD","TSLA","JPM","BAC","NFLX","AVGO","COST","WMT","XOM","UBER","PLTR","MU","DIS","INTC"]`
  - `liquid(rows) -> list[str]`. It keeps tickers whose median `(ask−bid)` is ≤ `max(0.05, 0.10·mid)` and
    whose median OI is ≥ 50, over strikes with |delta| 0.15–0.50 at the expiry nearest 38 DTE. It writes
    `data/watchlist.json` with the per-ticker numbers and an in/out reason.
  - `scripts/measure_liquidity.py`: runs live and read-only, and writes `data/watchlist.json`. It is not
    unit-tested.
  - `scripts/backtest.py` subcommands:
    - `stage1`: in-sample over all candidates on the watchlist; ledger plus report.
    - `stage2 [--rerun-reason TEXT]`: held-out for the selected candidates, behind `guard_held_out`. For
      each selected candidate it runs:
      - `signal_level` on `HELD_OUT`;
      - `signal_level` on the full window, giving `m_all`;
      - `portfolio(...)` on the full-window trades, giving `dd`.

      Then it calls `final_pass`.
    - `combined`: trims the passers.
    - `chart TICKER DAY SETUP`: renders one example.

    Common flags: `--fee-per-contract` (default 0.03), `--cache data/history.db`, `--out backtests/`.
    Warm-up bars are fetched from 2023-01-01 so `sma200` is ready by 2024-02-01.
- [ ] **Step 1: Write the failing tests:**
  - `test_liquid_filter_rules`
  - `test_cli_stage1_then_stage2_on_fake_history`: monkeypatch `History` with a fake that serves a
    synthetic 3-ticker dataset. `stage1` writes the report and the ledger. `stage2` runs once, and a second
    `stage2` exits non-zero with "held-out already run".
  - `test_cli_fee_flag_changes_pnl`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement.** Add `data/`, `backtests/` to `.gitignore`.
- [ ] **Step 4:** Run the tests and the full suite. Expected: PASS.
- [ ] **Step 5: Commit** with `feat(backtest): watchlist liquidity check and backtest CLI`.

**After Task 11 (controller, not an implementer):**
1. Deploy to the droplet.
2. Install `.[backtest]`.
3. Run these as `optionsdesk`:
   - `measure_liquidity.py` during market hours;
   - `fetch_earnings.py`;
   - `backtest.py stage1`.
4. Bring the report back for the owner.
5. Run `stage2` only after the owner has seen the stage-1 report.
