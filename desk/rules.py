"""Rules v0.2: pure constants. Must not import from desk.models (models imports this)."""

TAKE_PROFIT_FRAC = 0.5
STOP_MULTIPLE = 2.0
TIME_EXIT_DTE = 21

RULES_V0: dict = {
    "dte_min": 30,
    "dte_max": 45,
    "short_delta_min": 0.15,
    "short_delta_max": 0.30,
    "short_delta_target": 0.20,
    # v0.2 (2026-11-17): was 1.0 wide / 0.25 min credit. Floor scales to 15% of width.
    "width": 5.0,
    "min_credit": 0.75,
    "take_profit_frac": TAKE_PROFIT_FRAC,
    "stop_multiple": STOP_MULTIPLE,  # stop when cost to close >= 2 x entry credit
    "time_exit_dte": TIME_EXIT_DTE,
    "max_spread_frac": 0.15,
    "max_spread_abs": 0.05,
    # v0.1 (2026-11-04): was 100. Adjacent $1 strikes on SPY/QQQ carry 10-100 OI while quoting
    # a few cents wide; the spread-width check is what protects fills.
    "min_open_interest": 10,
    "entry_concession": 0.01,
    # v0.2: entries step down by entry_step per stale cycle, never below mid - dont_chase.
    "dont_chase": 0.05,
    "entry_step": 0.02,
    # v0.2: take profit must hold for this many manage cycles, and its exit ladder never pays
    # more than tp_cap_frac x the entry credit (a "take profit" must stay a profit).
    "tp_confirm_cycles": 2,
    "tp_cap_frac": 0.6,
    "max_per_ticker": 2,
    "sma_fast": 20,
    "sma_slow": 50,
}
