"""Rules v0: pure constants. Must not import from desk.models (models imports this)."""

TAKE_PROFIT_FRAC = 0.5
STOP_MULTIPLE = 2.0
TIME_EXIT_DTE = 21

RULES_V0: dict = {
    "dte_min": 30,
    "dte_max": 45,
    "short_delta_min": 0.15,
    "short_delta_max": 0.30,
    "short_delta_target": 0.20,
    "width": 1.0,
    "min_credit": 0.25,
    "take_profit_frac": TAKE_PROFIT_FRAC,
    "stop_multiple": STOP_MULTIPLE,  # stop when cost to close >= 2 x entry credit
    "time_exit_dte": TIME_EXIT_DTE,
    "max_spread_frac": 0.15,
    "max_spread_abs": 0.05,
    # v0.1 (2026-11-04): was 100. Adjacent $1 strikes on SPY/QQQ carry 10-100 OI while quoting
    # a few cents wide; the spread-width check is what protects fills.
    "min_open_interest": 10,
    "entry_concession": 0.01,
    "dont_chase": 0.03,
    "sma_fast": 20,
    "sma_slow": 50,
}
