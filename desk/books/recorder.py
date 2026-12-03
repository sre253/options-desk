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
from desk.books.calendar import early_close, is_session
from desk.books.schwab import SchwabData, index_symbol, occ_schwab, option_root
from desk.books.settings import BooksSettings
from desk.books.store import BooksStore

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")

STEP = {"SPX": 5, "XSP": 1, "NDX": 25, "RUT": 5, "SPY": 1, "QQQ": 1, "IWM": 1}
INDEXES = {"SPX", "XSP", "NDX", "RUT"}
LADDER = 3
OPEN, CLOSE = time(9, 25), time(16, 20)
OUTSIDE_SLEEP_S = 60


def _close_time(day: date) -> time:
    return early_close(day) or time(16, 0)


def _at(day: date, t: time, plus_min: int = 0) -> datetime:
    return datetime.combine(day, t, ET) + timedelta(minutes=plus_min)


def in_quote_window(now: datetime) -> bool:
    local = now.astimezone(ET)
    day = local.date()
    if not is_session(day):
        return False
    end = _at(day, early_close(day), 20) if early_close(day) else _at(day, CLOSE)
    return _at(day, OPEN) <= local <= end


def settle_time(underlying: str, day: date) -> datetime:
    """ETF settles at the close; index PM close is 15 minutes later."""
    return _at(day, _close_time(day), 15 if underlying in INDEXES else 0)


def underlying_symbol(underlying: str) -> str:
    return index_symbol(underlying) if underlying in INDEXES else underlying


def _iso_dt(s: str) -> datetime:
    d = datetime.fromisoformat(s)
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d


class Recorder:
    def __init__(self, settings, store: BooksStore, channels_db: str, schwab, clock=None):
        self.s, self.store, self.channels_db, self.schwab = settings, store, channels_db, schwab
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.channels = [c for c in (settings.FOLLOW_CHANNEL, settings.RC_CHANNEL) if c]
        self.channels = list(dict.fromkeys(self.channels))

    def tick(self, now: datetime) -> None:
        for step in (self._read_alerts, self._poll):
            try:
                step(now)
            except Exception as e:  # the recorder must never stop
                log.error("recorder step %s failed: %s", step.__name__, type(e).__name__)
                try:
                    self.store.add_event(now, "alert_error", f"{step.__name__} {type(e).__name__}")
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
        for a in parse(text):
            if not isinstance(a, EntryAlert):
                continue
            expiry = resolve_expiry(a.expiry_rule, posted_at)
            root, _ = option_root(a.underlying, expiry)
            roots = [root, "SPXW"] if root == "SPX" else [root]  # 3rd Friday: AM and PM sets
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
        if not in_quote_window(now):
            return
        today = now.astimezone(ET).date()
        unders = self.store.active_underlyings(today)
        if not unders:
            return
        symbols = self.store.active_watch(today) + [underlying_symbol(u) for u in unders]
        got = self.schwab.quotes(symbols)
        if not got:
            self.store.add_event(now, "quote_gap", getattr(self.schwab, "last_error", None))
            return
        self.store.add_quotes(list(got.values()), "schwab")
        for u in unders:
            q = got.get(underlying_symbol(u))
            if (q is None or q.last is None or self.store.has_settlement(u, today)
                    or now.astimezone(ET) < settle_time(u, today)):
                continue
            if self.store.add_settlement(u, today, q.last, "pm_close"):
                self.store.add_event(now, "settlement", f"{u} {today} {q.last}")


def main(argv=None, settings=None, schwab=None, sleep=_time.sleep) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    s = settings or BooksSettings()
    if not (s.SCHWAB_APP_KEY and s.SCHWAB_APP_SECRET):
        print("SCHWAB_APP_KEY / SCHWAB_APP_SECRET are not set", file=sys.stderr)
        return 2
    if not Path(s.SCHWAB_TOKEN_PATH).exists():
        print("No Schwab token: run `python -m desk.books.schwab --login` first", file=sys.stderr)
        return 3
    rec = Recorder(s, BooksStore(s.BOOKS_DB_PATH), s.CHANNELS_DB_PATH,
                   schwab or SchwabData(s))
    while True:
        now = rec.clock()
        try:
            rec.tick(now)
        except Exception as e:
            log.error("tick failed: %s", type(e).__name__)
        sleep(s.QUOTE_POLL_SECONDS if in_quote_window(now) else OUTSIDE_SLEEP_S)


if __name__ == "__main__":
    sys.exit(main())
