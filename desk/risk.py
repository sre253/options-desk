"""Pure risk gate: no I/O, no DB access."""
from desk.models import RiskDecision, SpreadIdea
from desk.rules import RULES_V0

DAILY_LOSS_FRAC = 0.05   # v0.2: was a flat $75 (sized for a $500 book)
OPEN_RISK_FRAC = 0.30
KILL_SWITCH_FRAC = 0.75
PER_TICKER_FRAC = 0.10   # v0.2: both trades on one ticker together

# Blocks that happen every scan while a ticker is full (or the broker is briefly unreachable):
# logged, never alerted.
ROUTINE = {"ticker_limit", "strike_overlap", "broker_unreachable"}


def per_trade_cap(equity: float) -> float:
    return min(max(0.05 * equity, 75.0), 0.15 * equity)


def check(
    idea: SpreadIdea,
    *,
    equity: float,
    peak_equity: float,
    open_risk: float,
    day_pnl: float,
    ticker_positions: int,
    ticker_risk: float,
    strike_overlap: bool,
    kill_switch_reset: bool,
) -> RiskDecision:
    reasons: list[str] = []
    if idea.max_loss > per_trade_cap(equity):
        reasons.append("max_loss_over_cap")
    if open_risk + idea.max_loss > OPEN_RISK_FRAC * equity:
        reasons.append("open_risk_cap")
    if day_pnl <= -DAILY_LOSS_FRAC * equity:
        reasons.append("daily_loss_limit")
    if equity <= KILL_SWITCH_FRAC * peak_equity and not kill_switch_reset:
        reasons.append("kill_switch")
    if ticker_positions >= RULES_V0["max_per_ticker"]:
        reasons.append("ticker_limit")
    elif strike_overlap:
        reasons.append("strike_overlap")
    elif round(ticker_risk + idea.max_loss, 2) > round(PER_TICKER_FRAC * equity, 2):
        reasons.append("ticker_risk_cap")
    return RiskDecision(allowed=not reasons, reasons=reasons)
