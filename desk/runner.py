"""Scheduled jobs: scan (entries), manage (exits), nightly (reconcile + summary).

Every job takes its dependencies as keyword arguments so tests can inject fakes; when omitted,
module-level defaults are built lazily from Settings.
"""
import json
import logging
import re
import traceback
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger

from desk import alerts, earnings
from desk.broker.alpaca import AlpacaClient, parse_occ
from desk.config import get_settings
from desk.journal import Journal
from desk.risk import ROUTINE, check
from desk.rules import RULES_V0
from desk.strategy.credit_spread import exit_reason, select_spread, trend
from desk.sync import _TERMINAL_UNFILLED, reconcile, sync_orders

log = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")
STALE_EXIT = timedelta(minutes=10)
STALE_ENTRY = timedelta(minutes=10)
EXIT_CONCESSION = 0.01
REPRICE_STEP = 0.02
QUOTE_SPREAD_ABS = 0.15   # a leg wider than max(abs, frac x mid) is not trusted for stop/TP
QUOTE_SPREAD_FRAC = 0.25
SUSPECT_ALERT_CYCLES = 3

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


_EXIT_CID = re.compile(r"-x\d+$")


def _order_symbols(o: dict) -> list[str]:
    return [s for s in [leg.get("symbol") for leg in (o.get("legs") or [])] + [o.get("symbol")]
            if s]


def _ticker_book(underlying: str, journal, broker_orders, held) -> dict | None:
    """What the desk already has on one underlying, from the journal and the broker.

    Returns None when the broker is unreachable (block the entry). `positions` is the larger of
    the journal's count and the broker's (desk entry orders still working + short legs held), so
    a position the journal lost track of still counts. `strikes` holds every (right, strike) in
    use on the underlying, so a second trade can be required to use different strikes."""
    if broker_orders is None or held is None:
        return None
    mine = [p for p in journal.pending_positions() + journal.open_positions()
            if p.get("underlying") == underlying]
    symbols = {leg["symbol"] for p in mine for leg in json.loads(p.get("legs_json") or "[]")}
    entries = 0
    for o in broker_orders:
        cid = str(o.get("client_order_id") or "")
        syms = [s for s in _order_symbols(o) if _root(s) == underlying]
        if not cid.startswith("desk-") or not syms:
            continue
        symbols.update(syms)
        if not _EXIT_CID.search(cid):
            entries += 1
    shorts = set()
    for p in held:
        sym = str(p.get("symbol") or "")
        if _root(sym) != underlying:
            continue
        symbols.add(sym)
        if float(p.get("qty") or 0) < 0:
            shorts.add(sym)
    strikes = set()
    for sym in symbols:
        try:
            _, _, right, strike = parse_occ(sym)
        except (ValueError, TypeError):
            continue
        strikes.add((right, round(strike, 4)))
    return {"positions": max(len(mine), entries + len(shorts)),
            "risk": round(sum(float(p.get("max_loss") or 0.0) for p in mine), 2),
            "strikes": strikes}


def _overlaps(idea, strikes: set) -> bool:
    return any((q.right, round(q.strike, 4)) in strikes for q in (idea.short, idea.long))


def _scan_one(u: str, today: date, broker_orders, held, settings, client, journal,
              send, report_days=()) -> int:
    ver = settings.RULES_VERSION

    def skipped(reason, idea=None):
        return journal.log_idea(idea, underlying=u, decision="skipped", reasons=[reason],
                                rules_version=ver)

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

    book = _ticker_book(u, journal, broker_orders, held)
    decision = check(
        idea,
        equity=journal.equity(settings.ACCOUNT_SIZE),
        peak_equity=journal.peak_equity(settings.ACCOUNT_SIZE),
        open_risk=journal.open_risk(),
        day_pnl=journal.day_pnl(today),
        ticker_positions=book["positions"] if book else 0,
        ticker_risk=book["risk"] if book else 0.0,
        strike_overlap=_overlaps(idea, book["strikes"]) if book else False,
        kill_switch_reset=settings.KILL_SWITCH_RESET,
    )
    reasons = decision.reasons + ([] if book else ["broker_unreachable"])
    if reasons:
        iid = journal.log_idea(idea, underlying=u, decision="blocked", reasons=reasons)
        if not set(reasons) <= ROUTINE:  # a full ticker is routine: logged, no alert
            send(alerts.format_block(u, reasons, ver))
        return iid

    iid = journal.log_idea(idea, underlying=u, decision="taken", reasons=[])
    legs = [
        {"symbol": idea.short.symbol, "side": "sell", "ratio_qty": "1",
         "position_intent": "sell_to_open"},
        {"symbol": idea.long.symbol, "side": "buy", "ratio_qty": "1",
         "position_intent": "buy_to_open"},
    ]
    cid = f"desk-{ver}-{journal.salt}-{iid}"
    order = client.submit_spread(legs, idea.limit_price, True, cid)
    if not isinstance(order, dict) or not order.get("id"):
        # The reply may have been lost after the broker accepted it: ask by client id.
        found = client.get_order_by_client_id(cid)
        if found is None:
            journal.update_idea(iid, decision="blocked", reasons=["submit_unknown"])
            journal.log_event("entry_unknown", {"idea_id": iid, "client_order_id": cid})
            send(alerts.format_unknown(u, cid, ver))
            return iid
        if not found.get("id") or found.get("status") in _TERMINAL_UNFILLED:
            journal.update_idea(iid, decision="blocked", reasons=["submit_failed"])
            send(alerts.format_block(u, ["submit_failed"], ver))
            return iid
        journal.log_event("entry_recovered", {"idea_id": iid, "order_id": found["id"]})
        order = found
    journal.update_idea(iid, decision="taken", reasons=[], order_id=order["id"])
    journal.add_pending(iid, order["id"])
    report = earnings.next_inside(list(report_days), today, idea.short.expiry)
    if report:
        journal.log_event("earnings_play", {"idea_id": iid, "underlying": u,
                                            "earnings": report.isoformat()})
    send(alerts.format_entry(idea, iid, earnings=report))
    return iid


def scan_once(now: datetime, *, settings=None, client=None, journal=None, send=None) -> list[int]:
    settings, client, journal, send = _deps(settings, client, journal, send)
    if not _market_open(client):
        return []
    today = now.astimezone(ET).date()
    broker_orders = client.open_orders()
    held = client.positions()
    reports = earnings.load(settings.EARNINGS_CSV)
    ids: list[int] = []
    for u in settings.UNIVERSE:
        try:
            ids.append(_scan_one(u, today, broker_orders, held, settings, client, journal,
                                 send, reports.get(u, ())))
        except Exception as e:  # one bad underlying must not stop the others
            _record_error(journal, f"scan:{u}", e)
    return ids


# ---------------- entry ladder (v0.2) ----------------

def _open_legs(pos: dict) -> list[dict]:
    short_sym, long_sym = _legs(pos)
    return [
        {"symbol": short_sym, "side": "sell", "ratio_qty": "1", "position_intent": "sell_to_open"},
        {"symbol": long_sym, "side": "buy", "ratio_qty": "1", "position_intent": "buy_to_open"},
    ]


def _drop_entry(pos, why: str, journal, send) -> None:
    journal.mark_cancelled(pos["id"])
    send(f"#{pos['idea_id']} {pos.get('underlying')} entry {why} — the bot is not managing "
         f"this; check the broker")


def _resubmit_entry(pos, limit: float, settings, client, journal, send) -> None:
    n = len(journal.events_of("entry_resubmit", pos_id=pos["id"])) + 1
    cid = f"desk-{settings.RULES_VERSION}-{journal.salt}-{pos['idea_id']}-e{n}"
    # Logged BEFORE submitting so a lost reply can be looked up by client id.
    journal.log_event("entry_resubmit", {"pos_id": pos["id"], "client_order_id": cid,
                                         "limit": limit})
    order = client.submit_spread(_open_legs(pos), limit, True, cid)
    if not isinstance(order, dict) or not order.get("id"):
        found = client.get_order_by_client_id(cid)
        if found is None:
            # Unknown: the order may be live. Stay pending and look it up again next cycle
            # before anything new is sent (the old order is already cancelled).
            journal.log_event("entry_resubmit_unknown", {"pos_id": pos["id"],
                                                         "client_order_id": cid, "limit": limit})
            return
        if not found.get("id") or found.get("status") in _TERMINAL_UNFILLED:
            _drop_entry(pos, f"reprice failed (client id {cid})", journal, send)
            return
        order = found
    journal.update_entry_order(pos["id"], order["id"], limit, _width(pos))


def _resolve_unknown_resubmits(pos, client, journal) -> str:
    """Settle reprice orders whose submit reply was lost. Returns "wait" (still unknown),
    "adopted" (one is live: the position now tracks it) or "clear" (none reached the broker)."""
    done = {e["client_order_id"] for e in journal.events_of("entry_resubmit_resolved",
                                                             pos_id=pos["id"])}
    for ev in journal.events_of("entry_resubmit_unknown", pos_id=pos["id"]):
        cid = ev["client_order_id"]
        if cid in done:
            continue
        o = client.get_order_by_client_id(cid)
        if o is None:
            return "wait"
        journal.log_event("entry_resubmit_resolved", {"pos_id": pos["id"], "client_order_id": cid,
                                                      "status": o.get("status")})
        if o.get("id") and o.get("status") not in _TERMINAL_UNFILLED:
            journal.update_entry_order(pos["id"], o["id"], float(ev["limit"]), _width(pos))
            return "adopted"
    return "clear"


def _ladder_entry(pos, now: datetime, settings, client, journal, send) -> None:
    oid = pos["entry_order_id"]
    order = client.get_order(oid)
    if not order:
        return
    st = order.get("status")
    if st == "filled":
        return  # sync_orders opens it
    today = now.astimezone(ET).date().isoformat()
    ours = journal.events_of("entry_reprice_cancel", order_id=oid)
    if st in _TERMINAL_UNFILLED:
        if not ours:
            return  # expired/rejected at the broker: sync_orders cancels it
        if ours[-1].get("day") != today:  # never carry a ladder into a new session
            _drop_entry(pos, "EXPIRED/CANCELLED unfilled (reprice left over from a prior day)",
                        journal, send)
            return
        if _resolve_unknown_resubmits(pos, client, journal) != "clear":
            return
        _resubmit_entry(pos, float(ours[-1]["next_limit"]), settings, client, journal, send)
        return
    if ours:
        return  # our cancel is in flight; resubmitted once the broker confirms
    ts = order.get("submitted_at") or order.get("created_at")
    if not ts or now - datetime.fromisoformat(ts.replace("Z", "+00:00")) <= STALE_ENTRY:
        return
    current = abs(float(order["limit_price"]))
    floor = float(pos.get("dont_chase_price") or current)
    if round(current, 2) <= round(floor, 2):
        return  # at the don't-chase price: leave it working until it fills or expires
    nxt = round(max(current - RULES_V0["entry_step"], floor), 2)
    if not client.cancel_order(oid):
        # Not recorded as ours, so the next cycle tries again. (If the cancel did land anyway,
        # sync_orders treats it as a broker cancel and drops the entry: safe.)
        journal.log_event("cancel_failed", {"pos_id": pos["id"], "order_id": oid})
        return
    journal.log_event("entry_reprice_cancel", {"pos_id": pos["id"], "order_id": oid,
                                               "next_limit": nxt, "day": today})
    after = client.get_order(oid)
    if after and after.get("status") in _TERMINAL_UNFILLED:
        _resubmit_entry(pos, nxt, settings, client, journal, send)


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


def _submit_exit(pos: dict, limit: float, reason: str, settings, client, journal):
    n = journal.exit_attempts(pos["id"]) + 1
    cid = f"desk-{settings.RULES_VERSION}-{journal.salt}-{pos['idea_id']}-x{n}"
    # Logged BEFORE submitting so a lost reply can still be looked up by client id later.
    journal.log_event("exit_submit", {"pos_id": pos["id"], "client_order_id": cid, "limit": limit,
                                      "reason": reason})
    order = client.submit_spread(_close_legs(pos), limit, False, cid)
    if not isinstance(order, dict) or not order.get("id"):
        journal.log_event("exit_submit_failed", {"pos_id": pos["id"], "client_order_id": cid})
        return None
    return order


def _exit_blocked_alert(pos, why: str, today: date, journal, send) -> None:
    """One owner alert per position per ET day when a due exit cannot be placed."""
    day = today.isoformat()
    if journal.events_of("exit_due_alert", pos_id=pos["id"], day=day):
        return
    sent = send(f"Exit due for #{pos['idea_id']} {pos.get('underlying')} but could not be "
                f"placed: {why} — check the broker")
    if sent:  # record only a delivered alert, so a failed send retries next cycle
        journal.log_event("exit_due_alert", {"pos_id": pos["id"], "day": day, "why": why})


def _mark_attempt_dead(journal, pos_id: int, cid: str, status) -> None:
    """A prior exit attempt is confirmed not live at the broker: never look it up again."""
    journal.log_event("exit_attempt_dead", {"pos_id": pos_id, "client_order_id": cid,
                                            "status": status})


def _recover_exit(pos, client, journal):
    """Look up every prior exit attempt (not yet confirmed dead) by client_order_id.

    Returns ("recovered", order, attempt) if one is live or filled at the broker,
    ("unknown", None, None) if any lookup failed, else ("clear", None, None)."""
    dead = {e.get("client_order_id")
            for e in journal.events_of("exit_attempt_dead", pos_id=pos["id"])}
    for att in reversed(journal.exit_attempt_list(pos["id"])):
        cid = att["client_order_id"]
        if cid in dead:
            continue
        o = client.get_order_by_client_id(cid)
        if o is None:
            return "unknown", None, None
        if not o:  # 404: definitely not at the broker
            _mark_attempt_dead(journal, pos["id"], cid, "not_found")
            continue
        if not o.get("id"):
            return "unknown", None, None
        if o.get("status") not in _TERMINAL_UNFILLED:
            return "recovered", o, att
        _mark_attempt_dead(journal, pos["id"], cid, o.get("status"))
    return "clear", None, None


def _width(pos: dict) -> float:
    short_sym, long_sym = _legs(pos)
    return round(abs(parse_occ(short_sym)[3] - parse_occ(long_sym)[3]), 2)


def _tp_cap(pos: dict) -> float:
    """Most a take-profit exit may pay: tp_cap_frac x the entry credit, so it stays a profit."""
    basis = float(pos.get("credit_mid") or pos["entry_price"])
    return round(RULES_V0["tp_cap_frac"] * basis, 2)


def _exit_limit(pos: dict, s, l, journal, prev_limit: float | None = None,
                reason: str | None = None) -> float:
    """Debit limit for a new exit attempt.

    mid + 1c, but at least 2c above the last attempt for this position (the ladder is carried
    by the journal, so it climbs even when cancels are confirmed a cycle later), then capped at
    the natural price (short ask - long bid) and at the spread width."""
    mid = round(s.mid - l.mid, 2)
    limit = max(round(mid + EXIT_CONCESSION, 2), 0.01)
    attempts = journal.exit_attempt_list(pos["id"])
    # attempts before an abandoned take profit belong to a finished episode: start fresh
    attempts = attempts[journal.counter(f"tp_abandoned_at:{pos['id']}"):]
    prior = [float(a["limit"]) for a in attempts[-1:] if a.get("limit") is not None]
    if prev_limit is not None:
        prior.append(prev_limit)
    if prior:
        limit = max(limit, round(max(prior) + REPRICE_STEP, 2))
    natural = round(s.ask - l.bid, 2)
    caps = [limit, natural, _width(pos)] + ([_tp_cap(pos)] if reason == "take_profit" else [])
    return round(min(caps), 2)


def _quotes_suspect(s, l) -> str | None:
    """Why the leg quotes cannot be trusted to trigger a stop/take-profit, or None."""
    if s.bid <= 0:
        return "short_bid_zero"
    for name, q in (("short", s), ("long", l)):
        if round(q.ask - q.bid, 4) > round(max(QUOTE_SPREAD_ABS, QUOTE_SPREAD_FRAC * q.mid), 4):
            return f"{name}_leg_wide"
    return None


TP_LEG_ABS = 0.10   # v0.2: a take profit needs both legs within max(abs, frac x mid)
TP_LEG_FRAC = 0.10


def _tp_quotes_loose(s, l) -> str | None:
    """Why the legs are too wide to trust a take-profit mid, or None (stricter than stops)."""
    for name, q in (("short", s), ("long", l)):
        if round(q.ask - q.bid, 4) > round(max(TP_LEG_ABS, TP_LEG_FRAC * q.mid), 4):
            return f"{name}_leg_wide_for_take_profit"
    return None


def _set_streak(journal, pos_id: int, n: int, kind: str = "suspect") -> None:
    key = f"{kind}_streak:{pos_id}"
    if journal.counter(key) != n:
        journal.set_counter(key, n)


def _exit_alert(pos, reason: str, limit: float, settings, journal, send) -> None:
    """Full exit alert once per exit episode; later attempts get a one-line reprice note."""
    if journal.events_of("exit_alerted", pos_id=pos["id"]):
        send(f"#{pos['idea_id']} {pos.get('underlying')} exit repriced to ${limit:.2f} "
             f"({reason})")
        return
    if send(alerts.format_exit(pos, reason, limit, settings.RULES_VERSION)):
        journal.log_event("exit_alerted", {"pos_id": pos["id"]})


def _place_exit(pos, limit: float, reason: str, today: date, settings, client, journal,
                send) -> None:
    if limit <= 0:
        journal.log_event("exit_limit_nonpositive", {"pos_id": pos["id"], "limit": limit,
                                                     "reason": reason})
        return
    order = _submit_exit(pos, limit, reason, settings, client, journal)
    if order is None:  # retried next cycle with a new client id (after the lookup)
        _exit_blocked_alert(pos, "exit submit failed", today, journal, send)
        return
    journal.mark_closing(pos["id"], order["id"], reason)
    _exit_alert(pos, reason, limit, settings, journal, send)


def _manage_open(pos, today, settings, client, journal, send) -> None:
    state, found, att = _recover_exit(pos, client, journal)
    basis = pos.get("credit_mid") or pos["entry_price"]  # same basis as the entry alert
    short_sym, _ = _legs(pos)
    expiry = parse_occ(short_sym)[1]
    time_due = (expiry - today).days <= RULES_V0["time_exit_dte"]
    # The take-profit streak only survives a cycle that confirms it again (back-to-back).
    tp_seen = journal.counter(f"tp_streak:{pos['id']}")
    _set_streak(journal, pos["id"], 0, "tp")
    q = _leg_quotes(client, pos)
    if q is None:
        journal.log_event("quotes_missing", {"pos_id": pos["id"]})
        mark = pos.get("last_mark")
        if mark is not None:
            reason = exit_reason(basis, mark, expiry, today, RULES_V0)
        else:
            reason = "time_exit" if (expiry - today).days <= RULES_V0["time_exit_dte"] else None
    else:
        s, l = q
        mid = round(s.mid - l.mid, 2)
        journal.update_mark(pos["id"], mid)
        reason = exit_reason(basis, mid, expiry, today, RULES_V0)

    if state == "recovered":
        why = att.get("reason") or reason or "recovered"
        journal.mark_closing(pos["id"], found["id"], why)
        journal.log_event("exit_recovered", {"pos_id": pos["id"], "order_id": found["id"],
                                             "client_order_id": att["client_order_id"]})
        if send(alerts.format_exit(pos, f"{why} (recovered: earlier exit order found at broker)",
                                   float(att.get("limit") or 0.0), settings.RULES_VERSION)):
            journal.log_event("exit_alerted", {"pos_id": pos["id"]})
        return
    if state == "unknown":  # never send a new exit while a prior one may be live
        journal.log_event("exit_lookup_failed", {"pos_id": pos["id"]})
        if reason:
            _exit_blocked_alert(pos, "broker order lookup failed", today, journal, send)
        return
    if q is None:
        if reason is not None:
            _exit_blocked_alert(pos, "quotes_missing", today, journal, send)
        return
    if reason in ("stop", "take_profit"):
        why = _quotes_suspect(s, l)
        if why and (expiry - today).days <= RULES_V0["time_exit_dte"]:
            reason = "time_exit"  # time exits are not quote-gated
        elif why:
            journal.log_event("quotes_suspect", {"pos_id": pos["id"], "reason": reason,
                                                 "why": why})
            n = journal.counter(f"suspect_streak:{pos['id']}") + 1 if reason == "stop" else 0
            _set_streak(journal, pos["id"], n)
            if n >= SUSPECT_ALERT_CYCLES:
                _exit_blocked_alert(pos, "quotes suspect", today, journal, send)
            return
    _set_streak(journal, pos["id"], 0)
    if reason == "take_profit":
        why = _tp_quotes_loose(s, l)
        if why and time_due:
            reason = "time_exit"  # a loose TP must never hide a due time exit
        elif why:
            journal.log_event("quotes_suspect", {"pos_id": pos["id"], "reason": reason,
                                                 "why": why})
            return
        else:
            n = tp_seen + 1
            if n < RULES_V0["tp_confirm_cycles"]:
                _set_streak(journal, pos["id"], n, "tp")
                return  # one low mid can be a bad print: wait for the next cycle to confirm
    if reason is None:
        return
    _place_exit(pos, _exit_limit(pos, s, l, journal, reason=reason), reason, today, settings,
                client, journal, send)


def _manage_stale(pos, q, now, settings, client, journal, send) -> None:
    order = client.get_order(pos["exit_order_id"])
    if not order:
        return
    st = order.get("status")
    if st == "filled" or st in _TERMINAL_UNFILLED:
        return  # sync_orders settles it next cycle
    ts = order.get("submitted_at") or order.get("created_at")
    if not ts or now - datetime.fromisoformat(ts) <= STALE_EXIT:
        return
    if q is None:  # cannot compute the natural cap: leave the order working
        journal.log_event("quotes_missing", {"pos_id": pos["id"], "step": "stale_exit"})
        return
    s, l = q
    prev = abs(float(order["limit_price"]))
    if not client.cancel_order(order["id"]):
        journal.log_event("cancel_failed", {"pos_id": pos["id"], "order_id": order["id"]})
    after = client.get_order(order["id"])
    if not after or after.get("status") not in _TERMINAL_UNFILLED:
        # Not confirmed yet: sync_orders reverts it once the broker confirms, and the open-
        # position flow then reprices from the journal's last attempt.
        journal.log_event("cancel_unconfirmed", {"pos_id": pos["id"], "order_id": order["id"],
                                                 "status": (after or {}).get("status")})
        return
    # Broker confirmed the exit ended unfilled: closing -> open (valid transition), then reprice.
    if after.get("client_order_id"):
        _mark_attempt_dead(journal, pos["id"], after["client_order_id"], after.get("status"))
    journal.revert_to_open(pos["id"])
    today = now.astimezone(ET).date()
    reason = pos.get("exit_reason") or "reprice"
    # Re-judge from fresh quotes: a stop (or a due time exit) outranks a working take profit.
    basis = pos.get("credit_mid") or pos["entry_price"]
    expiry = parse_occ(_legs(pos)[0])[1]
    fresh = exit_reason(basis, round(s.mid - l.mid, 2), expiry, today, RULES_V0)
    if fresh == "stop":
        reason = "stop"
    elif reason == "take_profit":
        if (expiry - today).days <= RULES_V0["time_exit_dte"]:
            reason = "time_exit"
        elif fresh != "take_profit" or round(prev, 2) >= _tp_cap(pos):
            # The profit isn't really there (gone, or not fillable at the cap). Keep holding;
            # the next cycles re-check from fresh quotes and start a new ladder if it returns.
            journal.log_event("take_profit_abandoned", {"pos_id": pos["id"], "limit": prev})
            journal.set_counter(f"tp_abandoned_at:{pos['id']}",
                                journal.exit_attempts(pos["id"]))
            return
    _place_exit(pos, _exit_limit(pos, s, l, journal, prev_limit=prev, reason=reason), reason,
                today, settings, client, journal, send)


def _sync_message(kind: str, pos: dict | None) -> str | None:
    if pos is None:
        return None
    tag = f"#{pos['idea_id']} {pos.get('underlying')}"
    if kind == "filled":
        return (f"{tag} paper entry FILLED at ${float(pos['entry_price']):.2f} credit — "
                f"exits are now managed")
    if kind == "cancelled":
        return (f"{tag} paper entry EXPIRED/CANCELLED unfilled — the bot is not managing this; "
                f"manage any manual trade yourself from the entry alert")
    if kind == "closed":
        return (f"{tag} closed at ${float(pos['exit_price']):.2f}, "
                f"P&L ${float(pos['pnl'] or 0.0):.2f}")
    return None


def _sync_and_alert(journal, client, send, where: str) -> None:
    """Settle broker-confirmed fills/cancels, then tell the owner about each one."""
    try:
        evs = sync_orders(journal, client)
    except Exception as e:
        _record_error(journal, where, e)
        return
    for ev in evs:
        kind, _, pid = ev.partition(":")
        try:
            msg = _sync_message(kind, journal.position(int(pid)))
            if msg:
                send(msg)
        except Exception as e:  # one bad alert must not stop the others
            _record_error(journal, f"{where}:alert", e)


def manage_once(now: datetime, *, settings=None, client=None, journal=None, send=None) -> None:
    settings, client, journal, send = _deps(settings, client, journal, send)
    if not _market_open(client):
        return
    today = now.astimezone(ET).date()
    _sync_and_alert(journal, client, send, "manage:sync")  # exits must still be managed
    for pos in journal.pending_positions():
        try:
            _ladder_entry(pos, now, settings, client, journal, send)
        except Exception as e:
            _record_error(journal, f"entry_ladder:{pos['id']}", e)
    opens = [p for p in journal.open_positions() if p["status"] == "open"]
    for pos in opens:
        try:
            _manage_open(pos, today, settings, client, journal, send)
        except Exception as e:
            _record_error(journal, f"manage:{pos['id']}", e)
    handled = {p["id"] for p in opens}
    for pos in journal.open_positions():
        if pos["status"] != "closing" or pos["id"] in handled:
            continue  # skip exits placed this very cycle (already marked)
        try:
            q = _leg_quotes(client, pos)
            if q is not None:
                journal.update_mark(pos["id"], round(q[0].mid - q[1].mid, 2))
            _manage_stale(pos, q, now, settings, client, journal, send)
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
    # Fills after the last manage run must be recorded first, or reconcile reports them.
    _sync_and_alert(journal, client, send, "nightly:sync")
    try:
        mismatches = reconcile(journal, client, settings.UNIVERSE)
    except Exception as e:  # the daily summary must still go out
        _record_error(journal, "nightly:reconcile", e)
        send(f"Reconcile failed ({type(e).__name__}), positions not checked")
    else:
        journal.log_event("reconcile", {"mismatches": mismatches})
        if mismatches == [{"error": "broker_unreachable"}]:
            send("Reconcile: broker unreachable, positions not checked")
        elif mismatches:
            send("Reconcile mismatch (journal vs broker):\n" + "\n".join(
                f"{m['symbol']}: expected {m['expected']}, broker {m['broker']}"
                for m in mismatches))
    send(alerts.format_daily(daily_summary(journal, settings, today)))


# ---------------- scheduler ----------------

def build_scheduler(scan_job, manage_job, nightly_job) -> BlockingScheduler:
    """Zero-arg job callables. One worker thread so jobs never run concurrently."""
    sched = BlockingScheduler(timezone=ET, executors={"default": ThreadPoolExecutor(1)})
    opts = {"coalesce": True, "max_instances": 1, "misfire_grace_time": 300}
    days = "mon-fri"
    # v0.2: scan every 30 min, 10:00-15:30 ET (skips the noisy open; last entry has 30 min to fill)
    sched.add_job(scan_job, CronTrigger(day_of_week=days, hour="10-15", minute="0,30",
                                        timezone=ET), id="scan", **opts)
    sched.add_job(manage_job, OrTrigger([
        CronTrigger(day_of_week=days, hour=9, minute="35-55/5", timezone=ET),
        CronTrigger(day_of_week=days, hour="10-15", minute="*/5", timezone=ET),
    ]), id="manage", **opts)
    sched.add_job(nightly_job, CronTrigger(day_of_week=days, hour=16, minute=30, timezone=ET),
                  id="nightly", **opts)
    return sched
