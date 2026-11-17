"""Plain-text Telegram alerts. Never logs the bot token."""
import json
import logging

import requests

from desk.broker.alpaca import parse_occ
from desk.config import get_settings
from desk.models import SpreadIdea

log = logging.getLogger(__name__)

TIMEOUT = 10


def _money(x: float) -> str:
    x = float(x)
    return f"{x:.0f}" if x == int(x) else f"{x:.2f}"


def _leg(action: str, symbol: str) -> str:
    _, expiry, right, strike = parse_occ(symbol)
    return f"{action} {expiry.isoformat()} {strike:g}{'P' if right == 'put' else 'C'}"


def format_entry(idea: SpreadIdea, idea_id: int, earnings=None) -> str:
    flag = [f"EARNINGS PLAY: reports {earnings.isoformat()}, before expiry"] if earnings else []
    return "\n".join([
        f"ENTRY #{idea_id} {idea.underlying} {idea.strategy}",
        *flag,
        _leg("SELL", idea.short.symbol),
        _leg("BUY", idea.long.symbol),
        "Qty 1",
        f"Limit credit ${idea.limit_price:.2f}",
        f"Don't chase below ${idea.dont_chase_price:.2f}",
        f"Max loss ${_money(idea.max_loss)}, Max gain ${_money(idea.max_gain)}",
        f"Take profit: buy back at ${idea.take_profit_debit:.2f}",
        f"Stop: buy back at ${idea.stop_debit:.2f}",
        f"Time exit: {idea.time_exit_date.isoformat()}",
        f"Paper trade — rules {idea.rules_version}",
    ])


def format_exit(pos: dict, reason: str, close_limit: float, rules_version: str = "v0") -> str:
    lines = [f"EXIT #{pos.get('idea_id')} {pos.get('underlying')} — {reason}"]
    for leg in json.loads(pos.get("legs_json") or "[]"):
        # Closing reverses each opening side.
        lines.append(_leg("BUY" if leg["side"] == "sell" else "SELL", leg["symbol"]))
    lines.append("Qty 1")
    lines.append(f"Limit debit ${close_limit:.2f}")
    if pos.get("entry_price") is not None:
        lines.append(f"Entry credit ${float(pos['entry_price']):.2f}")
    lines.append(f"Paper trade — rules {rules_version}")
    return "\n".join(lines)


def format_block(underlying: str, reasons: list[str], rules_version: str = "v0") -> str:
    return (f"BLOCKED {underlying}: {', '.join(reasons)}\n"
            f"No order sent. Paper trade — rules {rules_version}")


def format_unknown(underlying: str, client_order_id: str, rules_version: str = "v0") -> str:
    return (f"UNKNOWN {underlying}: entry order {client_order_id} state unknown (submit_unknown)."
            f" The submit reply was lost and the broker lookup failed — check the broker.\n"
            f"Paper trade — rules {rules_version}")


def format_daily(summary: dict) -> str:
    ideas = summary.get("ideas", {})
    return "\n".join([
        f"Daily summary {summary.get('date', '')}".rstrip(),
        f"Equity ${summary['equity']:.2f}",
        f"Day P&L ${summary['day_pnl']:.2f}",
        f"Open risk ${summary['open_risk']:.2f}",
        f"Open positions: {summary['open_positions']}",
        "Ideas: " + ", ".join(f"{k} {ideas.get(k, 0)}" for k in ("taken", "blocked", "skipped")),
    ])


def send(text: str, settings=None) -> bool:
    s = settings or get_settings()
    token, chat_id = s.TELEGRAM_BOT_TOKEN, s.TELEGRAM_CHAT_ID
    if not token or not chat_id:
        log.warning("telegram not configured; alert not sent")
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat_id, "text": text}, timeout=TIMEOUT)
    except Exception as e:  # message may embed the URL (token): log the type only
        log.warning("telegram send failed: %s", type(e).__name__)
        return False
    if not 200 <= r.status_code < 300:
        log.warning("telegram send status %s", r.status_code)
        return False
    return True
