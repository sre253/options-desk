"""The paper runner (spec 6.7, R55): every session, re-runs today's replay to "now" for every
book and sends the owner's private group a Telegram message per new decision, fill and exit.

    python -m desk.books.live

Overnight (R55 follow-up): Cboe's overnight session opens 20:15 ET and RC posts in it, and the
recorder quotes from 20:00 ET, so the live pass below also runs 20:15 to 09:30 ET for the next
session day (Sunday evening -> Monday; none the evening before a weekend or holiday) and from
00:00 to 09:30 on a session day. Keys keep the trading day, so the 09:30 runs never re-send an
overnight event. A session evening runs the day's final/outbox step first (unchanged, to 23:59),
then the overnight pass with the rest of MAX_PER_RUN.

Schwab login reminder: once per ET day (session or not), at the first run from 16:30 ET, one
message when the books' login (SchwabData.token_expires_at, token file only) is missing, expired
or expires within 48 h; key "{date}|login", marked only when sent, counts against MAX_PER_RUN.

On session days (ET):
- 09:00-09:30: the pre-open note, once: SPY's last against the prior session's close
  (daily_bars), numbers only ($SPX does not trade overnight).
- 09:30 to the settlement time (close + 15 min): every PAPER_RUN_SECONDS, replay t1, rc and the
  own books up to now - SETTLE_LAG (the recorder commits a tick's quotes after its Schwab GETs,
  so the last seconds are not settled yet), add each own-book order's legs to the recorder's
  watch table (reason own:<account>, 3 s quotes), send one message per new event of the
  PAPER_ALERT_ACCOUNTS accounts, then read up to SCREEN_READS_PER_RUN pending screenshots
  (when ANTHROPIC_API_KEY is set and the SDK installed), so alerts never wait on Claude:
  - an own book's accepted entry, in the spec 6.7 format with a "Why" line (premium adds that it
    is carried to later days until its exit or expiry);
  - fills, take profit / stop / time / event / channel exits and settlements (one short line);
    an own entry not filled by its deadline;
  - a channel book's entry when decided ("working at {limit}", or the mid without a credit),
    its fill ("filled ... at {price}"), a follow entry skipped after its wait ("skipped: market
    {x} vs posted {y}", entry_price_ran), a working entry replaced by a material edit, and a
    follow channel exit when placed ("exit at market" or "exit limit {limit} working");
  - a channel book's entry alert skipped before or at its order (X5: unresolvable,
    unsupported_underlying, credit_implausible, unaffordable, unaffordable_at_fill, governor
    rejections), once, kind "skip": the parsed spread and "skipped: {reason}" in plain words;
    a weekend/holiday date rolled to the next session says "date 12/06 read as 12/07" on its
    working message;
  - a correction line when an already-sent event of the same trade changes (I2).
  Every other account appears only in the scorecard.
- 16:20 ET (13:20 on early closes), once: the full replay; data/reports/books-YYYY-MM-DD.md
  (beside books.db) and its CSVs; book_days upserted (per-day P&L: a carried trade counts
  pnl - prev_pnl); book_carry written for the day (the positions still open, X4; every later
  pass of the next session replays with them; without them it warns once "carry missing");
  the day's remaining event messages and the
  scorecard text saved in paper_outbox. Later runs only retry the outbox, until 23:59 ET; then
  one log line says it was not delivered.

Keys (alerts_sent): "{day}|{account}|{trade or entry key}|{kind}|{hash}", kind decision / fill /
exit / unfilled (and, channel books, skipped / skip / replaced / exit_market / exit_limit); hash: a short digest of the event's legs, sides and exit reason (no price or
time). A re-run never re-sends an event; an event whose content changes under the same
"{day}|{account}|{key}|{kind}" sends one "[account] correction: ..." line. Also "{date}|login", "{day}|preopen",
"{day}|final", "{day}|scorecard|{chunk}", "{day}|scorecard", "{day}|undelivered". A key is
marked once Telegram accepts the message (at-least-once: a send whose reply is lost is resent);
a permanent 4xx (not 429) is marked failed and skipped. A retryable failure stops the run's
sending. At most MAX_PER_RUN sends a run, SEND_GAP s apart.

Own-book alerts in their own group: with BOOKS_TELEGRAM_OWN_CHAT_ID set (same bot token), the
event messages (decision / fill / exit / unfilled / correction) of an own-book account
(report.is_own_account: rc_fade*, premium*) go to that chat and every other account's to
BOOKS_TELEGRAM_CHAT_ID; the scorecard goes to both (keys "{day}|scorecard|{i}" and
"{day}|scorecard" for the main chat, "{day}|own|scorecard|{i}" and "{day}|own|scorecard" for the
own chat; the day is done when both are delivered, or at 23:59 with one "not delivered" line
per chat that lacks it); the pre-open note and the login reminder go to the main chat only.
Faults are per chat (one ERROR per ET day per chat naming its setting; the other chat still
sends). MAX_PER_RUN is one budget for both chats, which take turns. Unset: everything goes to
the main chat, as before. Existing keys are unchanged, so nothing already sent is re-sent.

Logs hold counts only: never message text, tokens or Telegram payloads.
"""
from __future__ import annotations

import hashlib
import logging
import os
import resource
import sqlite3
import sys
import time as _time
from collections import deque
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from desk.books import card, scorecard
from desk.books.account import parse_occ_schwab
from desk.books.calendar import is_session
from desk.books.followers import _ceil_cent
from desk.books.governor import underlying
from desk.books.replay import close_time, prev_session, settlement_time
from desk.books.report import (OWN, is_own_account, make_own_books, put_carry, render,
                               replay_sections, write_csvs)
from desk.books.scorecard import money
from desk.books.sim import ET, OPEN
from desk.books.store import BooksStore
from desk.books.telegram import FAULT, OK, PERMANENT, BooksTelegram, split

log = logging.getLogger(__name__)

PREOPEN = time(9, 0)
OVERNIGHT_START = time(20, 15)                 # Cboe's overnight session opens
LOGIN_CHECK = time(16, 30)                     # first run from here sends the login reminder
LOGIN_WARN = timedelta(hours=48)
LOGIN_CMD = "sudo -u optionsdesk venv/bin/python -m desk.books.schwab --login"
LOGIN_HOWTO = f"Log in on the droplet: {LOGIN_CMD}"
FINAL_AFTER_CLOSE = timedelta(minutes=20)      # 16:20 ET, 13:20 on an early close
LAST_SEND = time(23, 59)                       # outbox retries stop here
SETTLE_LAG = timedelta(seconds=15)
MAX_PER_RUN = 18
SEND_GAP = 1.1          # s between sends (Telegram: about 20 a minute in a group)
SCREEN_READS_PER_RUN = 10
SCREEN_BUDGET_S = 90.0  # no new screenshot read starts after this much of the run
DB_TIMEOUT = 30.0
DEFAULT_ALERT_ACCOUNTS = "rc_fade/1k,premium/1k,t1_follow/10k,rc_follow/10k"
LABELS = ("t1", "rc", OWN)
KINDS = {"replaced": 0, "decision": 1, "fill": 2, "exit_limit": 3, "exit_market": 4,
         "exit": 5, "unfilled": 6, "skipped": 7, "skip": 1}
EXIT_WORDS = {"take_profit": "take profit", "stop": "stop", "time_exit": "time exit",
              "event_exit": "event exit", "channel_exit": "channel exit",
              "channel_exit_limit": "channel exit (limit)", "settled": "settled",
              "settled_late": "settled late"}
EXIT_ORDERS = {"exit_at_market": "exit_market", "exit_limit_working": "exit_limit"}
PREOPEN_SYMBOLS = ("SPY",)
MULTI_DAY = "Multi-day: carried to later days until its exit or expiry."
MAIN, OWN_CHAT = "main", "own"       # the two Telegram chats (OWN_CHAT only when its id is set)
CHAT_SETTING = {MAIN: "BOOKS_TELEGRAM_CHAT_ID", OWN_CHAT: "BOOKS_TELEGRAM_OWN_CHAT_ID"}
_OWN_BOOKS = {b.account_name: b for b in make_own_books()}
_watched: set = set()       # watch rows this process already wrote (skip the write when unchanged)


def final_time(day: date) -> datetime:
    return close_time(day) + FINAL_AFTER_CLOSE


def alert_accounts(settings) -> set[str]:
    raw = getattr(settings, "PAPER_ALERT_ACCOUNTS", DEFAULT_ALERT_ACCOUNTS)
    return {a.strip() for a in raw.split(",") if a.strip()}


# --- message text -------------------------------------------------------------------------
def _et(ts: datetime, day: date) -> str:
    t = ts.astimezone(ET)
    return f"{t:%H:%M} ET" if t.date() == day else f"{t:%m/%d %H:%M} ET"


def _pairs(legs) -> list[tuple]:
    """(right, short, long) per right: the sold and the bought strike of each spread."""
    out = []
    by: dict[str, dict] = {}
    for sym, side, *_ in legs:
        _, _, right, k = parse_occ_schwab(sym)
        by.setdefault(right, {})[side] = k
    for right, sides in by.items():
        if "sell" in sides and "buy" in sides:
            out.append((right, sides["sell"], sides["buy"]))
    return out


def spread_text(legs, fallback: str = "") -> str:
    """'SPX 7410/7430C'; an iron condor 'XSP 673/672P + 699/700C'."""
    if not legs:
        return fallback
    u = underlying(parse_occ_schwab(legs[0][0])[0])
    return u + " " + " + ".join(f"{s:g}/{l:g}{r}" for r, s, l in _pairs(legs))


def _structure(spreads) -> str:
    if len(spreads) > 1:
        return "iron condor"
    return "bull put" if spreads[0][0] == "P" else "bear call"


def _legs_text(spreads) -> str:
    return " · ".join(f"SELL {s:g}{r} / BUY {l:g}{r}" for r, s, l in spreads)


def entry_text(account: str, key: str, e: dict, day: date) -> str:
    """Spec 6.7's entry alert."""
    paper = "PAPER live-sized" if account.endswith("/1k") else "PAPER"
    qty = e["legs"][0][2] if e["legs"] else 1
    te = e["time_exit"].astimezone(ET)
    lines = [
        f"[{account}] {paper}  #{key}  {e['underlying']} {_structure(e['spreads'])}  "
        f"exp {e['expiry'].isoformat()}",
        f"{_legs_text(e['spreads'])}   qty {qty}",
        f"Limit credit ${e['limit']:.2f} (fixed, no chasing; cancel {_et(e['deadline'], day)})",
        f"Max loss ${e['max_loss']:,.2f} · collateral ${e['collateral']:,.2f}",
        f"Take profit: buy back at ${e['take_profit']:.2f} · Stop: ${e['stop']:.2f} · "
        f"Time exit: {te:%m/%d %H:%M} ET",
    ]
    if account.startswith("premium"):
        lines.append(MULTI_DAY)
    lines.append(f"Why: {e['why']}" if e.get("why") else "Why: n/a")
    return "\n".join(lines)


def entry_summary(key: str, e: dict) -> str:
    return (f"entry #{key} {e['underlying']} {_structure(e['spreads'])} exp "
            f"{e['expiry'].isoformat()}: {_legs_text(e['spreads'])} limit ${e['limit']:.2f}")


def fill_summary(account: str, t, day: date, after_wait: bool = False) -> str:
    book = _OWN_BOOKS.get(account)
    if book is None:        # a channel book: at the posted credit, or the market after the wait
        return (f"filled {spread_text(t.legs, t.key)} at {t.entry:.2f}"
                + (f" (posted {t.alert_price:.2f})" if t.alert_price is not None else "")
                + (" at the market after the 5-min wait" if after_wait else "")
                + f" {_et(t.opened_at, day)}")
    s = (f"filled {spread_text(t.legs, t.key)} @{t.entry:.2f}"
         + (f" (alert {t.alert_price:.2f})" if t.alert_price is not None else "")
         + f" {_et(t.opened_at, day)}")
    if t.legs:
        expiry = parse_occ_schwab(t.legs[0][0])[1]
        te = book.time_exit(expiry, t.opened_at).astimezone(ET)
        s += (f" · TP {_ceil_cent((1 - book.tp_keep) * t.entry):.2f} · stop "
              f"{book.stop_mult * t.entry:.2f} · time exit {te:%m/%d %H:%M} ET")
    return s


def exit_summary(t, day: date) -> str:
    px = "" if t.exit is None else f" @{t.exit:.2f}"
    pnl = "" if t.pnl is None else f", net P&L {money(t.pnl)}"
    return f"{EXIT_WORDS[t.reason]} {spread_text(t.legs, t.key)}{px} {_et(t.closed_at, day)}{pnl}"


def fill_text(account: str, t, day: date, after_wait: bool = False) -> str:
    return f"[{account}] {fill_summary(account, t, day, after_wait)}"


def working_summary(d, day: date, note: str = "") -> str:
    px = f"{d.price:.2f}" if d.price is not None else "the mid (no posted credit)"
    return (f"entry {spread_text(d.legs, d.key)} working at {px} {_et(d.ts, day)}"
            + (f" ({note})" if note else ""))


# X5: entry codes whose alert never got (or lost) its working order, each with one message;
# any other rejected entry decision (a governor rejection) is "skipped: {reasons}"
SKIP_WORDS = {"unsupported_underlying": None, "unresolvable": None,
              "credit_implausible": "credit looks wrong", "unaffordable": "not enough cash",
              "unaffordable_at_fill": "not enough cash"}


def _written(rule) -> str | None:
    """An expiry rule as written, a date zero-padded ("12/06")."""
    if rule is None:
        return None
    if "/" in rule:
        try:
            mo, dd = (int(x) for x in rule.split("/"))
            return f"{mo:02d}/{dd:02d}"
        except ValueError:
            return rule
    return rule


def rolled_note(code: str) -> str:
    """'expiry_rolled:2026-12-06->2026-12-07' -> 'date 12/06 read as 12/07'."""
    a, b = (date.fromisoformat(x) for x in code.split(":", 1)[1].split("->"))
    return f"date {a:%m/%d} read as {b:%m/%d}"


def alert_words(alert) -> str:
    """The parsed alert in plain words: 'SPX bear call 7410/7430C exp 12/06 credit 7.30'."""
    und, right, short, long_, rule, credit = alert
    kind = "bull put" if right == "P" else "bear call"
    w = _written(rule)
    return (f"{und} {kind} {short:g}/{long_:g}{right}" + (f" exp {w}" if w else "")
            + (f" credit {credit:.2f}" if credit is not None else " no credit"))


def skip_reason(d, alert) -> str:
    code = d.reasons[0]
    if code == "unsupported_underlying":
        return f"{alert[0]} not supported"
    if code == "unresolvable":
        w = _written(alert[4])
        return f"expiry {w} already past" if d.detail == "past" and w else "cannot read the expiry"
    if len(d.reasons) == 1 and SKIP_WORDS.get(code):
        return SKIP_WORDS[code]
    return ", ".join(SKIP_WORDS.get(r) or r.replace("_", " ") for r in d.reasons)


def skip_summary(d, alert, day: date) -> str:
    return f"{alert_words(alert)} skipped: {skip_reason(d, alert)} {_et(d.ts, day)}"


def _slot(key: str) -> tuple:
    """'CH:msg:event:n' -> (CH, msg, n): the alert's place in its message, across edits."""
    ch, msg, _, n = key.rsplit(":", 3)
    return ch, msg, n


def skipped_summary(d, posted_credit: bool, day: date) -> str:
    what = "posted" if posted_credit else "mid"
    return (f"skipped {spread_text(d.legs, d.key)}: market {d.price:.2f} vs {what} "
            f"{d.posted:.2f} after the 5-min wait {_et(d.ts, day)}")


def replaced_summary(key: str, legs, ts, day: date) -> str:
    return (f"working entry {spread_text(legs, key)} cancelled: the alert was edited, "
            f"replaced {_et(ts, day)}")


def exit_order_summary(d, day: date) -> str:
    sp = spread_text(d.legs, d.key)
    if d.reasons == ("exit_at_market",):
        return f"exit at market {sp} (natural {d.price:.2f}) {_et(d.ts, day)}"
    return f"exit limit {d.price:.2f} working {sp} {_et(d.ts, day)}"


def exit_text(account: str, t, day: date) -> str:
    return f"[{account}] {exit_summary(t, day)}"


def _digest(*parts) -> str:
    return hashlib.sha1(repr(parts).encode()).hexdigest()[:8]


def _legs_id(legs) -> tuple:
    return tuple((sym, side) for sym, side, *_ in legs)


def events_of(day: date, account: str, res) -> list[dict]:
    """Every alertable event of one account's result: ts, kind, base key, hash (content, no
    price or time), text (the first message) and summary (a correction's text)."""
    p = f"{day.isoformat()}|{account}|"
    out = []

    def add(ts, key, kind, h, text, summary):
        out.append(dict(ts=ts, kind=kind, account=account, base=f"{p}{key}|{kind}", hash=h,
                        text=text, summary=summary))
    for key, e in res.entries.items():
        add(e["ts"], key, "decision", _digest(_legs_id(e["legs"]), e["underlying"], e["expiry"]),
            entry_text(account, key, e, day), entry_summary(key, e))
    filled = {t.key for t in res.trades}
    channel = not is_own_account(account)
    decided = {d.key: d for d in res.decisions if d.accepted}
    after_wait = {d.key for d in res.decisions if d.reasons == ("filled_at_market_after_wait",)}
    alerts = {d.key: d.alert for d in res.decisions if d.alert}
    rolled = {d.key: rolled_note(d.reasons[0]) for d in res.decisions
              if d.reasons and d.reasons[0].startswith("expiry_rolled:")}
    skipped_slots: dict = {}
    for d in res.decisions:
        if d.key in res.entries and d.key not in filled and d.reasons == ("entry_unfilled",):
            msg = f"#{d.key} not filled by its deadline {_et(d.ts, day)}: cancelled"
            add(d.ts, d.key, "unfilled", _digest(_legs_id(res.entries[d.key]["legs"])),
                f"[{account}] {msg}", msg)
        if not channel or d.key in res.entries:
            continue
        if d.accepted and d.legs:
            notes = [rolled[d.key]] if d.key in rolled else []
            if skipped_slots.get(_slot(d.key), d.key) != d.key:
                notes.append("the alert was edited: the earlier skip no longer applies")
            msg = working_summary(d, day, "; ".join(notes))
            add(d.ts, d.key, "decision", _digest(_legs_id(d.legs)), f"[{account}] {msg}", msg)
        elif not d.accepted and d.reasons and (
                d.alert or d.reasons == ("unaffordable_at_fill",)) and d.key in alerts:
            alert = alerts[d.key]
            msg = skip_summary(d, alert, day)
            skipped_slots[_slot(d.key)] = d.key
            add(d.ts, d.key, "skip", _digest(alert[:5], "skip", d.reasons, d.detail),
                f"[{account}] {msg}", msg)
        elif d.reasons == ("entry_price_ran",):
            msg = skipped_summary(d, getattr(decided.get(d.key), "price", None) is not None, day)
            add(d.ts, d.key, "skipped", _digest(_legs_id(d.legs), "skipped"),
                f"[{account}] {msg}", msg)
        elif d.reasons == ("edit_replaced_working",):
            legs = decided[d.key].legs if d.key in decided else ()
            msg = replaced_summary(d.key, legs, d.ts, day)
            add(d.ts, d.key, "replaced", _digest(_legs_id(legs), "replaced"),
                f"[{account}] {msg}", msg)
        elif d.reasons and d.reasons[0] in EXIT_ORDERS:
            kind = EXIT_ORDERS[d.reasons[0]]
            msg = exit_order_summary(d, day)
            add(d.ts, d.key, kind, _digest(_legs_id(d.legs), kind), f"[{account}] {msg}", msg)
    for t in res.trades:
        w = t.key in after_wait
        if t.prev_pnl is None:      # a carried trade's fill was its entry day's (X4)
            add(t.opened_at, t.key, "fill", _digest(_legs_id(t.legs)),
                fill_text(account, t, day, w), fill_summary(account, t, day, w))
        if t.closed_at is not None and t.reason in EXIT_WORDS:
            add(t.closed_at, t.key, "exit", _digest(_legs_id(t.legs), t.reason),
                exit_text(account, t, day), exit_summary(t, day))
    return out


def pending_messages(day: date, sections, sent: set[str], accounts: set[str]) -> list[tuple]:
    """(key, text) of the listed accounts' unsent events, oldest first; an event whose base key
    was sent with other content becomes one correction line."""
    by_base: dict[str, set] = {}
    for k in sent:
        base, _, h = k.rpartition("|")
        by_base.setdefault(base, set()).add(h)
    evs = [e for _, _, res, _ in sections for name, r in res.items() if name in accounts
           for e in events_of(day, name, r)]
    evs.sort(key=lambda e: (e["ts"], KINDS[e["kind"]], e["account"], e["base"]))
    out = []
    for e in evs:
        key = f"{e['base']}|{e['hash']}"
        if key in sent:
            continue
        if e["base"] in by_base:
            out.append((key, f"[{e['account']}] correction: {e['summary']}"))
        else:
            out.append((key, e["text"]))
    return out


def day_share(t) -> float | None:
    """A trade's P&L on this day: its full P&L, less the previous day's end P&L when it was
    carried in (X4), so a trade's daily shares sum to its final P&L."""
    if t.pnl is None:
        return None
    return round(t.pnl - (t.prev_pnl or 0.0), 2)


def day_rows(day: date, sections) -> list[dict]:
    """book_days rows, per DAY: realised (the day's share of trades closed today), marked (of
    trades open at their last mark), pnl = both. trades counts the day's new trades; wins and
    losses the trades closed today (on their full P&L)."""
    rows = []
    for _, _, res, _ in sections:
        for name, r in sorted(res.items()):
            shares = [day_share(t) for t in r.trades if t.pnl is not None]
            done = [day_share(t) for t in r.trades if t.closed_at is not None and t.pnl is not None]
            marked = [day_share(t) for t in r.trades if t.closed_at is None and t.pnl is not None]
            full = [t.pnl for t in r.trades if t.closed_at is not None and t.pnl is not None]
            rows.append(dict(account=name, day=day, pnl=round(sum(shares), 2),
                             realised=round(sum(done), 2), marked=round(sum(marked), 2),
                             trades=sum(1 for t in r.trades if t.prev_pnl is None),
                             wins=sum(1 for x in full if x > 0),
                             losses=sum(1 for x in full if x < 0),
                             worst_loss=round(min([0.0] + shares), 2), breach=int(r.day.breach)))
    return rows


# --- pre-open note -------------------------------------------------------------------------
def _last(store, symbol: str, now: datetime):
    """(price, seen_last) of the latest quote first observed at or before now, or None."""
    r = store.conn.execute(
        "select bid, ask, last, seen_last from quotes where symbol=? and seen_first <= ?"
        " order by seen_first desc, ts desc limit 1",
        (symbol, now.astimezone(timezone.utc).isoformat())).fetchone()
    if r is None:
        return None
    bid, ask, last, seen = tuple(r)
    px = last if last is not None else (None if bid is None or ask is None else (bid + ask) / 2)
    return None if px is None else (float(px), datetime.fromisoformat(seen))


def preopen_text(store, day: date, now: datetime) -> str:
    L = [f"options-desk books pre-open {day.isoformat()}"]
    for sym in PREOPEN_SYMBOLS:
        got = _last(store, sym, now)
        bars = store.daily_bars(sym, day, 1)
        if got is None or not bars:
            L.append(f"{sym}: n/a")
            continue
        px, seen = got
        prev = bars[-1]
        chg = px - prev.close
        pct = chg / prev.close * 100 if prev.close else 0.0
        L.append(f"{sym} {px:.2f} (as of {_et(seen, day)}) vs prior close {prev.close:.2f} "
                 f"({prev.day.isoformat()}): {chg:+.2f} ({pct:+.2f}%)")
    return "\n".join(L)


# --- sending -------------------------------------------------------------------------------
PHOTO = "PHOTO:"        # an outbox row whose text is PHOTO:<png path> is sent as a picture


def _deliver(telegram, text: str) -> str:
    if text.startswith(PHOTO):
        f = getattr(telegram, "deliver_photo", None)
        if f is None:
            return PERMANENT
        try:
            png = Path(text[len(PHOTO):]).read_bytes()
        except OSError as e:
            log.warning("trade card unreadable: %s", type(e).__name__)
            return PERMANENT
        return f(png)
    f = getattr(telegram, "deliver", None)
    if f is not None:
        return f(text)
    return OK if telegram.send(text) else "retry"


def _channel_fault(store, now: datetime, code, chat: str = MAIN) -> None:
    """One ERROR per ET day per chat: the channel itself refuses messages; nothing is marked."""
    d = now.astimezone(ET).date().isoformat()
    key = f"{d}|channel_fault" if chat == MAIN else f"{d}|{chat}|channel_fault"
    if store.was_sent(key):
        return
    log.error("telegram channel fault (http %s, %s chat): check %s (a migrated group gets a new "
              "-100... id) and that the bot is still a member of the group; nothing is marked "
              "for that chat, its backlog is kept and retried every run",
              code, chat, CHAT_SETTING[chat])
    store.mark_sent(key, now, status="marker")


def chat_of(key: str, own_on: bool) -> str:
    """The chat a key goes to: an own-book account's events and the own scorecard ("{day}|own|
    ...") to the own chat when it is on; everything else (follow books, scorecard, pre-open,
    login) to the main chat."""
    if not own_on:
        return MAIN
    parts = key.split("|")
    account = parts[1] if len(parts) > 1 else ""
    return OWN_CHAT if account == OWN_CHAT or is_own_account(account) else MAIN


def _channels(telegram, own_telegram=None) -> tuple[bool, dict]:
    """(own routing on, {chat: telegram} of the configured chats)."""
    own_on = own_telegram is not None and own_telegram.configured
    ch = {}
    if telegram.configured:
        ch[MAIN] = telegram
    if own_on:
        ch[OWN_CHAT] = own_telegram
    return own_on, ch


def _send_routed(items, store, channels: dict, now: datetime, budget: int,
                 sleep) -> tuple[int, dict]:
    """Send (chat, key, text), marking each key sent; SEND_GAP s between sends. One budget for
    all chats; each chat's items keep their order and the chats take turns, so neither starves
    the other. Per chat:
    - RETRY: stop that chat for the run (nothing more marked).
    - FAULT, or a second PERMANENT in a row: a channel fault; stop that chat, mark nothing for
      it (the previous PERMANENT included), log one ERROR per ET day per chat.
    - an isolated PERMANENT: marked failed once the next attempt succeeds or the run ends.
    At most `budget` attempts. Returns (sent, {chat: all its items attempted and done})."""
    queues = {c: deque(it[1:] for it in items if it[0] == c) for c in channels}
    held: dict = {c: None for c in channels}    # a PERMANENT not yet known to be isolated
    stopped: set = set()
    order = list(channels)
    n = tries = turn = 0
    while tries < budget:
        live = [c for c in order[turn:] + order[:turn] if c not in stopped and queues[c]]
        if not live:
            break
        c = live[0]
        turn = (order.index(c) + 1) % len(order)
        key, text = queues[c].popleft()
        if tries:
            sleep(SEND_GAP)
        tries += 1
        tg = channels[c]
        status = _deliver(tg, text)
        if status == FAULT or (status == PERMANENT and held[c] is not None):
            _channel_fault(store, now, getattr(tg, "last_code", None), c)
            stopped.add(c)
            continue
        if held[c] is not None:
            if status != OK:            # RETRY after a PERMANENT: unproven, keep both unmarked
                stopped.add(c)
                continue
            _mark_failed(store, held[c], now)
            held[c] = None
        if status == OK:
            store.mark_sent(key, now)
            n += 1
        elif status == PERMANENT:
            held[c] = key
        else:
            stopped.add(c)
    for c in channels:
        if held[c] is not None and c not in stopped:
            _mark_failed(store, held[c], now)
    return n, {c: c not in stopped and not queues[c] for c in channels}


def _send_all(items, store, telegram, now: datetime, budget: int, sleep) -> tuple[int, bool]:
    """_send_routed for the main chat alone (pre-open note, login reminder)."""
    n, done = _send_routed([(MAIN, k, t) for k, t in items], store, {MAIN: telegram}, now,
                           budget, sleep)
    return n, done[MAIN]


def _mark_failed(store, key: str, now: datetime) -> None:
    store.mark_sent(key, now, status="failed")
    log.warning("telegram refused a message permanently: marked failed, skipped")


# --- one run ---------------------------------------------------------------------------------
def _read_screens(store, channels_db: str, client, settings, now: datetime,
                  t0: float) -> None:
    """Up to SCREEN_READS_PER_RUN reads, one call at a time; no new read starts once
    SCREEN_BUDGET_S of the run (started at monotonic t0) have passed."""
    from desk.books.screenshots import read_pending
    total: dict = {}
    try:
        for _ in range(SCREEN_READS_PER_RUN):
            if _time.monotonic() - t0 >= SCREEN_BUDGET_S:
                total["budget_stop"] = 1
                break
            counts: dict = {}
            made = read_pending(store, channels_db, client, settings.SCREENSHOT_MODEL, limit=1,
                                daily_max=settings.SCREENSHOT_DAILY_MAX, now=now, counts=counts)
            for k, v in counts.items():
                total[k] = total.get(k, 0) + v
            if not made:
                break
    except sqlite3.OperationalError:
        raise
    except Exception as e:      # noqa: BLE001 - screenshots never stop the alerts
        log.warning("screenshots failed: %s", type(e).__name__)
        return
    if total.get("sent") or total.get("cached"):
        log.info("screenshots: %s", " ".join(f"{k}={v}" for k, v in sorted(total.items())))


def _watch_own(store, sections, now: datetime, day: date) -> int:
    rows = []
    for label, _, res, _ in sections:
        if label != OWN:
            continue
        for name, r in res.items():
            for e in r.entries.values():
                if e["expiry"] >= day:
                    rows += [(sym, e["underlying"], e["expiry"].isoformat(),
                              now.astimezone(timezone.utc).isoformat(), f"own:{name}")
                             for sym, _, _ in e["legs"]
                             if (store.conn, sym, name) not in _watched]
    if not rows:
        return 0
    with store.conn:        # one short write transaction
        cur = store.conn.executemany(
            "insert or ignore into watch (symbol, underlying, expiry, added_at, reason)"
            " values (?, ?, ?, ?, ?)", rows)
    _watched.update((store.conn, r[0], r[4][4:]) for r in rows)
    return max(cur.rowcount, 0)


def _expire_outboxes(store, before: date, now: datetime) -> None:
    """An outbox of an earlier day not fully sent: log once (retries stopped at 23:59 ET). A
    finished day is skipped by its markers, without reading its outbox."""
    for d in store.outbox_days():
        if d >= before:
            continue
        p = d.isoformat()
        if store.was_sent(f"{p}|undelivered") or store.was_sent(f"{p}|outbox_checked"):
            continue
        if _lacking(store, d, now):
            _undelivered(store, d, now)


def _check_prev_day(store, day: date, now: datetime) -> None:
    """Once per session day: warn when the previous session day has no book_days rows (the
    16:20 final step never ran, e.g. the service was down from 16:20 to midnight)."""
    key = f"{day.isoformat()}|prev_day_checked"
    if store.was_sent(key):
        return
    prev = prev_session(day)
    if not store.conn.execute("select 1 from book_days where day=? limit 1",
                              (prev.isoformat(),)).fetchone():
        log.warning("no book_days rows for %s: its final step never ran (report and "
                    "scorecard missing; run desk.books.report for it)", prev.isoformat())
    store.mark_sent(key, now, status="marker")


def _check_carry(store, day: date, now: datetime) -> None:
    """Once per day: warn when the previous session's final step (which writes its book_carry
    rows) has not run, so this pass replays without its carried positions."""
    prev = prev_session(day)
    key = f"{day.isoformat()}|carry_missing"
    if store.was_sent(f"{prev.isoformat()}|final") or store.was_sent(key):
        return
    log.warning("carry missing for %s: its final step has not run, so %s replays without "
                "positions carried from it", prev.isoformat(), day.isoformat())
    store.mark_sent(key, now, status="marker")


def _scorecard_key(day: date, chat: str) -> str:
    return f"{day.isoformat()}|scorecard" if chat == MAIN else f"{day.isoformat()}|{chat}|scorecard"


def _own_routed(store, day: date) -> bool:
    """The day's outbox was saved with the own scorecard: its rows are addressed by account
    (own-book rows to the own chat), whatever the setting is now."""
    return any(k.split("|")[1:2] == [OWN_CHAT] for k, _ in store.outbox(day))


def _lacking(store, day: date, now: datetime | None = None) -> list[str]:
    """The chats (main, own) whose scorecard of `day` is not marked delivered; own counts only
    when the day's saved outbox has own rows. A day with the main scorecard delivered and no
    own rows is settled ("{day}|outbox_checked"), so later runs do not read its outbox."""
    d = day.isoformat()
    main_done = store.was_sent(_scorecard_key(day, MAIN))
    if main_done and (store.was_sent(_scorecard_key(day, OWN_CHAT))
                      or store.was_sent(f"{d}|outbox_checked")):
        return []
    chats = (MAIN, OWN_CHAT) if _own_routed(store, day) else (MAIN,)
    lacking = [c for c in chats if not store.was_sent(_scorecard_key(day, c))]
    if not lacking and now is not None:
        store.mark_sent(f"{d}|outbox_checked", now, status="marker")
    return lacking


def _undelivered(store, day: date, now: datetime) -> None:
    sent = store.sent_keys(f"{day.isoformat()}|", statuses=("sent",))
    box = store.outbox(day)
    routed = _own_routed(store, day)
    for chat in _lacking(store, day) or [MAIN]:
        left = sum(1 for k, _ in box if k not in sent and chat_of(k, routed) == chat
                   and not k.endswith("|card"))
        log.warning("scorecard %s not delivered: %d final messages unsent (%s chat)",
                    day.isoformat(), left, chat)
    store.mark_sent(f"{day.isoformat()}|undelivered", now, status="marker")


def _final(now, day: date, settings, store, channels_db: str, accounts,
           own_on: bool = False) -> None:
    """The day's final step, once: report, CSVs, book_days, book_carry (the positions carried
    into the next session) and the outbox."""
    d = day.isoformat()
    sections = replay_sections(store, channels_db, day, settings, LABELS, until=None,
                               reproduce=True)
    out = Path(settings.BOOKS_DB_PATH).parent / "reports" / f"books-{d}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    for _, _, res, _ in sections:
        write_csvs(res, out)
    out.write_text(render(day, sections))
    store.put_book_days(day_rows(day, sections))
    put_carry(store, day, sections)
    items = pending_messages(day, sections, store.sent_keys(f"{d}|"), accounts)
    chunks = split(scorecard.build(store, day))
    items += [(f"{d}|scorecard|{i}", c) for i, c in enumerate(chunks)]
    if own_on:      # the scorecard goes to both chats
        items += [(f"{d}|{OWN_CHAT}|scorecard|{i}", c) for i, c in enumerate(chunks)]
    png = out.parent / f"books-{d}-card.png"
    try:            # the picture never blocks the text scorecard
        png.write_bytes(card.build_png(store, day, sections))
        items.append((f"{d}|scorecard|card", PHOTO + str(png)))
        if own_on:
            items.append((f"{d}|{OWN_CHAT}|scorecard|card", PHOTO + str(png)))
    except Exception as e:      # noqa: BLE001
        log.warning("trade card not made: %s", type(e).__name__)
    store.put_outbox(day, items)
    store.mark_sent(f"{d}|final", now)


def login_expiry(settings, store=None, now: datetime | None = None) -> datetime | None:
    """When the books' Schwab login expires (aware), or None: no token, or unreadable. Reads
    the token file only (no network); never raises (the exception type is logged once per ET
    day when a store and a clock are given)."""
    try:
        from desk.books.schwab import SchwabData
        return SchwabData(settings).token_expires_at()
    except Exception as e:      # noqa: BLE001 - the reminder must never stop the run
        key = None if store is None or now is None else \
            f"{now.astimezone(ET).date().isoformat()}|login_error"
        if key is None or not store.was_sent(key):
            log.warning("schwab login expiry unreadable: %s", type(e).__name__)
            if key is not None:
                store.mark_sent(key, now, status="marker")
        return None


def login_reminder(et: datetime, now: datetime, settings, store, telegram, budget: int,
                   sleep) -> int:
    """Once per ET day (any day), at the first run from 16:30 ET: tell the group when the
    books' Schwab login is missing, expired or expires within 48 h. Marked only when sent."""
    key = f"{et.date().isoformat()}|login"
    if budget <= 0 or et.time() < LOGIN_CHECK or not telegram.configured or store.was_sent(key):
        return 0
    expiry = login_expiry(settings, store, now)
    if expiry is None:
        text = f"Schwab login missing or unreadable for the books recorder: quotes stop. {LOGIN_HOWTO}"
    elif expiry <= now:
        text = (f"Schwab login for the books recorder EXPIRED at "
                f"{expiry.astimezone(ET):%a %m/%d %H:%M} ET: quotes stopped. {LOGIN_HOWTO}")
    elif expiry <= now + LOGIN_WARN:
        text = (f"Schwab login for the books recorder expires "
                f"{expiry.astimezone(ET):%a %m/%d %H:%M} ET. Log in again before then, on the "
                f"droplet: {LOGIN_CMD}")
    else:
        return 0
    return _send_all([(key, text)], store, telegram, now, budget, sleep)[0]


def trading_day(et: datetime) -> tuple[date, bool] | None:
    """(day, overnight) of the live pass at ET time `et` before the session's close, or None."""
    day = et.date()
    if et.time() >= OVERNIGHT_START and is_session(day + timedelta(days=1)):
        return day + timedelta(days=1), True
    return None


def _live_pass(now, et, day: date, settings, store, channels_db: str, telegram, client,
               accounts, budget: int, sleep, t0: float, overnight: bool,
               own_telegram=None) -> int:
    """Replay `day` to now - SETTLE_LAG, watch the own legs, send the new events, read screens."""
    d = day.isoformat()
    _check_prev_day(store, day, now)
    _check_carry(store, day, now)
    sections = replay_sections(store, channels_db, day, settings, LABELS,
                               until=now - SETTLE_LAG, reproduce=False)
    watched = _watch_own(store, sections, now, day)
    pending = pending_messages(day, sections, store.sent_keys(f"{d}|"), accounts)
    del sections
    n = 0
    own_on, channels = _channels(telegram, own_telegram)
    if channels:
        n, _ = _send_routed([(chat_of(k, own_on), k, t) for k, t in pending], store, channels,
                            now, budget, sleep)
    if client is not None:
        _read_screens(store, channels_db, client, settings, now, t0)
    _log_run(et, len(pending), n, watched, False, t0, overnight=overnight, day=d)
    return n


def _final_step(now, et, day: date, settings, store, channels_db: str, telegram, accounts,
                budget: int, sleep, t0: float, own_telegram=None) -> int:
    d = day.isoformat()
    own_on, channels = _channels(telegram, own_telegram)
    if store.was_sent(f"{d}|undelivered") or not _lacking(store, day, now):
        return 0
    if not store.was_sent(f"{d}|final"):
        _final(now, day, settings, store, channels_db, accounts, own_on)
    if not channels:
        return 0
    sent = store.sent_keys(f"{d}|")
    routed = _own_routed(store, day)    # the saved rows decide, not today's setting
    todo = [(k, t) for k, t in store.outbox(day) if k not in sent]
    if et.time() >= LAST_SEND:
        _undelivered(store, day, now)
        return 0
    n, _ = _send_routed([(chat_of(k, routed), k, t) for k, t in todo], store, channels, now,
                        budget, sleep)
    delivered = store.sent_keys(f"{d}|", statuses=("sent",))
    for chat in channels:
        if all(k in delivered for k, _ in store.outbox(day)      # the picture never blocks it
               if chat_of(k, routed) == chat and not k.endswith("|card")):
            store.mark_sent(_scorecard_key(day, chat), now)
    _lacking(store, day, now)           # settles a day with nothing more to deliver
    # else: a row ended failed (or more are pending): the 23:59 line reports it
    _log_run(et, len(todo), n, 0, True, t0)
    return n


def run_once(now: datetime, settings, store, channels_db: str, telegram, client,
             sleep=_time.sleep, own_telegram=None) -> int:
    """One pass at `now` (aware); returns the number of messages sent. own_telegram: the own
    books' chat (None or unconfigured: everything goes to `telegram`)."""
    et = now.astimezone(ET)
    day = et.date()
    _expire_outboxes(store, day, now)
    n = login_reminder(et, now, settings, store, telegram, MAX_PER_RUN, sleep)
    accounts = alert_accounts(settings)
    t0 = _time.monotonic()

    def left() -> int:
        return MAX_PER_RUN - n

    if is_session(day):
        d = day.isoformat()
        open_t = datetime.combine(day, OPEN, ET)
        if et < open_t:
            if et >= datetime.combine(day, PREOPEN, ET):
                key = f"{d}|preopen"
                if telegram.configured and not store.was_sent(key):
                    n += _send_all([(key, preopen_text(store, day, now))], store, telegram, now,
                                   min(1, left()), sleep)[0]
            n += _live_pass(now, et, day, settings, store, channels_db, telegram, client,
                            accounts, left(), sleep, t0, False, own_telegram)
            return n
        if now >= final_time(day):
            n += _final_step(now, et, day, settings, store, channels_db, telegram, accounts,
                             left(), sleep, t0, own_telegram)
        elif now <= settlement_time(day):
            return n + _live_pass(now, et, day, settings, store, channels_db, telegram, client,
                                  accounts, left(), sleep, t0, False, own_telegram)
    nxt = trading_day(et)
    if nxt is not None:
        n += _live_pass(now, et, nxt[0], settings, store, channels_db, telegram, client,
                        accounts, left(), sleep, t0, True, own_telegram)
    return n


def _log_run(et, pending: int, sent: int, watched: int, final: bool, t0: float,
             overnight: bool = False, day: str = "") -> None:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    rss_mb = rss / (1 << 20) if sys.platform == "darwin" else rss / 1024
    log.info("run %s: pending=%d sent=%d watch+=%d final=%s overnight=%s day=%s took=%.1fs "
             "maxrss=%.0fMB", et.strftime("%H:%M:%S"), pending, sent, watched, final, overnight,
             day, _time.monotonic() - t0, rss_mb)


# --- service -------------------------------------------------------------------------------
def all_accounts() -> set[str]:
    from desk.books.report import make_books
    return ({b.account_name for label in ("t1", "rc") for b in make_books(label)}
            | {b.account_name for b in make_own_books()})


def warn_unknown_accounts(settings) -> list[str]:
    """Warn once per PAPER_ALERT_ACCOUNTS name that matches no account (a typo sends nothing)."""
    unknown = sorted(alert_accounts(settings) - all_accounts())
    for name in unknown:
        log.warning("PAPER_ALERT_ACCOUNTS: %r matches no account", name)
    return unknown


def make_client():
    """An Anthropic client for the screenshot reader (60 s timeout, 1 retry), or None (logged)
    without a key or SDK."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        log.warning("ANTHROPIC_API_KEY not set: screenshots are not read")
        return None
    try:
        import anthropic
    except ImportError:
        log.warning("anthropic SDK not installed: screenshots are not read")
        return None
    return anthropic.Anthropic(timeout=60, max_retries=1)


_NO_CLIENT = object()


def main(argv=None, settings=None, store=None, telegram=None, client=_NO_CLIENT,
         clock=lambda: datetime.now(timezone.utc), sleep=_time.sleep, runs: int | None = None,
         own_telegram=None) -> int:
    """Exit 2 on bad settings or a missing BOOKS_DB_PATH (never creates an empty books.db)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if settings is None:
        try:
            from desk.books.settings import BooksSettings
            settings = BooksSettings()
        except Exception as e:      # noqa: BLE001 - pydantic errors can echo values
            print(f"bad settings: {type(e).__name__}", file=sys.stderr)
            return 2
    if store is None:
        if not Path(settings.BOOKS_DB_PATH).exists():
            print("BOOKS_DB_PATH does not exist (start the recorder first, or fix the path)",
                  file=sys.stderr)
            return 2
        store = BooksStore(settings.BOOKS_DB_PATH, timeout=DB_TIMEOUT)
    telegram = telegram or BooksTelegram(settings.BOOKS_TELEGRAM_BOT_TOKEN,
                                         settings.BOOKS_TELEGRAM_CHAT_ID)
    if not telegram.configured:
        log.warning("BOOKS_TELEGRAM_BOT_TOKEN / BOOKS_TELEGRAM_CHAT_ID not set: not sending")
    if own_telegram is None:
        own_id = getattr(settings, "BOOKS_TELEGRAM_OWN_CHAT_ID", "")
        own_telegram = BooksTelegram(getattr(settings, "BOOKS_TELEGRAM_BOT_TOKEN", ""), own_id)
    own_on = own_telegram.configured
    log.info("own-book alerts routing: %s", "on (own group)" if own_on else
             "off (all alerts to the main group)")
    if own_on and not telegram.configured:
        log.warning("BOOKS_TELEGRAM_CHAT_ID not set but BOOKS_TELEGRAM_OWN_CHAT_ID is: "
                    "follow-book alerts and the main scorecard are not sent")
    warn_unknown_accounts(settings)
    if client is _NO_CLIENT:
        client = make_client()
    period = float(settings.PAPER_RUN_SECONDS)
    i = 0
    while runs is None or i < runs:
        i += 1
        start = _time.monotonic()
        try:
            run_once(clock(), settings, store, settings.CHANNELS_DB_PATH, telegram, client,
                     sleep=sleep, own_telegram=own_telegram)
        except sqlite3.OperationalError as e:
            # "database is locked" (the recorder writes books.db) or similar: next run retries
            log.warning("run skipped: sqlite %s", type(e).__name__)
        except Exception as e:      # noqa: BLE001 - log the type and place, never the text
            tb = e.__traceback__
            while tb is not None and tb.tb_next is not None:
                tb = tb.tb_next
            where = (f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}"
                     if tb is not None else "?")
            log.error("run failed: %s at %s", type(e).__name__, where)
        if runs is None or i < runs:
            sleep(max(1.0, period - (_time.monotonic() - start)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
