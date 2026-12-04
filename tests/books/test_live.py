"""The paper runner on synthetic dbs: fake clock, fake Telegram, no network."""
import logging
import time as _time
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from desk.books import live
from desk.books.live import run_once
from desk.books.model import DailyBar, Quote
from desk.books.store import BooksStore
from desk.channels import ChannelStore
from desk.books.sim import ET
from tests.books.test_followers import spread
from tests.books.test_own_rc_fade import BARS, CLOSE, OPEN, UP_TURN, chain, xsp_path

DAY = date(2026, 12, 4)
T1, RC = "T1test", "RCtest"
ENTRY = "Sell SPX 7410C n Buy 7430C n collect $730 for today"


def at(h, m, s=0, day=DAY):
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=ET)


class FakeTelegram:
    def __init__(self, configured=True):
        self.configured = configured
        self.sent: list[str] = []
        self.fail = 0           # fail this many next sends

    def send(self, text):
        if self.fail:
            self.fail -= 1
            return False
        self.sent.append(text)
        return True


def settings(tmp_path):
    return SimpleNamespace(FOLLOW_CHANNEL=T1, RC_CHANNEL=RC, BOOKS_DB_PATH=str(tmp_path / "books.db"),
                           CHANNELS_DB_PATH=str(tmp_path / "channels.db"),
                           SCREENSHOT_MODEL="m", SCREENSHOT_DAILY_MAX=10, PAPER_RUN_SECONDS=60)


@pytest.fixture
def desk(tmp_path):
    """A T1 alert at 10:00 (SPX 7410/7430C, quotes 10:00-10:02, settles 7401) and an XSP up-turn
    that rc_fade fades at 10:25 (chain live all day)."""
    cfg = settings(tmp_path)
    cs = ChannelStore(cfg.CHANNELS_DB_PATH)
    t = at(10, 0).astimezone(timezone.utc)
    cs.save_event(T1, 1, "new", t, ENTRY, read_at=t.isoformat())
    cs.conn.close()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    store.add_quotes(spread(7410, 7430, at(10, 0), at(10, 2), 7.20, 7.40), "schwab")
    store.add_quotes(xsp_path(UP_TURN) + chain(DAY, OPEN, CLOSE), "schwab")
    store.add_daily_bars("$XSP", BARS)
    store.add_settlement("SPX", DAY, 7401.0, "pm")
    store.add_settlement("XSP", DAY, 740.0, "pm")
    yield cfg, store
    store.conn.close()


def go(cfg, store, tg, t):
    return run_once(t, cfg, store, cfg.CHANNELS_DB_PATH, tg, None)


def test_two_runs_with_unchanged_data_send_no_duplicates(desk):
    cfg, store = desk
    tg = FakeTelegram()
    n = go(cfg, store, tg, at(10, 30))
    assert n == len(tg.sent) > 0
    assert go(cfg, store, tg, at(10, 30)) == 0
    assert go(cfg, store, tg, at(10, 31)) == 0
    text = "\n".join(tg.sent)
    # follower fills: one short line each (1k cannot afford the 20-wide)
    assert "[t1_follow/10k] filled SPX 7410/7430C @7.20 (alert 7.30) 10:00 ET" in tg.sent
    assert "[t1_follow/1k]" not in text
    # rc_fade's entry decision in the 6.7 format, with a Why line
    [entry] = [m for m in tg.sent if m.startswith("[rc_fade/10k] PAPER  #rc_fade:20261204:0")]
    lines = entry.splitlines()
    assert lines[0] == "[rc_fade/10k] PAPER  #rc_fade:20261204:0  XSP bear call  exp 2026-12-04"
    assert lines[1] == "SELL 742C / BUY 744C   qty 1"
    assert lines[2].startswith("Limit credit $0.50")
    assert lines[3].startswith("Max loss $") and "collateral $150.00" in lines[3]
    assert lines[4] == ("Take profit: buy back at $0.30 · Stop: $1.00 · "
                        "Time exit: 12/04 11:25 ET")
    assert lines[5].startswith("Why: up move 2.10 from open 740.00 = 0.26x ATR 8.00")
    assert "retraced 0.40 = 0.05x ATR" in lines[5] and "short 742C >= spot" in lines[5]
    assert any(m.startswith("[rc_fade/1k] PAPER live-sized") for m in tg.sent)
    assert any(m.startswith("[rc_fade/10k] filled XSP 742/744C @0.50 10:25 ET · TP 0.30")
               for m in tg.sent)
    # own legs are watched with reason own:<account>
    rows = store.conn.execute("select symbol, reason from watch").fetchall()
    assert {r["reason"] for r in rows} >= {"own:rc_fade/10k", "own:rc_fade/1k"}
    # nothing logged holds message text: keys are in alerts_sent, texts nowhere
    keys = store.sent_keys("2026-12-04|")
    assert "2026-12-04|rc_fade/10k|rc_fade:20261204:0|decision" in keys
    assert len(keys) == n


def test_exits_are_sent_later_once(desk):
    cfg, store = desk
    tg = FakeTelegram()
    go(cfg, store, tg, at(10, 30))
    before = len(tg.sent)
    go(cfg, store, tg, at(11, 30))
    new = tg.sent[before:]
    assert any(m.startswith("[rc_fade/10k] time exit XSP 742/744C @") and "net P&L" in m
               for m in new)
    assert all("filled" not in m and "PAPER" not in m for m in new)
    assert go(cfg, store, tg, at(11, 31)) == 0


def test_a_failed_send_is_retried_and_not_marked(desk):
    cfg, store = desk
    tg = FakeTelegram()
    tg.fail = 1
    assert go(cfg, store, tg, at(10, 30)) == 0       # the first send fails: stop the run
    assert store.sent_keys("2026-12-04|") == set()
    n = go(cfg, store, tg, at(10, 31))
    assert n > 0 and len(tg.sent) == n and len(store.sent_keys("2026-12-04|")) == n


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
    took = _time.perf_counter() - t0
    print(f"final run_once took {took:.2f}s")
    cards = [m for m in tg.sent if m.startswith("options-desk books scorecard 2026-12-04")]
    assert len(cards) == 1
    assert "settled SPX 7410/7430C" in "\n".join(tg.sent)     # the settlement before the card
    assert tg.sent.index(cards[0]) == len(tg.sent) - 1
    report = tmp_path / "reports" / "books-2026-12-04.md"
    assert report.exists() and "reproducible: yes" in report.read_text()
    assert (tmp_path / "reports" / "books-2026-12-04-rc_fade-10k-trades.csv").exists()
    days = {r["account"]: r for r in store.book_days(DAY)}
    assert days["t1_follow/10k"]["trades"] == 1 and days["rc_fade/10k"]["trades"] == 1
    assert "t1_follow/10k:" in cards[0] and "rc_fade/10k:" in cards[0]
    assert go(cfg, store, tg, at(16, 21)) == 0
    assert go(cfg, store, tg, at(18, 0)) == 0


def test_scorecard_waits_for_failed_event_messages(desk):
    cfg, store = desk
    tg = FakeTelegram()
    tg.fail = 1
    assert go(cfg, store, tg, at(16, 20)) == 0
    assert store.conn.execute("select count(*) from book_days").fetchone()[0] > 0
    for m in range(21, 30):     # MAX_PER_RUN a run: the backlog first, then the card
        assert go(cfg, store, tg, at(16, m)) <= live.MAX_PER_RUN
    assert tg.sent[-1].startswith("options-desk books scorecard")
    assert sum(m.startswith("options-desk books scorecard") for m in tg.sent) == 1
    assert len(tg.sent) > live.MAX_PER_RUN


def test_early_close_scorecard_at_1320(tmp_path):
    cfg = settings(tmp_path)
    ChannelStore(cfg.CHANNELS_DB_PATH).conn.close()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    tg = FakeTelegram()
    xmas = date(2026, 12, 24)
    assert go(cfg, store, tg, at(13, 19, day=xmas)) == 0
    assert go(cfg, store, tg, at(13, 20, day=xmas)) == 1
    assert tg.sent[0].startswith("options-desk books scorecard 2026-12-24")
    assert (tmp_path / "reports" / "books-2026-12-24.md").exists()
    assert go(cfg, store, tg, at(16, 20, day=xmas)) == 0


def test_preopen_note_once_with_numbers_only(tmp_path):
    cfg = settings(tmp_path)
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
                       "$SPX 6850.50 (as of 08:59 ET) vs prior close 6840.00 (2026-12-03): "
                       "+10.50 (+0.15%)\n"
                       "SPY 684.10 (as of 08:59 ET) vs prior close 683.00 (2026-12-03): "
                       "+1.10 (+0.16%)"]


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


def test_screenshots_read_only_with_a_client(desk, monkeypatch):
    cfg, store = desk
    import desk.books.screenshots as shots
    calls = []
    monkeypatch.setattr(shots, "read_pending", lambda *a, **k: calls.append(k) or 0)
    run_once(at(10, 30), cfg, store, cfg.CHANNELS_DB_PATH, FakeTelegram(), None)
    assert calls == []
    run_once(at(10, 31), cfg, store, cfg.CHANNELS_DB_PATH, FakeTelegram(), object())
    assert len(calls) == 1 and calls[0]["daily_max"] == 10


def test_make_client_without_key_is_none(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert live.make_client() is None


def test_an_exception_in_a_run_is_logged_and_the_loop_continues(tmp_path, monkeypatch, caplog):
    cfg = settings(tmp_path)
    store = BooksStore(cfg.BOOKS_DB_PATH)
    calls = []

    def boom(now, *a):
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


def test_paper_service_unit():
    from pathlib import Path
    root = Path(__file__).parents[2] / "deploy"
    unit = (root / "options-desk-paper.service").read_text().splitlines()
    for line in ("NoNewPrivileges=yes", "ProtectSystem=strict",
                 "ReadWritePaths=/opt/options-desk/data", "ProtectHome=yes", "PrivateTmp=yes",
                 "EnvironmentFile=/opt/options-desk/.env", "User=optionsdesk", "Nice=10",
                 "MemoryMax=300M", "Restart=on-failure",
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
