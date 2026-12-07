"""Recorder: follows alert channels in channels.db (read-only), watches the contracts those alerts
name (legs plus a strike ladder), and records Schwab quotes and settlement values into books.db.
Never raises from tick(); never logs message text. No order endpoints, no desk.db."""
import logging
import sqlite3
import sys
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from desk.alerts_rc import EntryAlert, parse, resolve_expiry
from desk.books.calendar import early_close, is_session, next_session
from desk.books.schwab import (MAX_SYMBOLS, SUPPORTED_UNDERLYINGS, SchwabData, index_symbol, occ_schwab,
                               option_root)
from desk.books.settings import BooksSettings
from desk.books.store import BooksStore
from desk.books.watch_only import WATCH_ONLY_UNTIL, parse_single_options

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

STEP = {"SPX": 5, "XSP": 1, "NDX": 25, "RUT": 5, "SPY": 1, "QQQ": 1, "IWM": 1}
RECORDER_DB_TIMEOUT = 5.0     # s: the 3 s tick must not stall behind the paper runner
INDEXES = {"SPX", "XSP", "NDX", "RUT"}
LADDER = 3
EVENING = time(20, 0)       # R44: polling starts 20:00 ET the evening before a session day
AFTER_CLOSE_MIN = 60        # ... and runs to close + 60 min (17:00; early close 14:00)
OUTSIDE_SLEEP_S = 60
AUTH_FAIL_LIMIT = 5         # consecutive polls failing on auth (e.g. token invalidated by another login)
AUTH_ERRORS = {"AuthFailed", "NoToken"}
CHAIN = {            # underlying: (strike step, half-width in points, number of expiries)
    "SPX": (5, 150, 5),
    "XSP": (1, 20, 5),
    "SPY": (1, 20, 5),
}
BAR_SYMBOLS = ("$SPX", "$XSP", "SPY")     # daily bars for the own books
BARS_AFTER = time(16, 20)                 # refetch once per session day after this ET time
BARS_RETRY_S = 600                        # a failed fetch is retried after 10 minutes
CHAIN_FAST_S = 60    # chain poll interval 09:30 to close + 15 min (settlement time)
CHAIN_SLOW_S = 300   # chain poll interval at other times inside the quote window
OPEN = time(9, 30)


def _close_time(day: date) -> time:
    return early_close(day) or time(16, 0)


def _at(day: date, t: time, plus_min: int = 0) -> datetime:
    return datetime.combine(day, t, ET) + timedelta(minutes=plus_min)


def in_quote_window(now: datetime) -> bool:
    """R44: from 20:00 ET on the evening before a session day through 17:00 ET on that day
    (close + 60 min, so 14:00 on an early close; the last hour keeps settlement retries)."""
    local = now.astimezone(ET)
    day = local.date()
    if is_session(day) and local <= _at(day, _close_time(day), AFTER_CLOSE_MIN):
        return True
    return local.time() >= EVENING and is_session(day + timedelta(days=1))


def settle_time(underlying: str, day: date) -> datetime:
    """ETF settles at the close; index PM close is 15 minutes later."""
    return _at(day, _close_time(day), 15 if underlying in INDEXES else 0)


def underlying_symbol(underlying: str) -> str:
    return index_symbol(underlying) if underlying in INDEXES else underlying


def chain_symbols(underlying: str, spot: float, day: date) -> list[str]:
    """Near-the-money chain for our own books: strikes centre +- half-width, first N sessions."""
    step, half, n = CHAIN[underlying]
    centre = round(spot / step) * step
    strikes = [centre + k * step for k in range(-(half // step), half // step + 1)]
    strikes = [k for k in strikes if k > 0]
    expiries, d = [], day if is_session(day) else next_session(day)
    while len(expiries) < n:
        expiries.append(d)
        d = next_session(d)
    out = []
    for e in expiries:
        root, _ = option_root(underlying, e)
        for right in ("C", "P"):
            out.extend(occ_schwab(root, e, right, k) for k in strikes)
    return list(dict.fromkeys(out))


def _iso_dt(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d


class Recorder:
    def __init__(self, settings, store: BooksStore, channels_db: str, schwab, clock=None):
        self.s, self.store, self.channels_db, self.schwab = settings, store, channels_db, schwab
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.channels = [c for c in (settings.FOLLOW_CHANNEL, settings.RC_CHANNEL) if c]
        self.channels = list(dict.fromkeys(self.channels))
        self._gap_count, self._gap_logged = 0, None
        self.auth_failures = 0      # consecutive polls that failed on Schwab auth
        self._chain_next = None     # when the next chain cycle is due
        self._chain_queue = []      # chunks of the running cycle, one sent per tick
        self._chain_failed, self._chain_gap_logged = 0, None
        self._bars_due = {}         # symbol -> when its daily bars are next fetched

    def tick(self, now: datetime) -> None:
        for step in (self._read_alerts, self._poll):
            try:
                step(now)
            except Exception as e:  # the recorder must never stop
                log.error("recorder step %s failed: %s", step.__name__, type(e).__name__)
                try:
                    kind = "alert_error" if step == self._read_alerts else "poll_error"
                    self.store.add_event(now, kind, f"{step.__name__} {type(e).__name__}")
                except Exception:
                    pass

    # --- alerts -------------------------------------------------------------------------
    def _read_alerts(self, now: datetime) -> None:
        try:
            conn = sqlite3.connect(f"file:{self.channels_db}?mode=ro", uri=True)
        except sqlite3.Error as e:
            log.warning("channels db unavailable: %s", type(e).__name__)
            return
        try:
            for channel in self.channels:
                try:
                    rows = conn.execute(
                        "select id, kind, posted_at, text from channel_events"
                        " where channel=? and id>? order by id",
                        (channel, self.store.cursor(channel))).fetchall()
                except sqlite3.Error as e:
                    log.warning("channel_events unreadable: %s", type(e).__name__)
                    continue
                for eid, kind, posted_at, text in rows:
                    if kind in ("new", "edit"):
                        try:
                            self._watch_alert(channel, eid, _iso_dt(posted_at), text, now)
                        except Exception as e:
                            log.error("alert event %s failed: %s", eid, type(e).__name__)
                            self.store.add_event(now, "alert_error",
                                                 f"event {eid} {type(e).__name__}")
                    self.store.set_cursor(channel, eid)
        finally:
            conn.close()

    def _watch_alert(self, channel: str, eid: int, posted_at: datetime, text: str,
                     now: datetime) -> None:
        if channel == self.s.RC_CHANNEL and posted_at.astimezone(ET).date() <= WATCH_ONLY_UNTIL:
            for o in parse_single_options(text, posted_at):     # recorded only, never traded
                if self.store.add_watch(occ_schwab(o.ticker, o.expiry, o.right, o.strike), o.ticker,
                                        o.expiry, now, f"watch_only:{channel}:{eid}"):
                    self.store.add_event(now, "watch_only", f"event {eid} {o.ticker}")
        for a in parse(text):
            if not isinstance(a, EntryAlert):
                continue
            if a.underlying not in SUPPORTED_UNDERLYINGS:     # per entry: the rest still watched
                self.store.add_event(now, "unsupported_underlying", f"event {eid}")
                continue
            try:    # the books' rule clock (posted time); None or malformed: skip this entry
                expiry = resolve_expiry(a.expiry_rule, posted_at)
            except ValueError:
                self.store.add_event(now, "unresolvable", f"event {eid}")
                continue
            root, _ = option_root(a.underlying, expiry, am="am_settled" in a.flags)
            am_root, _ = option_root(a.underlying, expiry, am=True)
            roots = list(dict.fromkeys([root, am_root]))  # SPX monthly date: AM and PM sets
            step = STEP[a.underlying]
            reason = f"alert:{channel}:{eid}"
            for r in roots:
                for leg in (a.short, a.long):
                    for k in range(-LADDER, LADDER + 1):
                        strike = leg + k * step
                        if strike > 0:
                            self.store.add_watch(occ_schwab(r, expiry, a.right, strike),
                                                 a.underlying, expiry, now, reason)

    # --- quotes and settlements ---------------------------------------------------------
    def _poll(self, now: datetime) -> None:
        local = now.astimezone(ET)
        today = local.date()
        if in_quote_window(now):
            in_session = is_session(today) and local <= self._cutoff(today)
            day = today if in_session else next_session(today)    # evening: the next session
            unders = list(dict.fromkeys(self.store.active_underlyings(day) + list(CHAIN)))
            watch = self.store.active_watch(day)
            symbols = watch + [underlying_symbol(u) for u in unders]
            got = self.schwab.quotes(symbols)
            self._track_gap(now, got)
            if got:
                # ts stays the exchange quoteTime; this poll's time is the observation (R33)
                self.store.add_quotes(list(got.values()), "schwab", seen_at=now)
                if in_session:
                    self._settle(now, today, got)
            self._poll_chain(now, day, set(watch), got)
            self._poll_daily_bars(now)
        elif is_session(today):
            self._mark_missed(now, today)

    def _poll_chain(self, now: datetime, day: date, watched: set, got) -> None:
        """Near-the-money chains: a cycle starts every CHAIN_FAST_S/CHAIN_SLOW_S and sends at most
        one chunk per tick, so the 3 s loop never blocks on five GETs. Never loses the watch
        quotes (already stored), never touches the watch table or the auth-failure counter."""
        try:
            if not self._chain_queue and got and (self._chain_next is None
                                                  or now >= self._chain_next):
                self._start_chain_cycle(now, day, watched, got)
            if not self._chain_queue:
                return
            chunk = self._chain_queue.pop(0)
            quotes = self.schwab.quotes(chunk)
            err = getattr(self.schwab, "last_error", None)
        except Exception as e:
            log.error("chain poll failed: %s", type(e).__name__)
            quotes, err = None, type(e).__name__
        if quotes:
            try:
                self.store.add_quotes(list(quotes.values()), "schwab", seen_at=now)
            except Exception as e:
                log.error("chain store failed: %s", type(e).__name__)
            self._chain_failed = 0
            return
        self._chain_failed += 1
        if self._chain_gap_logged is None or now - self._chain_gap_logged >= timedelta(seconds=60):
            self.store.add_event(now, "chain_gap", f"{err} count={self._chain_failed}")
            self._chain_gap_logged = now

    def _poll_daily_bars(self, now: datetime) -> None:
        """Daily bars for the own books: on the first poll of a process, then once per session
        day after 16:20 ET; a failure is a daily_bars_gap and is retried after 10 minutes. Never
        raises, so it cannot block the quotes."""
        fetch = getattr(self.schwab, "daily_bars", None)
        if fetch is None:
            return
        for sym in BAR_SYMBOLS:
            due = self._bars_due.get(sym)
            if due is not None and now < due:
                continue
            try:
                bars = fetch(sym)
                err = getattr(self.schwab, "last_error", None)
                if bars is not None:
                    n = self.store.add_daily_bars(sym, bars)
                    self.store.add_event(now, "daily_bars", f"{sym} {n}")
                    self._bars_due[sym] = self._next_bars_due(now)
                    continue
            except Exception as e:
                log.error("daily bars failed: %s", type(e).__name__)
                err = type(e).__name__
            self._bars_due[sym] = now + timedelta(seconds=BARS_RETRY_S)
            try:
                self.store.add_event(now, "daily_bars_gap", f"{sym} {err}")
            except Exception:
                pass

    @staticmethod
    def _next_bars_due(now: datetime) -> datetime:
        """The next 16:20 ET on a session day strictly after now."""
        d = now.astimezone(ET).date()
        while True:
            t = _at(d, BARS_AFTER)
            if is_session(d) and t > now:
                return t
            d += timedelta(days=1)

    def _start_chain_cycle(self, now: datetime, day: date, watched: set, got: dict) -> None:
        local = now.astimezone(ET)
        today = local.date()
        fast = (is_session(today) and _at(today, OPEN) <= local <= settle_time("SPX", today))
        self._chain_next = now + timedelta(seconds=CHAIN_FAST_S if fast else CHAIN_SLOW_S)
        symbols, done = [], None
        for u in CHAIN:
            q = got.get(underlying_symbol(u))     # spot captured now, for the whole cycle
            if q is None or q.last is None:
                if done is None:
                    done = {e["detail"] for e in self.store.events("chain_no_spot")}
                if f"{u} {day}" not in done:
                    self.store.add_event(now, "chain_no_spot", f"{u} {day}")
                continue
            symbols += [x for x in chain_symbols(u, q.last, day) if x not in watched]
        symbols = list(dict.fromkeys(symbols))
        self._chain_queue = [symbols[i:i + MAX_SYMBOLS] for i in range(0, len(symbols), MAX_SYMBOLS)]

    def _settling(self, day: date) -> list[str]:
        return sorted(set(self.store.expiring_underlyings(day)) | set(CHAIN))

    def _cutoff(self, day: date) -> datetime:
        return _at(day, _close_time(day), AFTER_CLOSE_MIN)

    def _track_gap(self, now: datetime, got) -> None:
        err = getattr(self.schwab, "last_error", None)
        self.auth_failures = self.auth_failures + 1 if not got and err in AUTH_ERRORS else 0
        if got:
            if self._gap_count:
                self.store.add_event(now, "quote_ok", f"recovered after {self._gap_count} failed polls")
            self._gap_count, self._gap_logged = 0, None
            return
        self._gap_count += 1
        if self._gap_logged is None or now - self._gap_logged >= timedelta(seconds=60):
            err = getattr(self.schwab, "last_error", None)
            self.store.add_event(now, "quote_gap", f"{err} count={self._gap_count}")
            self._gap_logged = now

    def _settle(self, now: datetime, today: date, got: dict) -> None:
        local = now.astimezone(ET)
        for u in self._settling(today):
            q = got.get(underlying_symbol(u))
            if (q is None or q.last is None or self.store.has_settlement(u, today)
                    or local < settle_time(u, today)
                    or q.ts.astimezone(ET) < _at(today, _close_time(today))):
                continue  # a quote stamped before the official close is not a settlement
            kind = "pm_close" if u in INDEXES else "close"
            # ETF: the regular-session close when Schwab sends it, else the last trade
            value = q.close if kind == "close" and q.close is not None else q.last
            if self.store.add_settlement(u, today, value, kind):
                self.store.add_event(now, "settlement", f"{u} {today} {value}")

    def _pending(self, today: date) -> list[str]:
        return [u for u in self._settling(today)
                if not self.store.has_settlement(u, today)]

    def _mark_missed(self, now: datetime, today: date) -> None:
        done = {e["detail"] for e in self.store.events("settlement_missed")}
        for u in self._pending(today):
            if f"{u} {today}" not in done:
                self.store.add_event(now, "settlement_missed", f"{u} {today}")


def _lapsed(schwab, now: datetime) -> bool:
    if getattr(schwab, "last_error", None) == "RefreshExpired":
        return True
    f = getattr(schwab, "token_expires_at", None)
    exp = f() if f else None
    return exp is not None and exp < now


def main(argv=None, settings=None, schwab=None, sleep=_time.sleep, mono=_time.monotonic,
         clock=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    s = settings or BooksSettings()
    if not (s.SCHWAB_APP_KEY and s.SCHWAB_APP_SECRET):
        print("SCHWAB_APP_KEY / SCHWAB_APP_SECRET are not set", file=sys.stderr)
        return 2
    if not Path(s.SCHWAB_TOKEN_PATH).exists():
        print("No Schwab token: run `python -m desk.books.schwab --login` first", file=sys.stderr)
        return 3
    sc = schwab or SchwabData(s)
    rec = Recorder(s, BooksStore(s.BOOKS_DB_PATH, timeout=RECORDER_DB_TIMEOUT), s.CHANNELS_DB_PATH,
                   sc, clock)
    while True:
        started = mono()
        now = rec.clock()
        try:
            rec.tick(now)
        except Exception as e:
            log.error("tick failed: %s", type(e).__name__)
        try:
            if _lapsed(sc, now):
                print("Schwab login has lapsed: run `python -m desk.books.schwab --login`, then "
                      "`systemctl start options-desk-books`", file=sys.stderr)
                return 3
            if rec.auth_failures >= AUTH_FAIL_LIMIT:
                print(f"Schwab auth failed on {rec.auth_failures} consecutive polls (another "
                      "login may have invalidated the token): run `python -m desk.books.schwab "
                      "--login`, then `systemctl start options-desk-books`", file=sys.stderr)
                return 3
        except Exception as e:
            log.error("token check failed: %s", type(e).__name__)
        interval = s.QUOTE_POLL_SECONDS if in_quote_window(now) else OUTSIDE_SLEEP_S
        sleep(max(0.0, interval - (mono() - started)))


if __name__ == "__main__":
    sys.exit(main())
