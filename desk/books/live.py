"""The paper runner (spec 6.7, R55): every session, re-runs today's replay to "now" for every
book and sends the owner's private group a Telegram message per new decision, fill and exit.

    python -m desk.books.live

On session days (ET):
- 09:00-09:30: the pre-open note, once: $SPX and SPY last against the prior session's close
  (daily_bars), numbers only.
- 09:30 to the settlement time (close + 15 min): every PAPER_RUN_SECONDS, read pending
  screenshots (when ANTHROPIC_API_KEY is set and the SDK installed), replay t1, rc and the own
  books up to now, add each own-book order's legs to the recorder's watch table
  (reason own:<account>, 3 s quotes) and send one message per new event:
  - an own book's accepted entry, in the spec 6.7 format with a "Why" line;
  - fills, take profit / stop / time / event / channel exits and settlements for every book
    (one short line each); an own entry not filled by its deadline.
- 16:20 ET (13:20 on early closes): the final replay; data/reports/books-YYYY-MM-DD.md (beside
  books.db) and its CSVs; book_days upserted; then the scorecard (after every event message).

Every message's key goes into alerts_sent once Telegram accepts it: "{day}|{account}|{trade or
entry key}|{kind}" (kind decision / fill / exit / unfilled), "{day}|preopen",
"{day}|scorecard|{chunk}" and "{day}|scorecard". The key holds no price or time, so a re-run
with more data never re-sends an event (the replay is deterministic up to now). A failed send
stops the run's sending and is retried on the next run. At most MAX_PER_RUN messages a run
(Telegram's group limit is about 20 a minute); the rest go on the next.

Logs hold counts only: never message text, tokens or Telegram payloads.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from desk.books import scorecard
from desk.books.account import parse_occ_schwab
from desk.books.calendar import is_session
from desk.books.followers import _ceil_cent
from desk.books.governor import underlying
from desk.books.replay import close_time, prev_session, settlement_time
from desk.books.report import OWN, make_own_books, render, replay_sections, write_csvs
from desk.books.scorecard import _money
from desk.books.sim import ET, OPEN
from desk.books.store import BooksStore
from desk.books.telegram import BooksTelegram, split

log = logging.getLogger(__name__)

PREOPEN = time(9, 0)
FINAL_AFTER_CLOSE = timedelta(minutes=20)      # 16:20 ET, 13:20 on an early close
MAX_PER_RUN = 18
LABELS = ("t1", "rc", OWN)
EXIT_WORDS = {"take_profit": "take profit", "stop": "stop", "time_exit": "time exit",
              "event_exit": "event exit", "channel_exit": "channel exit", "settled": "settled"}
PREOPEN_SYMBOLS = ("$SPX", "SPY")
_OWN_BOOKS = {b.account_name: b for b in make_own_books()}


def final_time(day: date) -> datetime:
    return close_time(day) + FINAL_AFTER_CLOSE


# --- message text -------------------------------------------------------------------------
def _et(ts: datetime, day: date) -> str:
    t = ts.astimezone(ET)
    return f"{t:%H:%M} ET" if t.date() == day else f"{t:%m/%d %H:%M} ET"


def _pairs(legs) -> list[tuple]:
    """(right, short, long) per consecutive (sell, buy) leg pair."""
    out = []
    for i in range(0, len(legs) - 1, 2):
        a, b = legs[i], legs[i + 1]
        sell, buy = (a, b) if a[1] == "sell" else (b, a)
        _, _, right, short = parse_occ_schwab(sell[0])
        out.append((right, short, parse_occ_schwab(buy[0])[3]))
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


def entry_text(account: str, key: str, e: dict, day: date) -> str:
    """Spec 6.7's entry alert."""
    paper = "PAPER live-sized" if account.endswith("/1k") else "PAPER"
    qty = e["legs"][0][2] if e["legs"] else 1
    legs = " · ".join(f"SELL {s:g}{r} / BUY {l:g}{r}" for r, s, l in e["spreads"])
    te = e["time_exit"].astimezone(ET)
    return "\n".join([
        f"[{account}] {paper}  #{key}  {e['underlying']} {_structure(e['spreads'])}  "
        f"exp {e['expiry'].isoformat()}",
        f"{legs}   qty {qty}",
        f"Limit credit ${e['limit']:.2f} (fixed, no chasing; cancel {_et(e['deadline'], day)})",
        f"Max loss ${e['max_loss']:,.2f} · collateral ${e['collateral']:,.2f}",
        f"Take profit: buy back at ${e['take_profit']:.2f} · Stop: ${e['stop']:.2f} · "
        f"Time exit: {te:%m/%d %H:%M} ET",
        f"Why: {e['why']}" if e.get("why") else "Why: n/a",
    ])


def fill_text(account: str, t, day: date) -> str:
    s = (f"[{account}] filled {spread_text(t.legs, t.key)} @{t.entry:.2f}"
         + (f" (alert {t.alert_price:.2f})" if t.alert_price is not None else "")
         + f" {_et(t.opened_at, day)}")
    book = _OWN_BOOKS.get(account)
    if book is not None and t.legs:
        expiry = parse_occ_schwab(t.legs[0][0])[1]
        te = book.time_exit(expiry, t.opened_at).astimezone(ET)
        s += (f" · TP {_ceil_cent((1 - book.tp_keep) * t.entry):.2f} · stop "
              f"{book.stop_mult * t.entry:.2f} · time exit {te:%m/%d %H:%M} ET")
    return s


def exit_text(account: str, t, day: date) -> str:
    px = "" if t.exit is None else f" @{t.exit:.2f}"
    pnl = "" if t.pnl is None else f", net P&L {_money(t.pnl)}"
    return (f"[{account}] {EXIT_WORDS[t.reason]} {spread_text(t.legs, t.key)}{px} "
            f"{_et(t.closed_at, day)}{pnl}")


def events_of(day: date, account: str, res) -> list[tuple]:
    """(ts, dedupe key, text) of every alertable event in one account's result."""
    p = f"{day.isoformat()}|{account}|"
    out = []
    for key, e in res.entries.items():
        out.append((e["ts"], f"{p}{key}|decision", entry_text(account, key, e, day)))
    filled = {t.key for t in res.trades}
    for d in res.decisions:
        if d.key in res.entries and d.key not in filled and d.reasons == ("entry_unfilled",):
            out.append((d.ts, f"{p}{d.key}|unfilled",
                        f"[{account}] #{d.key} not filled by its deadline "
                        f"{_et(d.ts, day)}: cancelled"))
    for t in res.trades:
        out.append((t.opened_at, f"{p}{t.key}|fill", fill_text(account, t, day)))
        if t.closed_at is not None and t.reason in EXIT_WORDS:
            out.append((t.closed_at, f"{p}{t.key}|exit", exit_text(account, t, day)))
    return out


def day_rows(day: date, sections) -> list[dict]:
    """book_days rows: P&L = realised plus marked (open trades at their last mark)."""
    rows = []
    for _, _, res, _ in sections:
        for name, r in sorted(res.items()):
            pnls = [t.pnl for t in r.trades if t.pnl is not None]
            done = [t.pnl for t in r.trades if t.closed_at is not None and t.pnl is not None]
            rows.append(dict(account=name, day=day, pnl=round(sum(pnls), 2),
                             trades=len(r.trades), wins=sum(1 for x in done if x > 0),
                             losses=sum(1 for x in done if x < 0),
                             worst_loss=round(min([0.0] + pnls), 2), breach=int(r.day.breach)))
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


# --- one run ---------------------------------------------------------------------------------
def _send_all(items, store, telegram, now: datetime, budget: int) -> tuple[int, bool]:
    """Send (key, text) in order, marking each sent; stop at the first failure or the budget.
    (sent, all_done)."""
    n = 0
    for key, text in items:
        if n >= budget:
            return n, False
        if not telegram.send(text):
            return n, False
        store.mark_sent(key, now)
        n += 1
    return n, True


def _read_screens(store, channels_db: str, client, settings, now: datetime) -> None:
    from desk.books.screenshots import read_pending
    counts: dict = {}
    try:
        read_pending(store, channels_db, client, settings.SCREENSHOT_MODEL,
                     daily_max=settings.SCREENSHOT_DAILY_MAX, now=now, counts=counts)
    except sqlite3.OperationalError:
        raise
    except Exception as e:      # noqa: BLE001 - screenshots never stop the alerts
        log.warning("screenshots failed: %s", type(e).__name__)
        return
    if counts.get("sent") or counts.get("cached"):
        log.info("screenshots: %s", " ".join(f"{k}={v}" for k, v in sorted(counts.items())))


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
                             for sym, _, _ in e["legs"]]
    if not rows:
        return 0
    with store.conn:        # one short write transaction
        cur = store.conn.executemany(
            "insert or ignore into watch (symbol, underlying, expiry, added_at, reason)"
            " values (?, ?, ?, ?, ?)", rows)
    return cur.rowcount


def run_once(now: datetime, settings, store, channels_db: str, telegram, client) -> int:
    """One pass at `now` (aware); returns the number of messages sent."""
    et = now.astimezone(ET)
    day = et.date()
    if not is_session(day):
        return 0
    d = day.isoformat()
    open_ = datetime.combine(day, OPEN, ET)
    if et < datetime.combine(day, PREOPEN, ET):
        return 0
    if et < open_:
        key = f"{d}|preopen"
        if not telegram.configured or store.was_sent(key):
            return 0
        return _send_all([(key, preopen_text(store, day, now))], store, telegram, now, 1)[0]
    final = now >= final_time(day)
    if not final and now > settlement_time(day):
        return 0
    if final and (store.was_sent(f"{d}|scorecard")
                  or (not telegram.configured and store.was_sent(f"{d}|final"))):
        return 0

    t0 = _time.monotonic()
    if client is not None and not final:
        _read_screens(store, channels_db, client, settings, now)
    sections = replay_sections(store, channels_db, day, settings, LABELS,
                               until=None if final else now, reproduce=final)
    watched = 0 if final else _watch_own(store, sections, now, day)
    if final:
        out = Path(settings.BOOKS_DB_PATH).parent / "reports" / f"books-{d}.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        for _, _, res, _ in sections:
            write_csvs(res, out)
        out.write_text(render(day, sections))
        store.put_book_days(day_rows(day, sections))
        store.mark_sent(f"{d}|final", now)

    events = [ev + (name,) for _, _, res, _ in sections for name, r in res.items()
              for ev in events_of(day, name, r)]
    sent_keys = store.sent_keys(f"{d}|")
    pending = sorted((e for e in events if e[1] not in sent_keys), key=lambda e: (e[0], e[3], e[1]))
    n = 0
    if telegram.configured:
        n, done = _send_all([(k, text) for _, k, text, _ in pending], store, telegram, now,
                            MAX_PER_RUN)
        if final and done:
            chunks = split(scorecard.build(store, day))
            todo = [(f"{d}|scorecard|{i}", c) for i, c in enumerate(chunks)
                    if f"{d}|scorecard|{i}" not in sent_keys]
            m, all_sent = _send_all(todo, store, telegram, now, MAX_PER_RUN - n)
            n += m
            if all_sent:
                store.mark_sent(f"{d}|scorecard", now)
    log.info("run %s: events=%d pending=%d sent=%d watch+=%d final=%s took=%.1fs",
             et.strftime("%H:%M:%S"), len(events), len(pending), n, max(watched, 0), final,
             _time.monotonic() - t0)
    return n


# --- service -------------------------------------------------------------------------------
def make_client():
    """An Anthropic client for the screenshot reader, or None (logged) without a key or SDK."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        log.warning("ANTHROPIC_API_KEY not set: screenshots are not read")
        return None
    try:
        import anthropic
    except ImportError:
        log.warning("anthropic SDK not installed: screenshots are not read")
        return None
    return anthropic.Anthropic()


_NO_CLIENT = object()


def main(argv=None, settings=None, store=None, telegram=None, client=_NO_CLIENT,
         clock=lambda: datetime.now(timezone.utc), sleep=_time.sleep, runs: int | None = None,
         ) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if settings is None:
        from desk.books.settings import BooksSettings
        settings = BooksSettings()
    store = store or BooksStore(settings.BOOKS_DB_PATH)
    telegram = telegram or BooksTelegram(settings.BOOKS_TELEGRAM_BOT_TOKEN,
                                         settings.BOOKS_TELEGRAM_CHAT_ID)
    if not telegram.configured:
        log.warning("BOOKS_TELEGRAM_BOT_TOKEN / BOOKS_TELEGRAM_CHAT_ID not set: not sending")
    if client is _NO_CLIENT:
        client = make_client()
    period = float(settings.PAPER_RUN_SECONDS)
    i = 0
    while runs is None or i < runs:
        i += 1
        start = _time.monotonic()
        try:
            run_once(clock(), settings, store, settings.CHANNELS_DB_PATH, telegram, client)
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
