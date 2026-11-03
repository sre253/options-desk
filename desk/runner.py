"""Scheduled jobs: scan (entries), manage (exits), nightly (reconcile + summary).

Every job takes its dependencies as keyword arguments so tests can inject fakes; when omitted,
module-level defaults are built lazily from Settings.
"""
import json
import logging
import traceback
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger

from desk import alerts
from desk.broker.alpaca import AlpacaClient, parse_occ
from desk.config import get_settings
from desk.journal import Journal
from desk.risk import check
from desk.rules import RULES_V0
from desk.strategy.credit_spread import exit_reason, select_spread, trend
from desk.sync import _TERMINAL_UNFILLED, reconcile, sync_orders

log = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
STALE_EXIT = timedelta(minutes=10)
EXIT_CONCESSION = 0.01
REPRICE_STEP = 0.02

_DEFAULTS: dict = {}


def _deps(settings, client, journal, send):
    if settings is None:
        settings = get_settings()
    if client is None:
        if "client" not in _DEFAULTS:
            _DEFAULTS["client"] = AlpacaClient(settings)
        client = _DEFAULTS["client"]
    if journal is None:
        if "journal" not in _DEFAULTS:
            _DEFAULTS["journal"] = Journal(settings.DB_PATH)
        journal = _DEFAULTS["journal"]
    return settings, client, journal, (alerts.send if send is None else send)


def _market_open(client) -> bool:
    c = client.clock()
    return bool(c and c.get("is_open"))


def _record_error(journal, where: str, e: Exception) -> None:
    """Log an exception without its message (messages can embed URLs/tokens)."""
    frames = [f"{fs.filename.rsplit('/', 1)[-1]}:{fs.lineno}:{fs.name}"
              for fs in traceback.extract_tb(e.__traceback__)][-5:]
    log.error("job %s failed: %s at %s", where, type(e).__name__, frames[-1:] or "?")
    try:
        journal.log_event("job_error", {"job": where, "error": type(e).__name__, "frames": frames})
    except Exception as e2:
        log.error("could not record job_error: %s", type(e2).__name__)


def run_job(name: str, fn, *, journal=None, **deps):
    """Run a job body; never raises (keeps the scheduler alive)."""
    try:
        return fn(datetime.now(ET), journal=journal, **deps)
    except Exception as e:
        if journal is None:
            log.error("job %s failed: %s", name, type(e).__name__)
        else:
            _record_error(journal, name, e)
        return None


# ---------------- scan ----------------

def _root(symbol: str) -> str | None:
    try:
        return parse_occ(symbol)[0]
    except (ValueError, TypeError):
        return None


def _broker_has_underlying(orders, underlying: str) -> bool:
    if orders is None:  # broker unreachable: assume the worst, block the entry
        return True
    for o in orders:
        if not str(o.get("client_order_id") or "").startswith("desk-"):
            continue
        symbols = [leg.get("symbol") for leg in (o.get("legs") or [])] + [o.get("symbol")]
        if any(s and _root(s) == underlying for s in symbols):
            return True
    return False


def _journal_has_underlying(journal, underlying: str) -> bool:
    return any(p.get("underlying") == underlying
               for p in journal.pending_positions() + journal.open_positions())


def _scan_one(u: str, today: date, broker_orders, settings, client, journal, send) -> int:
    ver = settings.RULES_VERSION

    def skipped(reason, idea=None):
        return journal.log_idea(idea, underlying=u, decision="skipped", reasons=[reason])

    closes = client.daily_closes(u, days=80)
    if not closes:
        return skipped("no_closes")
    direction = trend(closes, RULES_V0)
    if direction is None:
        return skipped("no_trend")
    right = "put" if direction == "bull" else "call"
    chain = client.option_chain(u, right, today + timedelta(days=RULES_V0["dte_min"]),
                                today + timedelta(days=RULES_V0["dte_max"]))
    if chain is None:
        return skipped("chain_unavailable")
    idea, reason = select_spread(chain, direction, today, RULES_V0, ver)
    if idea is None:
        return skipped(reason)

    decision = check(
        idea,
        equity=journal.equity(settings.ACCOUNT_SIZE),
        peak_equity=journal.peak_equity(settings.ACCOUNT_SIZE),
        open_risk=journal.open_risk(),
        day_pnl=journal.day_pnl(today),
        has_position_on_underlying=(_journal_has_underlying(journal, u)
                                    or _broker_has_underlying(broker_orders, u)),
        kill_switch_reset=settings.KILL_SWITCH_RESET,
    )
    if not decision.allowed:
        iid = journal.log_idea(idea, underlying=u, decision="blocked", reasons=decision.reasons)
        send(alerts.format_block(u, decision.reasons, ver))
        return iid

    iid = journal.log_idea(idea, underlying=u, decision="taken", reasons=[])
    legs = [
        {"symbol": idea.short.symbol, "side": "sell", "ratio_qty": "1",
         "position_intent": "sell_to_open"},
        {"symbol": idea.long.symbol, "side": "buy", "ratio_qty": "1",
         "position_intent": "buy_to_open"},
    ]
    order = client.submit_spread(legs, idea.limit_price, True, f"desk-{ver}-{iid}")
    if not isinstance(order, dict) or not order.get("id"):
        journal.update_idea(iid, decision="blocked", reasons=["submit_failed"])
        send(alerts.format_block(u, ["submit_failed"], ver))
        return iid
    journal.update_idea(iid, decision="taken", reasons=[], order_id=order["id"])
    journal.add_pending(iid, order["id"])
    send(alerts.format_entry(idea, iid))
    return iid


def scan_once(now: datetime, *, settings=None, client=None, journal=None, send=None) -> list[int]:
    settings, client, journal, send = _deps(settings, client, journal, send)
    if not _market_open(client):
        return []
    today = now.astimezone(ET).date()
    broker_orders = client.open_orders()
    ids: list[int] = []
    for u in settings.UNIVERSE:
        try:
            ids.append(_scan_one(u, today, broker_orders, settings, client, journal, send))
        except Exception as e:  # one bad underlying must not stop the others
            _record_error(journal, f"scan:{u}", e)
    return ids


# ---------------- manage ----------------

def _legs(pos: dict) -> tuple[str, str]:
    legs = json.loads(pos.get("legs_json") or "[]")
    short = next(leg["symbol"] for leg in legs if leg["side"] == "sell")
    long = next(leg["symbol"] for leg in legs if leg["side"] == "buy")
    return short, long


def _leg_quotes(client, pos: dict):
    short_sym, long_sym = _legs(pos)
    root, expiry, right, _ = parse_occ(short_sym)
    chain = client.option_chain(root, right, expiry, expiry)
    if chain is None:
        return None
    by = {q.symbol: q for q in chain}
    s, l = by.get(short_sym), by.get(long_sym)
    if s is None or l is None:
        return None
    return s, l


def _close_legs(pos: dict) -> list[dict]:
    short_sym, long_sym = _legs(pos)
    return [
        {"symbol": short_sym, "side": "buy", "ratio_qty": "1", "position_intent": "buy_to_close"},
        {"symbol": long_sym, "side": "sell", "ratio_qty": "1", "position_intent": "sell_to_close"},
    ]


def _submit_exit(pos: dict, limit: float, settings, client, journal):
    n = journal.exit_attempts(pos["id"]) + 1
    cid = f"desk-{settings.RULES_VERSION}-{pos['idea_id']}-x{n}"
    journal.log_event("exit_submit", {"pos_id": pos["id"], "client_order_id": cid, "limit": limit})
    order = client.submit_spread(_close_legs(pos), limit, False, cid)
    if not isinstance(order, dict) or not order.get("id"):
        journal.log_event("exit_submit_failed", {"pos_id": pos["id"], "client_order_id": cid})
        return None
    return order


def _manage_open(pos, today, broker_orders, settings, client, journal, send) -> None:
    q = _leg_quotes(client, pos)
    if q is None:
        journal.log_event("quotes_missing", {"pos_id": pos["id"]})
        return
    s, l = q
    mid = round(s.mid - l.mid, 2)
    journal.update_mark(pos["id"], mid)
    reason = exit_reason(pos["entry_price"], mid, s.expiry, today, RULES_V0)
    if reason is None:
        return
    if broker_orders is None:  # cannot rule out a live exit order: retry next cycle
        journal.log_event("exit_deferred", {"pos_id": pos["id"], "why": "open_orders_unavailable"})
        return
    prefix = f"desk-{settings.RULES_VERSION}-{pos['idea_id']}-x"
    live = [o for o in broker_orders
            if str(o.get("client_order_id") or "").startswith(prefix) and o.get("id")]
    if live:  # an earlier "failed" submit actually reached the broker: adopt it
        journal.mark_closing(pos["id"], live[0]["id"], reason)
        journal.log_event("exit_adopted", {"pos_id": pos["id"], "order_id": live[0]["id"]})
        return
    limit = max(round(mid + EXIT_CONCESSION, 2), 0.01)
    order = _submit_exit(pos, limit, settings, client, journal)
    if order is None:
        return
    journal.mark_closing(pos["id"], order["id"], reason)
    send(alerts.format_exit(pos, reason, limit, settings.RULES_VERSION))


def _manage_stale(pos, now, settings, client, journal, send) -> None:
    order = client.get_order(pos["exit_order_id"])
    if not order:
        return
    st = order.get("status")
    if st == "filled" or st in _TERMINAL_UNFILLED:
        return  # sync_orders settles it next cycle
    ts = order.get("submitted_at") or order.get("created_at")
    if not ts or now - datetime.fromisoformat(ts) <= STALE_EXIT:
        return
    q = _leg_quotes(client, pos)
    if q is None:  # cannot compute the natural cap: leave the order working
        journal.log_event("quotes_missing", {"pos_id": pos["id"], "step": "stale_exit"})
        return
    s, l = q
    natural = round(s.ask - l.bid, 2)
    prev = abs(float(order["limit_price"]))
    if not client.cancel_order(order["id"]):
        journal.log_event("cancel_failed", {"pos_id": pos["id"], "order_id": order["id"]})
    after = client.get_order(order["id"])
    if not after or after.get("status") not in _TERMINAL_UNFILLED:
        journal.log_event("cancel_unconfirmed", {"pos_id": pos["id"], "order_id": order["id"],
                                                 "status": (after or {}).get("status")})
        return
    # Broker confirmed the exit ended unfilled: closing -> open (valid transition), then reprice.
    journal.revert_to_open(pos["id"])
    limit = round(min(prev + REPRICE_STEP, natural), 2)
    new = _submit_exit(pos, limit, settings, client, journal)
    if new is None:
        return  # position is open again; the normal exit flow retries next cycle
    reason = pos.get("exit_reason") or "reprice"
    journal.mark_closing(pos["id"], new["id"], reason)
    send(alerts.format_exit(pos, f"{reason} (repriced)", limit, settings.RULES_VERSION))


def manage_once(now: datetime, *, settings=None, client=None, journal=None, send=None) -> None:
    settings, client, journal, send = _deps(settings, client, journal, send)
    if not _market_open(client):
        return
    today = now.astimezone(ET).date()
    sync_orders(journal, client)
    opens = [p for p in journal.open_positions() if p["status"] == "open"]
    broker_orders = client.open_orders() if opens else []
    for pos in opens:
        try:
            _manage_open(pos, today, broker_orders, settings, client, journal, send)
        except Exception as e:
            _record_error(journal, f"manage:{pos['id']}", e)
    for pos in journal.open_positions():
        if pos["status"] != "closing" or pos["id"] in {p["id"] for p in opens}:
            continue  # skip exits placed this very cycle
        try:
            _manage_stale(pos, now, settings, client, journal, send)
        except Exception as e:
            _record_error(journal, f"stale_exit:{pos['id']}", e)


# ---------------- nightly ----------------

def daily_summary(journal, settings, today: date) -> dict:
    return {
        "date": today.isoformat(),
        "equity": journal.equity(settings.ACCOUNT_SIZE),
        "day_pnl": journal.day_pnl(today),
        "open_risk": journal.open_risk(),
        "open_positions": len(journal.open_positions()),
        "ideas": journal.ideas_on(today),
    }


def nightly(now: datetime, *, settings=None, client=None, journal=None, send=None) -> None:
    settings, client, journal, send = _deps(settings, client, journal, send)
    today = now.astimezone(ET).date()
    mismatches = reconcile(journal, client, settings.UNIVERSE)
    journal.log_event("reconcile", {"mismatches": mismatches})
    if mismatches == [{"error": "broker_unreachable"}]:
        send("Reconcile: broker unreachable, positions not checked")
    elif mismatches:
        send("Reconcile mismatch (journal vs broker):\n" + "\n".join(
            f"{m['symbol']}: expected {m['expected']}, broker {m['broker']}" for m in mismatches))
    send(alerts.format_daily(daily_summary(journal, settings, today)))


# ---------------- scheduler ----------------

def build_scheduler(scan_job, manage_job, nightly_job) -> BlockingScheduler:
    """Zero-arg job callables. One worker thread so jobs never run concurrently."""
    sched = BlockingScheduler(timezone=ET, executors={"default": ThreadPoolExecutor(1)})
    opts = {"coalesce": True, "max_instances": 1, "misfire_grace_time": 300}
    days = "mon-fri"
    sched.add_job(scan_job, OrTrigger([
        CronTrigger(day_of_week=days, hour=10, minute=15, timezone=ET),
        CronTrigger(day_of_week=days, hour=14, minute=30, timezone=ET),
    ]), id="scan", **opts)
    sched.add_job(manage_job, OrTrigger([
        CronTrigger(day_of_week=days, hour=9, minute="35-55/5", timezone=ET),
        CronTrigger(day_of_week=days, hour="10-15", minute="*/5", timezone=ET),
    ]), id="manage", **opts)
    sched.add_job(nightly_job, CronTrigger(day_of_week=days, hour=16, minute=30, timezone=ET),
                  id="nightly", **opts)
    return sched
