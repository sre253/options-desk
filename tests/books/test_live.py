"""The paper runner on synthetic dbs: fake clock, fake Telegram, no network."""
import logging
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from desk.books import live
from desk.books.live import run_once
from desk.books.model import DailyBar, Quote
from desk.books.store import BooksStore
from desk.channels import ChannelStore
from desk.books.sim import ET
from tests.books.test_followers import spread
from tests.books.test_own_rc_fade import (BARS, CLOSE, OPEN, SPX_BARS, UP_TURN, chain, spx_chain,
                                          spx_path, xsp_path)

DAY = date(2026, 12, 4)
T1, RC = "T1test", "RCtest"
ENTRY = "Sell SPX 7410C n Buy 7430C n collect $730 for today"


def at(h, m, s=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=ET)


class FakeTelegram:
    def __init__(self, configured=True):
        self.configured = configured
        self.sent: list[str] = []
        self.fail = 0           # fail (retryably) this many next sends
        self.refuse = set()     # texts refused permanently (a 4xx)
        self.refuse_all = None  # "permanent" or "fault": every message
        self.calls = 0
        self.last_code = None
        self.photos: list[bytes] = []

    def deliver_photo(self, png, caption=""):
        self.calls += 1
        if self.fail:
            self.fail -= 1
            return "retry"
        if self.refuse_all:
            return self.refuse_all
        self.photos.append(png)
        return "ok"

    def deliver(self, text):
        self.calls += 1
        if self.fail:
            self.fail -= 1
            return "retry"
        if self.refuse_all:
            self.last_code = 403 if self.refuse_all == "fault" else 400
            return self.refuse_all
        if text in self.refuse:
            return "permanent"
        self.sent.append(text)
        return "ok"

    def send(self, text):
        return self.deliver(text) == "ok"


def write_token(path, expires: datetime | None):
    """A Schwab token file whose refresh token expires at `expires` (None: no file)."""
    import json
    if expires is not None:
        path.write_text(json.dumps({"refresh_expires_at": expires.timestamp()}))


def settings(tmp_path):
    # the login reminder reads the token file: a far-off expiry keeps it silent by default
    write_token(tmp_path / "schwab_token.json", datetime(2030, 1, 1, tzinfo=timezone.utc))
    return SimpleNamespace(SCHWAB_TOKEN_PATH=str(tmp_path / "schwab_token.json"),
                           FOLLOW_CHANNEL=T1, RC_CHANNEL=RC, BOOKS_DB_PATH=str(tmp_path / "books.db"),
                           CHANNELS_DB_PATH=str(tmp_path / "channels.db"),
                           SCREENSHOT_MODEL="m", SCREENSHOT_DAILY_MAX=10, PAPER_RUN_SECONDS=60,
                           PAPER_ALERT_ACCOUNTS=live.DEFAULT_ALERT_ACCOUNTS)


@pytest.fixture
def desk(tmp_path):
    """A T1 alert at 10:00 (SPX 7410/7430C, quotes 10:00-10:02, settles 7401), an XSP up-turn
    that rc_fade/1k fades at 10:25 and an SPX up-turn (7500 -> 7521 -> 7517) that rc_fade/10k
    fades with 7520/7530C (chains live all day)."""
    cfg = settings(tmp_path)
    cs = ChannelStore(cfg.CHANNELS_DB_PATH)
    t = at(10, 0).astimezone(timezone.utc)
    cs.save_event(T1, 1, "new", t, ENTRY, read_at=t.isoformat())
    cs.conn.close()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    store.add_quotes(spread(7410, 7430, at(10, 0), at(10, 2), 7.30, 7.40), "schwab")
    store.add_quotes(xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE), "schwab")
    store.add_daily_bars("$XSP", BARS)
    spx_up = [(t, p * 10 + 100) for t, p in UP_TURN]
    store.add_quotes(spx_path(spx_up) + spx_chain(DAY, OPEN, CLOSE, shift=100), "schwab")
    store.add_daily_bars("$SPX", SPX_BARS)
    store.add_settlement("SPX", DAY, 7401.0, "pm")
    store.add_settlement("XSP", DAY, 740.0, "pm")
    yield cfg, store
    store.conn.close()


def go(cfg, store, tg, t, sleep=lambda s: None):
    return run_once(t, cfg, store, cfg.CHANNELS_DB_PATH, tg, None, sleep=sleep)


def test_two_runs_with_unchanged_data_send_no_duplicates(desk):
    cfg, store = desk
    tg = FakeTelegram()
    n = go(cfg, store, tg, at(10, 30))
    assert n == len(tg.sent) > 0
    assert go(cfg, store, tg, at(10, 30)) == 0
    assert go(cfg, store, tg, at(10, 31)) == 0
    text = "\n".join(tg.sent)
    # follower fill: one short line (only the listed t1_follow/10k)
    assert "[t1_follow/10k] filled SPX 7410/7430C at 7.30 (posted 7.30) 10:00 ET" in tg.sent
    assert "[t1_follow/unlimited]" not in text and "[t1_follow/1k]" not in text
    # rc_fade/1k's entry decision in the 6.7 format, with a Why line
    [entry] = [m for m in tg.sent if m.startswith("[rc_fade/1k] PAPER live-sized")]
    lines = entry.splitlines()
    assert lines[0] == ("[rc_fade/1k] PAPER live-sized  #rc_fade:20261204:0  XSP bear call  "
                        "exp 2026-12-04")
    assert lines[1] == "SELL 742C / BUY 743C   qty 1"
    assert lines[2].startswith("Limit credit $0.25")
    assert lines[3].startswith("Max loss $") and "collateral $75.00" in lines[3]
    assert lines[4] == ("Take profit: buy back at $0.15 · Stop: $0.50 · "
                        "Time exit: 12/04 11:25 ET")
    assert lines[5].startswith("Why: up move 2.10 from open 740.00 = 0.26x ATR 8.00")
    assert "retraced 0.40 = 0.05x ATR" in lines[5] and "short 742C >= spot" in lines[5]
    assert any(m.startswith("[rc_fade/1k] filled XSP 742/743C @0.25 10:25 ET · TP 0.15")
               for m in tg.sent)
    # unlisted accounts send nothing in real time
    for acct in ("rc_fade/10k", "rc_fade_tp30/1k", "rc_fade_hold/1k", "t1_disciplined/10k"):
        assert f"[{acct}]" not in text
    # own legs are watched with reason own:<account>, listed or not (the first account to
    # name a symbol keeps it: watch is keyed by symbol)
    rows = store.conn.execute("select symbol, reason from watch").fetchall()
    assert {r["reason"] for r in rows} == {"own:rc_fade/10k", "own:rc_fade/1k"}
    assert sorted(r["symbol"][12:] for r in rows) == [
        "C00742000", "C00743000", "C07520000", "C07530000"]    # XSP 742/743C, SPXW 7520/7530C
    keys = store.sent_keys("2026-12-04|")
    assert any(k.startswith("2026-12-04|rc_fade/1k|rc_fade:20261204:0|decision|") for k in keys)
    assert len(keys) == n


def test_replay_stops_15_s_before_now(desk, monkeypatch):
    cfg, store = desk
    seen = []
    real = live.replay_sections
    monkeypatch.setattr(live, "replay_sections",
                        lambda *a, **k: seen.append(k["until"]) or real(*a, **k))
    go(cfg, store, FakeTelegram(), at(10, 25, 10))
    assert seen == [at(10, 24, 55)]


def test_sends_are_spaced(desk):
    cfg, store = desk
    sleeps = []
    n = go(cfg, store, FakeTelegram(), at(10, 30), sleep=sleeps.append)
    assert n >= 3 and len(sleeps) == n - 1 and all(s >= 1.1 for s in sleeps)


def test_exits_are_sent_later_once(desk):
    cfg, store = desk
    tg = FakeTelegram()
    go(cfg, store, tg, at(10, 30))
    before = len(tg.sent)
    go(cfg, store, tg, at(11, 30))
    new = tg.sent[before:]
    assert new == ["[rc_fade/1k] time exit XSP 742/743C @0.35 11:25 ET, net P&L -$12.60"]
    assert go(cfg, store, tg, at(11, 31)) == 0


def test_a_failed_send_is_retried_and_not_marked(desk):
    cfg, store = desk
    tg = FakeTelegram()
    tg.fail = 1
    assert go(cfg, store, tg, at(10, 30)) == 0       # the first send fails: stop the run
    assert store.sent_keys("2026-12-04|") == set()
    n = go(cfg, store, tg, at(10, 31))
    assert n > 0 and len(tg.sent) == n and len(store.sent_keys("2026-12-04|")) == n


def test_a_permanent_refusal_is_marked_failed_and_does_not_block(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse = {"[t1_follow/10k] filled SPX 7410/7430C at 7.30 (posted 7.30) 10:00 ET"}
    n = go(cfg, store, tg, at(10, 30))
    assert n > 0 and not any(m.startswith("[t1_follow/10k] filled") for m in tg.sent)
    assert "[t1_follow/10k] entry SPX 7410/7430C working at 7.30 10:00 ET" in tg.sent
    failed = store.conn.execute("select key from alerts_sent where status='failed'").fetchall()
    assert len(failed) == 1 and "|t1_follow/10k|" in failed[0][0]
    assert "refused a message permanently" in caplog.text
    calls = tg.calls
    assert go(cfg, store, tg, at(10, 31)) == 0 and tg.calls == calls     # never retried


def test_unconfigured_telegram_sends_nothing_but_still_watches(desk):
    cfg, store = desk
    tg = FakeTelegram(configured=False)
    assert go(cfg, store, tg, at(10, 30)) == 0
    assert tg.sent == [] and store.sent_keys("2026-12-04|") == set()
    assert store.conn.execute("select count(*) from watch where reason like 'own:%'"
                              ).fetchone()[0] > 0


def test_final_report_and_scorecard_once(desk, tmp_path):
    cfg, store = desk
    tg = FakeTelegram()
    go(cfg, store, tg, at(16, 10))
    assert not any("scorecard" in m for m in tg.sent)
    assert go(cfg, store, tg, at(16, 17)) == 0           # between settlement and 16:20
    t0 = _time.perf_counter()
    go(cfg, store, tg, at(16, 20))
    print(f"final run_once took {_time.perf_counter() - t0:.2f}s")
    cards = [m for m in tg.sent if m.startswith("📊 Books · Fri Dec 4")]
    assert len(cards) == 1
    assert "[t1_follow/10k] settled SPX 7410/7430C" in "\n".join(tg.sent)  # before the card
    assert tg.sent.index(cards[0]) == len(tg.sent) - 1
    report = tmp_path / "reports" / "books-2026-12-04.md"
    assert report.exists() and "reproducible: yes" in report.read_text()
    assert (tmp_path / "reports" / "books-2026-12-04-rc_fade-10k-trades.csv").exists()
    days = {r["account"]: r for r in store.book_days(DAY)}
    assert days["t1_follow/10k"]["trades"] == 1 and days["rc_fade/10k"]["trades"] == 1
    assert days["t1_follow/10k"]["realised"] == days["t1_follow/10k"]["pnl"]
    # an unlisted account sent nothing in real time but is in the scorecard
    assert not any(m.startswith("[rc_fade/10k]") for m in tg.sent)
    assert "rc_fade  " in cards[0] and "t1_follow  " in cards[0]
    assert go(cfg, store, tg, at(16, 21)) == 0
    assert go(cfg, store, tg, at(18, 0)) == 0


def test_final_is_computed_once_and_retries_send_the_saved_text(desk, monkeypatch, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.fail = 10 ** 6           # Telegram down
    calls = []
    real = live.replay_sections
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: calls.append(1) or real(*a, **k))
    for m in range(20, 30):
        assert go(cfg, store, tg, at(16, m)) == 0
    assert len(calls) == 1 and store.was_sent("2026-12-04|final")
    tg.fail = 0
    n = go(cfg, store, tg, at(17, 0))
    assert len(calls) == 1 and n == len(tg.sent) + len(tg.photos) and len(tg.photos) == 1
    assert tg.sent[-1].startswith("📊 Books · Fri Dec 4")
    assert go(cfg, store, tg, at(17, 1)) == 0


def test_final_retries_stop_at_2359_with_one_log_line(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.fail = 10 ** 6
    go(cfg, store, tg, at(16, 20))
    with caplog.at_level(logging.WARNING):
        assert go(cfg, store, tg, at(23, 59)) == 0
        assert go(cfg, store, tg, at(23, 59, 30)) == 0
    tg.fail = 0
    assert go(cfg, store, tg, at(23, 59, 40)) == 0 and tg.sent == []
    assert caplog.text.count("scorecard 2026-12-04 not delivered") == 1


def test_early_close_scorecard_at_1320(tmp_path):
    cfg = settings(tmp_path)
    ChannelStore(cfg.CHANNELS_DB_PATH).conn.close()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    xmas = date(2026, 12, 24)
    assert go(cfg, store, tg, at(13, 19, day=xmas)) == 0
    assert go(cfg, store, tg, at(13, 20, day=xmas)) == 2          # scorecard + picture
    assert tg.sent[0].startswith("📊 Books · Thu Dec 24")
    assert (tmp_path / "reports" / "books-2026-12-24.md").exists()
    assert go(cfg, store, tg, at(16, 20, day=xmas)) == 0


def test_preopen_note_once_spy_only(tmp_path):
    cfg = settings(tmp_path)
    ChannelStore(cfg.CHANNELS_DB_PATH).conn.close()     # the pre-market live pass reads it
    store = BooksStore(cfg.BOOKS_DB_PATH)
    prev = date(2026, 12, 3)
    store.add_daily_bars("$SPX", [DailyBar(prev, 6800, 6860, 6790, 6840.0)])
    store.add_daily_bars("SPY", [DailyBar(prev, 680, 686, 679, 683.0)])
    store.add_quotes([Quote("$SPX", at(8, 59), 6850.5, 6850.5, last=6850.5),
                      Quote("SPY", at(8, 59), 684.0, 684.2)], "schwab")
    tg = FakeTelegram()
    assert go(cfg, store, tg, at(8, 59)) == 0
    assert go(cfg, store, tg, at(9, 0)) == 1
    assert go(cfg, store, tg, at(9, 1)) == 0
    assert tg.sent == ["options-desk books pre-open 2026-12-04\n"
                       "SPY 684.10 (as of 08:59 ET) vs prior close 683.00 (2026-12-03): "
                       "+1.10 (+0.16%)"]


# --- synthetic results: corrections, cap ordering, overflow ------------------------------
def _result(account, trades=(), entries=None):
    from desk.books.account import DayRecord
    from desk.books.replay import BookResult
    return BookResult(account, list(trades), [], [], DayRecord(DAY, 1000.0, 0, 0.0, 0.0, False),
                      entries=entries or {})


def _entry(short, ts):
    from desk.books.schwab import occ_schwab
    legs = ((occ_schwab("XSP", DAY, "C", short), "sell", 1),
            (occ_schwab("XSP", DAY, "C", short + 1), "buy", 1))
    return dict(ts=ts, underlying="XSP", expiry=DAY, spreads=(("C", short, short + 1),),
                legs=legs, limit=0.25, deadline=ts + timedelta(minutes=10), max_loss=77.6,
                collateral=75.0, take_profit=0.15, stop=0.5, time_exit=ts + timedelta(hours=1),
                why="synthetic")


def _fill(key, short, ts, right="C"):
    from desk.books.replay import TradeRecord
    from desk.books.schwab import occ_schwab
    legs = ((occ_schwab("SPXW", DAY, right, short), "sell", 1),
            (occ_schwab("SPXW", DAY, right, short + 20), "buy", 1))
    return TradeRecord(key, ts, 5.0, None, 5.0, "open", 0.0, False, None, legs)


def _sections(monkeypatch, holder):
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: holder["sections"])


def test_a_changed_decision_sends_one_correction(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    holder = {}
    _sections(monkeypatch, holder)
    key = "rc_fade:20261204:0"
    holder["sections"] = [("own", [], {"rc_fade/1k": _result(
        "rc_fade/1k", entries={key: _entry(742.0, at(10, 25))})}, None)]
    assert go(cfg, store, tg, at(10, 30)) == 1
    assert go(cfg, store, tg, at(10, 31)) == 0          # unchanged: nothing
    holder["sections"] = [("own", [], {"rc_fade/1k": _result(
        "rc_fade/1k", entries={key: _entry(743.0, at(10, 25))})}, None)]
    assert go(cfg, store, tg, at(10, 32)) == 1
    assert tg.sent[-1] == ("[rc_fade/1k] correction: entry #rc_fade:20261204:0 XSP bear call "
                           "exp 2026-12-04: SELL 743C / BUY 744C limit $0.25")
    assert go(cfg, store, tg, at(10, 33)) == 0          # the correction is marked
    assert len(tg.sent) == 2


def test_cap_sends_the_oldest_first_and_carries_the_overflow(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    holder = {}
    _sections(monkeypatch, holder)
    # 25 fills, listed in reverse time order, plus an unlisted account's fills
    trades = [_fill(f"T1:{i}:{i}:0", 7000 + i, at(10, 0) + timedelta(seconds=i))
              for i in reversed(range(25))]
    holder["sections"] = [("t1", [], {"t1_follow/10k": _result("t1_follow/10k", trades),
                                      "t1_follow/1k": _result("t1_follow/1k", trades)}, None)]
    assert go(cfg, store, tg, at(10, 30)) == live.MAX_PER_RUN
    assert tg.sent == [f"[t1_follow/10k] filled SPX {7000 + i}/{7020 + i}C at 5.00 10:00 ET"
                       for i in range(live.MAX_PER_RUN)]
    assert go(cfg, store, tg, at(10, 31)) == 25 - live.MAX_PER_RUN
    assert tg.sent[live.MAX_PER_RUN:] == [
        f"[t1_follow/10k] filled SPX {7000 + i}/{7020 + i}C at 5.00 10:00 ET"
        for i in range(live.MAX_PER_RUN, 25)]
    assert go(cfg, store, tg, at(10, 32)) == 0


@pytest.mark.parametrize("day", [date(2026, 12, 5), date(2026, 12, 25)])
def test_nothing_runs_on_a_weekend_or_holiday(tmp_path, day, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    called = []
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: called.append(1) or [])
    tg = FakeTelegram()
    for h, m in ((9, 0), (10, 0), (16, 20)):
        assert go(cfg, store, tg, at(h, m, day=day)) == 0
    assert tg.sent == [] and called == []


def test_screenshots_read_after_the_sends_at_most_10(desk, monkeypatch):
    cfg, store = desk
    import desk.books.screenshots as shots
    calls = []
    tg = FakeTelegram()
    monkeypatch.setattr(shots, "read_pending",
                        lambda *a, **k: calls.append((k, len(tg.sent))) or 1)
    run_once(at(10, 30), cfg, store, cfg.CHANNELS_DB_PATH, tg, None, sleep=lambda s: None)
    assert calls == []
    store.conn.execute("delete from alerts_sent")
    store.conn.commit()
    tg.sent.clear()
    run_once(at(10, 31), cfg, store, cfg.CHANNELS_DB_PATH, tg, object(), sleep=lambda s: None)
    assert len(calls) == 10                          # at most 10 reads, one call each
    assert all(kw["limit"] == 1 and kw["daily_max"] == 10 for kw, _ in calls)
    assert all(n == len(tg.sent) > 0 for _, n in calls)  # every alert went before the reads


def test_make_client_has_a_short_timeout(monkeypatch):
    import sys
    import types
    got = {}
    fake = types.SimpleNamespace(Anthropic=lambda **kw: got.update(kw) or "client")
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert live.make_client() == "client" and got == {"timeout": 60, "max_retries": 1}


def test_make_client_without_key_is_none(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert live.make_client() is None


def test_an_exception_in_a_run_is_logged_and_the_loop_continues(tmp_path, monkeypatch, caplog):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    calls = []

    def boom(now, *a, **k):
        calls.append(now)
        if len(calls) == 1:
            raise ValueError("secret alert text")
        if len(calls) == 2:
            import sqlite3
            raise sqlite3.OperationalError("database is locked")
        return 0
    monkeypatch.setattr(live, "run_once", boom)
    sleeps = []
    clock = iter(at(10, i) for i in range(10))
    with caplog.at_level(logging.INFO):
        assert live.main(settings=cfg, store=store, telegram=FakeTelegram(), client=None,
                         clock=lambda: next(clock), sleep=sleeps.append, runs=3) == 0
    assert len(calls) == 3 and len(sleeps) == 2
    assert "run failed: ValueError" in caplog.text and "run skipped" in caplog.text
    assert "secret alert text" not in caplog.text


def test_main_exits_2_on_a_missing_db_or_bad_settings(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    assert live.main(settings=cfg, telegram=FakeTelegram(), client=None, runs=1) == 2
    assert not (tmp_path / "books.db").exists()         # no new empty db
    import desk.books.settings as bs

    def bad():
        raise ValueError("bad")
    monkeypatch.setattr(bs, "BooksSettings", bad)
    assert live.main(runs=1) == 2


def test_paper_service_unit():
    from pathlib import Path
    root = Path(__file__).parents[2] / "deploy"
    unit = (root / "options-desk-paper.service").read_text().splitlines()
    for line in ("NoNewPrivileges=yes", "ProtectSystem=strict",
                 "ReadWritePaths=/opt/options-desk/data", "ProtectHome=yes", "PrivateTmp=yes",
                 "EnvironmentFile=/opt/options-desk/.env", "User=optionsdesk", "Nice=10",
                 "MemoryMax=300M", "Restart=on-failure", "RestartPreventExitStatus=2",
                 "ExecStart=/opt/options-desk/venv/bin/python -m desk.books.live"):
        assert line in unit, line


def test_books_telegram_settings_never_fall_back(monkeypatch):
    from desk.books.settings import BooksSettings
    for k in ("BOOKS_TELEGRAM_BOT_TOKEN", "BOOKS_TELEGRAM_CHAT_ID", "PAPER_RUN_SECONDS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "v02-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "v02-chat")
    s = BooksSettings(_env_file=None)
    assert s.BOOKS_TELEGRAM_BOT_TOKEN == "" and s.BOOKS_TELEGRAM_CHAT_ID == ""
    assert s.PAPER_RUN_SECONDS == 60
    assert s.PAPER_ALERT_ACCOUNTS == "rc_fade/1k,premium/1k,t1_follow/10k,rc_follow/10k"



# --- channel faults (round 2) ------------------------------------------------------------
def _errors(caplog):
    return [r for r in caplog.records if r.levelno == logging.ERROR]


def test_a_403_on_the_first_message_marks_nothing_and_logs_one_error(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse_all = "fault"
    with caplog.at_level(logging.WARNING):
        assert go(cfg, store, tg, at(10, 30)) == 0
        assert go(cfg, store, tg, at(10, 31)) == 0
    assert tg.calls == 2                                 # one attempt a run, then stop
    assert store.sent_keys("2026-12-04|") == set()       # nothing marked, backlog kept
    [err] = _errors(caplog)
    assert "BOOKS_TELEGRAM_CHAT_ID" in err.getMessage() and "member" in err.getMessage()
    assert "filled" not in caplog.text and "PAPER" not in caplog.text
    tg.refuse_all = None
    n = go(cfg, store, tg, at(10, 32))
    assert n > 0 and any(m.startswith("[t1_follow/10k] filled") for m in tg.sent)


def test_two_permanent_refusals_in_a_row_are_a_channel_fault(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse_all = "permanent"
    with caplog.at_level(logging.WARNING):
        assert go(cfg, store, tg, at(10, 30)) == 0
    assert tg.calls == 2 and store.sent_keys("2026-12-04|") == set()
    assert len(_errors(caplog)) == 1


def test_an_isolated_permanent_refusal_is_still_marked_failed(desk):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse = {"[t1_follow/10k] filled SPX 7410/7430C at 7.30 (posted 7.30) 10:00 ET"}
    assert go(cfg, store, tg, at(10, 30)) > 0
    assert len(store.sent_keys("2026-12-04|", statuses=("failed",))) == 1


def test_a_fault_during_the_final_step_leaves_the_scorecard_undelivered(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse_all = "fault"
    with caplog.at_level(logging.WARNING):
        for t in (at(16, 20), at(16, 21), at(23, 59)):
            assert go(cfg, store, tg, t) == 0
    assert not store.was_sent("2026-12-04|scorecard")
    assert store.sent_keys("2026-12-04|", statuses=("failed",)) == set()
    assert caplog.text.count("scorecard 2026-12-04 not delivered") == 1
    assert len(_errors(caplog)) == 1


def test_a_failed_outbox_row_means_the_scorecard_was_not_delivered(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    tg.refuse = {"[t1_follow/10k] settled SPX 7410/7430C @0.00 16:15 ET, net P&L +$727.50"}
    go(cfg, store, tg, at(16, 10))
    go(cfg, store, tg, at(16, 20))
    assert any(m.startswith("📊 Books") for m in tg.sent)
    assert not store.was_sent("2026-12-04|scorecard")
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, at(23, 59))
    assert "scorecard 2026-12-04 not delivered: 1 final messages unsent" in caplog.text


def test_screenshot_reads_stop_after_90_s_of_the_run(desk, monkeypatch):
    cfg, store = desk
    import desk.books.screenshots as shots
    clock = {"t": 1000.0}
    monkeypatch.setattr(live._time, "monotonic", lambda: clock["t"])
    calls = []

    def read(*a, **k):
        calls.append(k["limit"])
        k["counts"]["sent"] = 1
        clock["t"] += 40.0          # each read takes 40 s
        return 1
    monkeypatch.setattr(shots, "read_pending", read)
    run_once(at(10, 30), cfg, store, cfg.CHANNELS_DB_PATH, FakeTelegram(), object(),
             sleep=lambda s: None)
    assert calls == [1, 1, 1]       # starts at 0, 40, 80 s; none at 120 s


def test_unknown_alert_account_names_warn_at_startup(tmp_path, caplog):
    cfg = settings(tmp_path)
    cfg.PAPER_ALERT_ACCOUNTS = "rc_fade/1k,rc-fade/1k,t1_follow/10k"
    BooksStore(cfg.BOOKS_DB_PATH).conn.close()
    with caplog.at_level(logging.WARNING):
        assert live.main(settings=cfg, telegram=FakeTelegram(), client=None, runs=1,
                         clock=lambda: at(12, 0, day=date(2026, 12, 5))) == 0
    assert caplog.text.count("matches no account") == 1 and "'rc-fade/1k'" in caplog.text


def test_first_run_of_a_session_day_warns_when_the_previous_day_has_no_book_days(tmp_path, caplog):
    cfg = settings(tmp_path)
    ChannelStore(cfg.CHANNELS_DB_PATH).conn.close()     # the pre-market live pass reads it
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, at(8, 0))
        go(cfg, store, tg, at(8, 1))
    assert caplog.text.count("no book_days rows for 2026-12-03") == 1
    caplog.clear()
    store.put_book_days([dict(account="t1_follow/10k", day=DAY, pnl=0.0, trades=0, wins=0,
                              losses=0, worst_loss=0.0, breach=0)])
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, at(8, 0, day=date(2026, 12, 7)))       # Monday: prev is Fri 12-04
    assert "no book_days rows" not in caplog.text


# --- overnight live passes -----------------------------------------------------------------
THU = date(2026, 12, 3)
OVERNIGHT_ENTRY = "Sell SPX 7410C n Buy 7430C n collect $730 for tomorrow"


def overnight_desk(tmp_path, read=at(21, 35, day=THU)):
    """A T1 alert read Thursday 21:35 (before Friday's session) with live leg quotes."""
    cfg = settings(tmp_path)
    cs = ChannelStore(cfg.CHANNELS_DB_PATH)
    t = read.astimezone(timezone.utc)
    cs.save_event(T1, 1, "new", t, ENTRY, read_at=t.isoformat())
    cs.conn.close()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    store.add_quotes(spread(7410, 7430, read, read + timedelta(minutes=10), 7.30, 7.40), "schwab")
    return cfg, store


def test_an_overnight_entry_is_sent_at_that_run_and_not_again_at_the_open(tmp_path, caplog):
    cfg, store = overnight_desk(tmp_path)
    tg = FakeTelegram()
    with caplog.at_level(logging.INFO):
        n = go(cfg, store, tg, at(21, 40, day=THU))
    assert n >= 1 and "[t1_follow/10k] filled SPX 7410/7430C at 7.30 (posted 7.30) 12/03 21:35 ET" \
        in "\n".join(tg.sent)
    keys = store.sent_keys("2026-12-04|")
    # Thursday's scorecard, then Friday's overnight entry decision and its fill
    assert len(keys) == 2 and n == 4                # + the scorecard picture
    assert "[t1_follow/10k] entry SPX 7410/7430C working at 7.30 12/03 21:35 ET" in tg.sent
    assert any("overnight=True day=2026-12-04" in r.getMessage() for r in caplog.records)
    sent = list(tg.sent)
    assert go(cfg, store, tg, at(21, 41, day=THU)) == 0
    go(cfg, store, tg, at(9, 31))
    assert not any("12/03 21:35" in m for m in tg.sent[len(sent):])
    assert tg.sent[:len(sent)] == sent


def test_thursday_outbox_goes_first_then_overnight_items_within_the_cap(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    thu_items = [(f"2026-12-03|x|{i}", f"thu {i}") for i in range(12)]
    store.put_outbox(THU, thu_items)
    store.mark_sent("2026-12-03|final", at(16, 20, day=THU))
    trades = [_fill(f"T1:{i}:{i}:0", 7000 + i, at(21, 35, day=THU) + timedelta(seconds=i))
              for i in range(10)]
    seen = []
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: seen.append(a[2]) or [
        ("t1", [], {"t1_follow/10k": _result("t1_follow/10k", trades)}, None)])
    n = go(cfg, store, tg, at(20, 30, day=THU))
    assert n == live.MAX_PER_RUN == len(tg.sent) and seen == [DAY]
    assert tg.sent[:12] == [t for _, t in thu_items]
    assert all("filled SPX" in m for m in tg.sent[12:])
    n2 = go(cfg, store, tg, at(20, 31, day=THU))
    assert n2 == 12 + 10 - live.MAX_PER_RUN == 4
    assert go(cfg, store, tg, at(20, 32, day=THU)) == 0


@pytest.mark.parametrize("when,expect", [
    (at(21, 0, day=date(2026, 12, 4)), None),               # Friday evening: Saturday no session
    (at(21, 0, day=date(2026, 12, 5)), None),               # Saturday evening
    (at(20, 20, day=date(2026, 12, 6)), date(2026, 12, 7)),  # Sunday: Monday
    (at(20, 10, day=date(2026, 12, 6)), None),
    (at(20, 15, day=date(2026, 12, 6)), date(2026, 12, 7)),
    (at(21, 0, day=date(2026, 12, 24)), None),              # evening before Christmas
    (at(21, 0, day=date(2026, 12, 3)), date(2026, 12, 4)),
    (at(19, 0, day=date(2026, 12, 3)), None),
])
def test_overnight_pass_days(when, expect):
    got = live.trading_day(when)
    assert (got[0] if got else None) == expect and (got is None or got[1] is True)


def test_sunday_evening_runs_a_pass_for_monday_and_none_before_2015(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    days = []
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: days.append(a[2]) or [])
    sun = date(2026, 12, 6)
    go(cfg, store, FakeTelegram(), at(20, 10, day=sun))
    assert days == []
    go(cfg, store, FakeTelegram(), at(20, 20, day=sun))
    assert days == [date(2026, 12, 7)]
    go(cfg, store, FakeTelegram(), at(21, 0, day=date(2026, 12, 4)))     # Friday: only its final
    go(cfg, store, FakeTelegram(), at(21, 0, day=date(2026, 12, 24)))    # eve of the holiday
    assert days == [date(2026, 12, 7), date(2026, 12, 4), date(2026, 12, 24)]  # the two finals


def test_early_morning_runs_a_live_pass_and_preopen_comes_first(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    prev = date(2026, 12, 3)
    store.add_daily_bars("SPY", [DailyBar(prev, 680, 686, 679, 683.0)])
    store.add_quotes([Quote("SPY", at(8, 59), 684.0, 684.2)], "schwab")
    days = []
    fills = [_fill("T1:1:1:0", 7000, at(8, 30))]

    def fake(*a, **k):
        days.append((a[2], k["until"]))
        return [("t1", [], {"t1_follow/10k": _result("t1_follow/10k", fills)}, None)]
    monkeypatch.setattr(live, "replay_sections", fake)
    tg = FakeTelegram()
    go(cfg, store, tg, at(3, 0))
    assert days == [(DAY, at(3, 0) - live.SETTLE_LAG)] and len(tg.sent) == 1
    assert "filled SPX 7000/7020C" in tg.sent[0]
    fills.append(_fill("T1:2:2:0", 7100, at(9, 5)))
    tg.sent.clear()
    assert go(cfg, store, tg, at(9, 10)) == 2
    assert tg.sent[0].startswith("options-desk books pre-open") and "7100/7120C" in tg.sent[1]


def test_evening_after_the_final_sends_only_the_outbox_no_live_pass(desk, monkeypatch):
    cfg, store = desk
    tg = FakeTelegram()
    go(cfg, store, tg, at(16, 20))
    calls = []
    real = live.replay_sections
    monkeypatch.setattr(live, "replay_sections", lambda *a, **k: calls.append(1) or real(*a, **k))
    go(cfg, store, tg, at(19, 0))
    go(cfg, store, tg, at(20, 10))
    assert calls == []
    go(cfg, store, tg, at(20, 20, day=date(2026, 12, 5)))    # Saturday: nothing either
    assert calls == []


# --- Schwab login reminder -----------------------------------------------------------------
LOGIN_NOW = at(16, 30, day=date(2026, 12, 5))      # a Saturday


def reminder(tmp_path, expires, now=LOGIN_NOW, tg=None, make=True):
    cfg = settings(tmp_path)
    token = tmp_path / "schwab_token.json"
    token.unlink()
    if make:
        write_token(token, expires)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = tg or FakeTelegram()
    return cfg, store, tg, go(cfg, store, tg, now)


def test_login_expiring_within_48h_is_sent_once_on_a_saturday(tmp_path):
    cfg, store, tg, n = reminder(tmp_path, LOGIN_NOW + timedelta(hours=30))
    assert n == 1 and tg.sent == [
        "Schwab login for the books recorder expires Sun 12/06 22:30 ET. Log in again before "
        "then, on the droplet: sudo -u optionsdesk venv/bin/python -m desk.books.schwab --login"]
    assert go(cfg, store, tg, LOGIN_NOW + timedelta(minutes=1)) == 0
    assert go(cfg, store, tg, at(18, 0, day=date(2026, 12, 5))) == 0
    assert len(tg.sent) == 1 and store.was_sent("2026-12-05|login")


def test_login_three_days_out_sends_nothing(tmp_path):
    _, _, tg, n = reminder(tmp_path, LOGIN_NOW + timedelta(days=3))
    assert n == 0 and tg.sent == []


def test_expired_login_text(tmp_path):
    _, _, tg, n = reminder(tmp_path, LOGIN_NOW - timedelta(hours=5))
    assert n == 1 and tg.sent[0].startswith(
        "Schwab login for the books recorder EXPIRED at Sat 12/05 11:30 ET: quotes stopped. "
        "Log in on the droplet: sudo -u optionsdesk")


def test_missing_token_text(tmp_path):
    _, _, tg, n = reminder(tmp_path, None, make=False)
    assert n == 1 and tg.sent == [
        "Schwab login missing or unreadable for the books recorder: quotes stop. Log in on the "
        "droplet: sudo -u optionsdesk venv/bin/python -m desk.books.schwab --login"]


def test_login_reminder_waits_for_1630(tmp_path):
    _, _, tg, n = reminder(tmp_path, LOGIN_NOW + timedelta(hours=30),
                           now=at(16, 29, 59, day=date(2026, 12, 5)))
    assert n == 0 and tg.sent == []


def test_login_reminder_not_marked_when_the_send_fails_and_retried(tmp_path):
    tg = FakeTelegram()
    tg.fail = 1
    cfg, store, tg, n = reminder(tmp_path, LOGIN_NOW + timedelta(hours=30), tg=tg)
    assert n == 0 and not store.was_sent("2026-12-05|login")
    assert go(cfg, store, tg, LOGIN_NOW + timedelta(minutes=1)) == 1
    assert store.was_sent("2026-12-05|login")


def test_login_reminder_skips_silently_without_telegram(tmp_path):
    cfg, store, tg, n = reminder(tmp_path, None, make=False, tg=FakeTelegram(configured=False))
    assert n == 0 and tg.calls == 0 and not store.was_sent("2026-12-05|login")


def test_login_expiry_never_raises_and_logs_once_a_day(tmp_path, caplog, monkeypatch):
    store = BooksStore(str(tmp_path / "books.db"))
    cfg = SimpleNamespace()
    from desk.books.schwab import SchwabData

    def boom(self):
        raise OSError("secret path")
    monkeypatch.setattr(SchwabData, "token_expires_at", boom)
    with caplog.at_level(logging.WARNING):
        assert live.login_expiry(cfg, store, LOGIN_NOW) is None
        assert live.login_expiry(cfg, store, LOGIN_NOW) is None
    assert caplog.text.count("OSError") == 1 and "secret path" not in caplog.text


def test_corrupt_token_file_gets_the_missing_or_unreadable_text(tmp_path):
    cfg = settings(tmp_path)
    (tmp_path / "schwab_token.json").write_text("{not json")
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    assert go(cfg, store, tg, LOGIN_NOW) == 1
    assert tg.sent[0].startswith("Schwab login missing or unreadable for the books recorder")


def test_login_reminder_counts_against_the_run_budget_and_goes_first(tmp_path):
    cfg = settings(tmp_path)
    (tmp_path / "schwab_token.json").unlink()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    items = [(f"2026-12-04|x|{i}", f"item {i}") for i in range(25)]
    store.put_outbox(DAY, items)
    store.mark_sent("2026-12-04|final", at(16, 20))
    assert go(cfg, store, tg, at(16, 30)) == live.MAX_PER_RUN
    assert tg.sent[0].startswith("Schwab login missing or unreadable")
    assert tg.sent[1:] == [t for _, t in items[:live.MAX_PER_RUN - 1]]
    assert go(cfg, store, tg, at(16, 31)) == 25 - (live.MAX_PER_RUN - 1)    # no 2nd reminder
    assert sum(m.startswith("Schwab login") for m in tg.sent) == 1


# --- own-book alerts in their own group (X2) -----------------------------------------------
def go2(cfg, store, tg, own, t, sleep=lambda s: None):
    return run_once(t, cfg, store, cfg.CHANNELS_DB_PATH, tg, None, sleep=sleep, own_telegram=own)


def is_own_msg(m):
    return m.startswith(("[rc_fade", "[premium"))


def test_own_unset_sends_everything_to_the_main_chat(desk):
    cfg, store = desk
    tg = FakeTelegram()
    for own in (None, FakeTelegram(configured=False)):
        go2(cfg, store, tg, own, at(10, 30))
    assert any(is_own_msg(m) for m in tg.sent)
    assert any(m.startswith("[t1_follow/10k]") for m in tg.sent)
    go2(cfg, store, tg, None, at(16, 20))
    assert store.was_sent("2026-12-04|scorecard")
    assert not any("|own|" in k for k in store.sent_keys("2026-12-04|"))


def test_own_set_routes_own_books_to_the_own_chat(desk):
    cfg, store = desk
    tg, own = FakeTelegram(), FakeTelegram()
    n = go2(cfg, store, tg, own, at(10, 30))
    assert n == len(tg.sent) + len(own.sent)
    assert own.sent and all(is_own_msg(m) for m in own.sent)
    assert tg.sent and not any(is_own_msg(m) for m in tg.sent)
    assert "[t1_follow/10k] filled SPX 7410/7430C at 7.30 (posted 7.30) 10:00 ET" in tg.sent
    assert any(m.startswith("[rc_fade/1k] filled XSP 742/743C") for m in own.sent)
    assert go2(cfg, store, tg, own, at(10, 31)) == 0        # nothing re-sent


def test_existing_keys_keep_their_meaning_when_own_routing_is_switched_on(desk):
    cfg, store = desk
    tg = FakeTelegram()
    go2(cfg, store, tg, None, at(10, 30))
    before = set(store.sent_keys("2026-12-04|"))
    own = FakeTelegram()
    assert go2(cfg, store, tg, own, at(10, 31)) == 0
    assert own.sent == [] and store.sent_keys("2026-12-04|") == before


def finish(cfg, store, tg, own, minutes=range(20, 30)):
    for m in minutes:
        go2(cfg, store, tg, own, at(16, m))


def test_scorecard_goes_to_both_chats_with_their_keys(desk):
    cfg, store = desk
    tg, own = FakeTelegram(), FakeTelegram()
    finish(cfg, store, tg, own)
    keys = store.sent_keys("2026-12-04|")
    assert {"2026-12-04|scorecard|0", "2026-12-04|own|scorecard|0"} <= keys
    assert store.was_sent("2026-12-04|scorecard") and store.was_sent("2026-12-04|own|scorecard")
    card = [m for m in store.outbox(DAY)
            if m[0] == "2026-12-04|scorecard|0"][0][1]
    assert card in tg.sent and card in own.sent
    assert not any(m.startswith("[t1_follow") for m in own.sent)
    assert not any(is_own_msg(m) for m in tg.sent)


def test_preopen_note_and_login_reminder_go_to_the_main_chat_only(desk):
    cfg, store = desk
    tg, own = FakeTelegram(), FakeTelegram()
    go2(cfg, store, tg, own, at(9, 5))
    assert any("pre-open" in m for m in tg.sent) and not any("pre-open" in m for m in own.sent)
    write_token(Path(cfg.SCHWAB_TOKEN_PATH),
                at(16, 30).astimezone(timezone.utc) + timedelta(hours=10))
    go2(cfg, store, tg, own, at(16, 30))
    assert any(m.startswith("Schwab login") for m in tg.sent)
    assert not any("Schwab login" in m or "pre-open" in m for m in own.sent)


def test_a_fault_on_the_own_chat_leaves_the_main_chat_alone(desk, caplog):
    cfg, store = desk
    tg, own = FakeTelegram(), FakeTelegram()
    own.refuse_all = "fault"
    with caplog.at_level(logging.WARNING):
        go2(cfg, store, tg, own, at(10, 30))
        go2(cfg, store, tg, own, at(10, 31))
    assert any(m.startswith("[t1_follow/10k] filled") for m in tg.sent)
    assert own.sent == [] and own.calls == 2
    assert not any("|rc_fade" in k for k in store.sent_keys("2026-12-04|"))
    [err] = _errors(caplog)
    assert "BOOKS_TELEGRAM_OWN_CHAT_ID" in err.getMessage() and "own chat" in err.getMessage()
    main_sent = list(tg.sent)
    own.refuse_all = None
    assert go2(cfg, store, tg, own, at(10, 32)) == len(own.sent) > 0
    assert tg.sent == main_sent and any(m.startswith("[rc_fade/1k] filled") for m in own.sent)


def test_a_fault_on_the_main_chat_names_its_setting_and_own_still_sends(desk, caplog):
    cfg, store = desk
    tg, own = FakeTelegram(), FakeTelegram()
    tg.refuse_all = "fault"
    with caplog.at_level(logging.WARNING):
        go2(cfg, store, tg, own, at(10, 30))
    [err] = _errors(caplog)
    assert "BOOKS_TELEGRAM_CHAT_ID" in err.getMessage() and "main chat" in err.getMessage()
    assert own.sent and tg.sent == []


def test_one_budget_is_shared_and_neither_chat_starves(desk, monkeypatch):
    cfg, store = desk
    own_items = [(f"2026-12-04|rc_fade/1k|o{i}|fill|h", f"[rc_fade/1k] o{i}") for i in range(25)]
    main_items = [(f"2026-12-04|t1_follow/10k|m{i}|fill|h", f"[t1_follow/10k] m{i}")
                  for i in range(25)]
    monkeypatch.setattr(live, "pending_messages", lambda *a, **k: own_items + main_items)
    tg, own = FakeTelegram(), FakeTelegram()
    assert go2(cfg, store, tg, own, at(10, 30)) == live.MAX_PER_RUN
    assert len(tg.sent) + len(own.sent) == live.MAX_PER_RUN
    assert tg.sent and own.sent
    assert own.sent[:3] == ["[rc_fade/1k] o0", "[rc_fade/1k] o1", "[rc_fade/1k] o2"]


def test_the_day_is_done_only_when_both_scorecards_are_delivered(desk, caplog):
    cfg, store = desk
    tg, own = FakeTelegram(), FakeTelegram()
    own.refuse_all = "fault"
    with caplog.at_level(logging.WARNING):
        finish(cfg, store, tg, own, range(20, 24))
        assert store.was_sent("2026-12-04|scorecard")
        assert not store.was_sent("2026-12-04|own|scorecard")
        own.refuse_all = None
        go2(cfg, store, tg, own, at(16, 25))         # the retries continue for the own chat
        assert store.was_sent("2026-12-04|own|scorecard")
        assert not store.was_sent("2026-12-04|undelivered")


def test_undelivered_at_2359_names_the_chat(desk, caplog):
    cfg, store = desk
    tg, own = FakeTelegram(), FakeTelegram()
    own.refuse_all = "fault"
    with caplog.at_level(logging.WARNING):
        finish(cfg, store, tg, own, range(20, 23))
        go2(cfg, store, tg, own, at(23, 59))
    msgs = [r.getMessage() for r in caplog.records if "not delivered" in r.getMessage()]
    assert len(msgs) == 1 and msgs[0].endswith("(own chat)") and "main" not in msgs[0]
    assert store.was_sent("2026-12-04|undelivered")


# --- fix round 1: outbox bookkeeping follows the saved rows -------------------------------
def test_is_own_account_covers_every_own_book_and_no_follow_book():
    from desk.books.report import is_own_account, make_own_books
    names = {b.account_name for b in make_own_books()}
    assert len(names) == 12 and all(is_own_account(n) for n in names)
    assert not any(is_own_account(a) for a in
                   ("t1_follow/10k", "rc_follow/1k", "t1_disciplined/10k", "scorecard", "own"))


def next_day(cfg, store, tg, own, t):
    return go2(cfg, store, tg, own, t)


def test_i1_a_past_day_without_own_rows_is_not_reported_when_own_is_turned_on(desk, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    finish(cfg, store, tg, None)                      # delivered with own routing off
    assert store.was_sent("2026-12-04|scorecard")
    own = FakeTelegram()
    with caplog.at_level(logging.WARNING):
        go2(cfg, store, tg, own, at(10, 0, day=date(2026, 12, 7)))
    assert "not delivered" not in caplog.text and own.sent == []
    assert not store.was_sent("2026-12-04|undelivered")


def test_i2_a_finished_past_day_does_not_read_its_outbox_again(desk, monkeypatch):
    cfg, store = desk
    tg = FakeTelegram()
    finish(cfg, store, tg, None)
    go2(cfg, store, tg, None, at(10, 0, day=date(2026, 12, 7)))     # settles the day
    reads = []
    real = store.outbox
    monkeypatch.setattr(store, "outbox", lambda d: reads.append(d) or real(d))
    go2(cfg, store, tg, None, at(10, 1, day=date(2026, 12, 7)))
    go2(cfg, store, tg, FakeTelegram(), at(10, 2, day=date(2026, 12, 7)))
    assert DAY not in reads


def test_i3_own_rows_stay_addressed_to_own_when_routing_is_turned_off(desk, caplog):
    cfg, store = desk
    tg, own = FakeTelegram(), FakeTelegram()
    own.refuse_all = "fault"
    go2(cfg, store, tg, own, at(16, 20))                  # saves the outbox with own rows
    sent_main = list(tg.sent)
    tg2 = FakeTelegram()
    with caplog.at_level(logging.WARNING):
        for m in range(21, 26):
            go2(cfg, store, tg2, None, at(16, m))         # own routing now off
        go2(cfg, store, tg2, None, at(23, 59))
    assert not any(is_own_msg(m) or "|own|" in m for m in tg2.sent)
    assert not any(is_own_msg(m) for m in sent_main)
    assert store.was_sent("2026-12-04|scorecard") and not store.was_sent("2026-12-04|own|scorecard")
    msgs = [r.getMessage() for r in caplog.records if "not delivered" in r.getMessage()]
    assert len(msgs) == 1 and msgs[0].endswith("(own chat)")


# --- follow books: working entries, skips, edits and the two exit paths (ruling 2026-12-06) ----
def _follow_msgs(events, quotes, settlements=None):
    from desk.books.followers import FollowBook
    from tests.books.test_followers import run as replay_run
    res = replay_run(events, quotes, [FollowBook("10k")], settlements)
    sections = [("t1", [], res, True)]
    return live.pending_messages(DAY, sections, set(), {"t1_follow/10k"}), sections


def _fev(eid, text, t, kind="new", msg=None):
    from tests.books.test_followers import ev
    return ev(eid, text, t, kind, msg)


def test_follow_entry_working_then_filled_at_the_posted_credit():
    msgs, sections = _follow_msgs([_fev(1, ENTRY, at(10, 0))],
                                  spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40))
    assert [t for _, t in msgs] == [
        "[t1_follow/10k] entry SPX 7410/7430C working at 7.30 10:00 ET",
        "[t1_follow/10k] filled SPX 7410/7430C at 7.30 (posted 7.30) 10:00 ET"]
    keys = [k for k, _ in msgs]
    assert keys[0].startswith("2026-12-04|t1_follow/10k|T1:1:1:0|decision|")
    assert keys[1].startswith("2026-12-04|t1_follow/10k|T1:1:1:0|fill|")
    assert not any("collect" in k or "Sell" in k for k in keys)     # no channel text in keys
    # already sent: nothing again
    assert live.pending_messages(DAY, sections, set(keys), {"t1_follow/10k"}) == []


def test_follow_skip_and_market_fill_after_the_wait_messages():
    ran, _ = _follow_msgs([_fev(1, ENTRY, at(10, 0))],
                          spread(7410, 7430, at(10, 0), at(10, 6), 7.00, 7.40))
    assert ran[-1][1] == ("[t1_follow/10k] skipped SPX 7410/7430C: market 7.00 vs posted 7.30 "
                          "after the 5-min wait 10:05 ET")
    assert "|T1:1:1:0|skipped|" in ran[-1][0]
    took, _ = _follow_msgs([_fev(1, ENTRY, at(10, 0))],
                           spread(7410, 7430, at(10, 0), at(10, 6), 7.10, 7.40))
    assert took[-1][1] == ("[t1_follow/10k] filled SPX 7410/7430C at 7.10 (posted 7.30) at the "
                           "market after the 5-min wait 10:05 ET")


def test_follow_edit_replacing_a_working_entry_message():
    from tests.books.test_followers import mon_spread
    quotes = (spread(7410, 7430, at(10, 0), at(10, 0, 20), 7.00, 7.20)
              + mon_spread(at(10, 0, 10), at(10, 1), 7.30, 7.40))
    events = [_fev(1, ENTRY.replace("today", "12/4"), at(10, 0), msg=7),
              _fev(2, ENTRY.replace("today", "12/7"), at(10, 0, 10), kind="edit", msg=7)]
    msgs, _ = _follow_msgs(events, quotes)
    texts = [t for _, t in msgs]
    assert texts[1] == ("[t1_follow/10k] working entry SPX 7410/7430C cancelled: the alert was "
                        "edited, replaced 10:00 ET")
    assert texts[2] == "[t1_follow/10k] entry SPX 7410/7430C working at 7.30 10:00 ET"
    assert "|T1:7:1:0|replaced|" in msgs[1][0] and "|T1:7:2:0|decision|" in msgs[2][0]


def test_follow_exit_messages_market_and_limit():
    entry_q = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    close = [_fev(1, ENTRY, at(10, 0)), _fev(2, "Close 7410/7430 bear calls", at(11, 0))]
    mkt, _ = _follow_msgs(close, entry_q + spread(7410, 7430, at(11, 0), at(11, 1), 7.10, 7.15))
    texts = [t for _, t in mkt]
    assert "[t1_follow/10k] exit at market SPX 7410/7430C (natural 7.15) 11:00 ET" in texts
    assert any(t.startswith("[t1_follow/10k] channel exit SPX 7410/7430C @7.15 11:00 ET")
               for t in texts)
    lim, _ = _follow_msgs(close, entry_q + spread(7410, 7430, at(11, 0), at(11, 1), 7.20, 7.25))
    assert "[t1_follow/10k] exit limit 7.20 working SPX 7410/7430C 11:00 ET" in [t for _, t in lim]
    assert "|T1:1:1:0|exit_limit|" in [k for k, t in lim if "exit limit" in t][0]
    # blind at 11:00, +$30 at 11:00:20: the limit, then the market close, neither a correction
    both, _ = _follow_msgs(close, entry_q + spread(7410, 7430, at(11, 0, 20), at(11, 1), 6.95, 7.00))
    texts = [t for _, t in both]
    assert "[t1_follow/10k] exit limit 7.20 working SPX 7410/7430C 11:00 ET" in texts
    assert "[t1_follow/10k] exit at market SPX 7410/7430C (natural 7.00) 11:00 ET" in texts
    assert not any("correction" in t for t in texts)


def test_follow_exit_limit_fill_message():
    entry_q = spread(7410, 7430, at(10, 0), at(10, 1), 7.30, 7.40)
    close = [_fev(1, ENTRY, at(10, 0)), _fev(2, "Close 7410/7430 bear calls", at(11, 0))]
    msgs, _ = _follow_msgs(close, entry_q + spread(7410, 7430, at(11, 0), at(11, 5), 7.20, 7.25)
                           + spread(7410, 7430, at(11, 5, 1), at(11, 6), 7.10, 7.20))
    assert any(t.startswith("[t1_follow/10k] channel exit (limit) SPX 7410/7430C @7.20 11:05 ET")
               for _, t in msgs)


def test_trade_card_sent_after_the_scorecard_and_never_blocks_it(desk, monkeypatch):
    cfg, store = desk
    tg = FakeTelegram()
    go(cfg, store, tg, at(16, 20))
    assert len(tg.photos) == 1 and tg.photos[0][:4] == b"\x89PNG"
    assert store.was_sent("2026-12-04|scorecard") and store.was_sent("2026-12-04|scorecard|card")


def test_trade_card_failure_still_delivers_the_scorecard(desk, monkeypatch, caplog):
    cfg, store = desk
    tg = FakeTelegram()
    monkeypatch.setattr(live.card, "build_png", lambda *a: 1 / 0)
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, at(16, 20))
    assert tg.photos == [] and store.was_sent("2026-12-04|scorecard")
    assert "trade card not made: ZeroDivisionError" in caplog.text
