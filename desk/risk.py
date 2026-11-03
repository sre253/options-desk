"""Pure risk gate: no I/O, no DB access."""
from desk.models import RiskDecision, SpreadIdea

DAILY_LOSS_LIMIT = 75.0
OPEN_RISK_FRAC = 0.30
KILL_SWITCH_FRAC = 0.75


def per_trade_cap(equity: float) -> float:
    return min(max(0.05 * equity, 75.0), 0.15 * equity)


def check(
    idea: SpreadIdea,
    *,
    equity: float,
    peak_equity: float,
    open_risk: float,
    day_pnl: float,
    has_position_on_underlying: bool,
    kill_switch_reset: bool,
) -> RiskDecision:
    reasons: list[str] = []
    if idea.max_loss > per_trade_cap(equity):
        reasons.append("max_loss_over_cap")
    if open_risk + idea.max_loss > OPEN_RISK_FRAC * equity:
        reasons.append("open_risk_cap")
    if day_pnl <= -DAILY_LOSS_LIMIT:
        reasons.append("daily_loss_limit")
    if equity <= KILL_SWITCH_FRAC * peak_equity and not kill_switch_reset:
        reasons.append("kill_switch")
    if has_position_on_underlying:
        reasons.append("duplicate_underlying")
    return RiskDecision(allowed=not reasons, reasons=reasons)
