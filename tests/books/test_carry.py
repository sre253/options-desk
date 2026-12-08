"""X4: open positions carry across days (overnight and weekends) until exited or expired.

Synthetic only. Friday 2026-12-04 entries for Monday 2026-12-07 (SPXW 7410/7430C, entry 7.30,
open commission $2.50), carried over the weekend through book_carry rows."""
import logging
import shutil
from datetime import date, datetime, timedelta, timezone

import pytest

from desk.books import live
from desk.books.account import Limits
from desk.books.followers import DisciplinedBook, FollowBook
from desk.books.live import day_rows, pending_messages
from desk.books.model import Quote
from desk.books.own import PremiumBook
from desk.books.replay import ListQuoteSource, ReplayInput, run_replay, settlement_time
from desk.books.sim import ET
from desk.books.store import BooksStore
from desk.channels import ChannelStore
from tests.books.test_followers import BIG, ENTRY_12_7, at, ev, mon_spread

FRI, MON, TUE = date(2026, 12, 4), date(2026, 12, 7), date(2026, 12, 8)
EXIT = "Close 7410/7430 bear calls"
KEY = "T1:1:1:0"


def mon(h, m, s=0, day=MON):
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=ET)


def follow():
    return FollowBook("unlimited")


def disc():
    return DisciplinedBook("10k", limits=BIG)


FRI_ENTRY_Q = mon_spread(at(10, 0), at(10, 1), 7.30, 7.40)        # fills 7.30 at 10:00:02
FRI_LATE_Q = mon_spread(at(15, 59), at(16, 0), 6.90, 7.00)        # last mark 7.00: +$27.50


def friday(books, quotes=None, events=()):
    quotes = FRI_ENTRY_Q + FRI_LATE_Q if quotes is None else quotes
    inp = ReplayInput(FRI, [ev(1, ENTRY_12_7, at(10, 0))] + list(events),
                      ListQuoteSource(quotes), {}, {})
    return run_replay(inp, books)


def carried_of(res):
    return {name: list(r.carry) for name, r in res.items()}


def later(day, books, carried, events=(), quotes=(), settlements=None, past=None):
    inp = ReplayInput(day, list(events), ListQuoteSource(list(quotes)), settlements or {}, {},
                      carried=carried, past_settlements=past or {})
    return inp, run_replay(inp, books)


def codes(r):
    return [(d.key, d.reasons) for d in r.decisions if not d.accepted]


# --- the hand-over ----------------------------------------------------------------------------
def test_friday_entry_for_monday_is_carried_and_exited_by_monday_channel_exit():
    fri = friday([follow()])
    f = fri["t1_follow/unlimited"]
    [t] = f.trades
    assert t.closed_at is None and t.pnl == pytest.approx(27.50) and t.prev_pnl is None
    [row] = f.carry
    assert row["key"] == KEY and row["expiry"] == "2026-12-07"
    assert row["entry_credit"] == pytest.approx(7.30) and row["last_cost"] == pytest.approx(7.00)
    assert row["prev_pnl"] == pytest.approx(27.50) and row["close"] is None
    assert row["trade"]["open_commission"] == pytest.approx(2.50)

    exit_q = mon_spread(mon(11, 0), mon(11, 1), 6.10, 6.20)       # +$110 at the market
    _, res = later(MON, [follow()], carried_of(fri), [ev(2, EXIT, mon(11, 0))], exit_q)
    m = res["t1_follow/unlimited"]
    [t2] = m.trades
    assert t2.key == KEY and t2.opened_at == at(10, 0, 2)         # the original entry
    assert (t2.reason, t2.closed_at) == ("channel_exit", mon(11, 0, 2))
    assert t2.exit == pytest.approx(6.20)
    assert t2.pnl == pytest.approx(110 - 5.00)                    # the full trade P&L
    assert t2.prev_pnl == pytest.approx(27.50)
    assert m.carry == []
    # no new entry or fill decision rows on Monday
    assert not any(d.accepted for d in m.decisions)
    assert [d.reasons for d in m.decisions] == [("exit_at_market",)]

    # book_days: Friday the mark, Monday the rest; they sum to the trade's P&L
    [d_fri] = day_rows(FRI, [("t1", [], fri, True)])
    [d_mon] = day_rows(MON, [("t1", [], res, True)])
    assert (d_fri["pnl"], d_fri["marked"], d_fri["realised"]) == (27.50, 27.50, 0.0)
    assert (d_mon["pnl"], d_mon["realised"], d_mon["marked"]) == (77.50, 77.50, 0.0)
    assert d_fri["pnl"] + d_mon["pnl"] == pytest.approx(t2.pnl)
    assert d_fri["trades"] == 1 and d_mon["trades"] == 0 and d_mon["wins"] == 1

    # Telegram: Monday sends the exit (keyed by Monday), never a second fill
    msgs = pending_messages(MON, [("t1", [], res, True)], set(), {"t1_follow/unlimited"})
    keys = [k for k, _ in msgs]
    assert not any("|fill|" in k for k in keys)
    assert any(k.startswith(f"2026-12-07|t1_follow/unlimited|{KEY}|exit|") for k in keys)
    assert any(t.startswith("[t1_follow/unlimited] channel exit SPX 7410/7430C @6.20")
               for _, t in msgs)


def test_daily_contributions_sum_to_the_trade_pnl_over_three_days():
    fri = friday([follow()])
    sat_mon = mon_spread(mon(10, 0), mon(10, 1), 6.50, 6.60)      # Monday's last mark 6.60
    _, res_m = later(MON, [follow()], carried_of(fri), quotes=sat_mon)
    [tm] = res_m["t1_follow/unlimited"].trades
    assert tm.closed_at is None and tm.reason == "unsettled"      # expires Monday, no value
    # Monday unsettled: carried once more, and settled late on Tuesday
    _, res_t = later(TUE, [follow()], carried_of(res_m), past={MON: {"SPX": 7401.0}})
    [tt] = res_t["t1_follow/unlimited"].trades
    assert tt.reason == "settled_late" and tt.closed_at == settlement_time(MON)
    days = [day_rows(d, [("t1", [], r, True)])[0]["pnl"]
            for d, r in ((FRI, fri), (MON, res_m), (TUE, res_t))]
    assert sum(days) == pytest.approx(tt.pnl) == pytest.approx(730 - 2.50)


def test_follow_exit_limit_working_at_friday_end_is_carried_and_fills_monday():
    quotes = FRI_ENTRY_Q + mon_spread(at(11, 0), at(16, 0), 7.20, 7.25)     # +$5: a limit
    fri = friday([follow()], quotes, [ev(2, EXIT, at(11, 0))])
    [row] = fri["t1_follow/unlimited"].carry
    c = row["close"]
    assert (c["reason"], c["limit"], c["is_credit"]) == ("channel_exit_limit", 7.20, False)
    assert c["purpose"] == "close"
    assert ("exit_limit_cancelled",) not in [d.reasons
                                             for d in fri["t1_follow/unlimited"].decisions]

    _, res = later(MON, [follow()], carried_of(fri),
                   quotes=mon_spread(mon(9, 30), mon(9, 31), 7.10, 7.15))
    [t] = res["t1_follow/unlimited"].trades
    assert (t.reason, t.exit, t.closed_at) == ("channel_exit_limit", 7.20, mon(9, 30))
    assert t.pnl == pytest.approx(10 - 5.00)
    # a second channel exit on Monday finds the carried limit still working (no OpenRef: the
    # exit was already linked on Friday)
    _, res2 = later(MON, [follow()], carried_of(fri), [ev(3, EXIT, mon(10, 0))],
                    mon_spread(mon(10, 0), mon(16, 0), 7.20, 7.25), settlements={"SPX": 7401.0})
    r2 = res2["t1_follow/unlimited"]
    assert (KEY, ("exit_already_working",)) not in codes(r2)
    assert ("T1:3:3:0", ("exit_unlinked",)) in codes(r2)
    # never filled Monday: cancelled at the position's own settlement
    [t2] = r2.trades
    assert (t2.reason, t2.closed_at) == ("settled", mon(16, 15))
    assert [(d.ts, d.key) for d in r2.decisions if d.reasons == ("exit_limit_cancelled",)] \
        == [(mon(16, 15), KEY)]


def test_follow_blind_exit_limit_carries_without_its_recheck():
    # placed at 16:14:50 with no fresh quote: its 60 s recheck would end after settlement
    quotes = FRI_ENTRY_Q
    fri = friday([follow()], quotes, [ev(2, EXIT, at(16, 14, 50))])
    [row] = fri["t1_follow/unlimited"].carry
    assert row["close"]["reason"] == "channel_exit_limit"
    assert "recheck_until" not in row["close"]
    # Monday's first quote is +$30: the restored limit fills there, no market close
    _, res = later(MON, [follow()], carried_of(fri),
                   quotes=mon_spread(mon(9, 30), mon(9, 31), 6.95, 7.00))
    r = res["t1_follow/unlimited"]
    [t] = r.trades
    assert (t.reason, t.exit) == ("channel_exit_limit", 7.20)
    assert not any(d.reasons == ("exit_at_market",) for d in r.decisions)


def test_disciplined_carried_position_hits_its_stop_on_monday():
    fri = friday([disc()])
    [row] = fri["t1_disciplined/10k"].carry
    assert row["key"] == KEY
    _, res = later(MON, [disc()], carried_of(fri),
                   quotes=mon_spread(mon(10, 0), mon(10, 1), 14.50, 14.70))
    [t] = res["t1_disciplined/10k"].trades
    assert (t.reason, t.closed_at, t.exit) == ("stop", mon(10, 0, 2), 14.70)
    assert t.pnl == pytest.approx((7.30 - 14.70) * 100 - 5.00)


def test_carried_position_expiring_on_the_day_settles():
    fri = friday([follow(), disc()])
    _, res = later(MON, [follow(), disc()], carried_of(fri), settlements={"SPX": 7401.0})
    for name in ("t1_follow/unlimited", "t1_disciplined/10k"):
        [t] = res[name].trades
        assert (t.reason, t.closed_at) == ("settled", mon(16, 15))
        assert t.pnl == pytest.approx(730 - 2.50)
        assert res[name].carry == []


def test_carried_position_expired_before_the_day_settles_late_or_is_dropped(caplog):
    fri = friday([follow()])
    _, late = later(TUE, [follow()], carried_of(fri), past={MON: {"SPX": 7401.0}})
    r = late["t1_follow/unlimited"]
    [t] = r.trades
    assert (t.reason, t.closed_at) == ("settled_late", settlement_time(MON))
    assert t.pnl == pytest.approx(730 - 2.50) and r.carry == []
    [(k, msg)] = pending_messages(TUE, [("t1", [], late, True)], set(), {"t1_follow/unlimited"})
    assert k.startswith(f"2026-12-08|t1_follow/unlimited|{KEY}|exit|")
    assert msg.startswith("[t1_follow/unlimited] settled late SPX 7410/7430C @0.00 12/07 16:15 ET")
    with caplog.at_level(logging.WARNING):
        _, gone = later(TUE, [follow()], carried_of(fri))
    r = gone["t1_follow/unlimited"]
    [t] = r.trades
    assert t.reason == "expired_unsettled" and t.closed_at is None
    assert t.pnl == pytest.approx(27.50)        # its last mark: no day contribution
    assert day_rows(TUE, [("t1", [], gone, True)])[0]["pnl"] == 0.0
    assert r.carry == []                        # never carried again
    assert (KEY, ("expired_unsettled",)) in codes(r)
    assert "expired_unsettled" in caplog.text and KEY in caplog.text


def test_carried_collateral_reduces_the_next_days_cash():
    small = Limits(2000, None, None, None)
    book = lambda: FollowBook("2k", limits=small)      # noqa: E731
    fri = friday([book()])
    assert fri["t1_follow/2k"].carry
    second = [ev(5, "Sell SPX 7410C n Buy 7430C n collect $730 for today", mon(10, 0))]
    _, with_carry = later(MON, [book()], carried_of(fri), second)
    assert ("T1:5:5:0", ("unaffordable",)) in codes(with_carry["t1_follow/2k"])
    _, without = later(MON, [book()], {}, second)
    assert [d.accepted for d in without["t1_follow/2k"].decisions][:1] == [True]


def test_carried_day_starts_from_the_previous_mark_and_reconciles():
    from desk.books.report import build_report
    fri = friday([FollowBook("10k"), DisciplinedBook("10k", limits=BIG)])
    exit_q = mon_spread(mon(11, 0), mon(11, 1), 6.10, 6.20)
    inp, res = later(MON, [FollowBook("10k"), DisciplinedBook("10k", limits=BIG)],
                     carried_of(fri), [ev(2, EXIT, mon(11, 0))], exit_q)
    f = res["t1_follow/10k"]
    assert f.day.e0 == pytest.approx(10000 + 27.50)
    text = build_report(MON, inp, res, True)
    assert "reconciliation: PASS" in text
    assert "| account | carried_in | closed today | open at end | marked P&L of open |" in text
    assert "| t1_follow/10k | 1 | 1 | 0 | 0.00 |" in text


def test_replay_with_carried_rows_is_deterministic():
    fri = friday([follow(), disc()])
    args = (MON, [ev(2, EXIT, mon(11, 0))], mon_spread(mon(11, 0), mon(11, 1), 6.10, 6.20))
    _, a = later(args[0], [follow(), disc()], carried_of(fri), args[1], args[2])
    _, b = later(args[0], [follow(), disc()], carried_of(fri), args[1], args[2])
    assert a == b


# --- premium (own) ------------------------------------------------------------------------------
def test_premium_carried_spread_takes_profit_or_time_exits_on_a_later_day():
    from tests.books.test_own_premium import DAY as P_MON, END, H, base, daily
    from tests.books.test_own_premium import at as p_at
    inp = ReplayInput(P_MON, [], ListQuoteSource(base(t1=END)), {"XSP": H}, {}, daily=daily())
    res = run_replay(inp, [PremiumBook("10k")])
    [row] = res["premium/10k"].carry
    assert row["expiry"] == "2026-12-11" and row["key"] == "premium:20261207:0"
    credit = row["entry_credit"]
    carried = {"premium/10k": list(res["premium/10k"].carry)}
    sells = [s for s, side, _ in row["legs"] if side == "sell"]
    buys = [s for s, side, _ in row["legs"] if side == "buy"]

    def legs_at(day, t0, t1, cost):
        a, b = p_at(*t0, day=day), p_at(*t1, day=day)
        return ([Quote(s, a, round(0.30 + cost * credit - 0.01, 6),
                       round(0.30 + cost * credit + 0.01, 6), seen_first=a, seen_last=b)
                 for s in sells]
                + [Quote(s, a, 0.29, 0.31, seen_first=a, seen_last=b) for s in buys])

    tue = P_MON + timedelta(days=1)
    _, r = later(tue, [PremiumBook("10k")], carried, quotes=legs_at(tue, (10, 30), (10, 31), 0.50))
    [t] = r["premium/10k"].trades
    assert t.reason == "take_profit" and t.closed_at == p_at(10, 30, 2, day=tue)
    assert not any(d.accepted for d in r["premium/10k"].decisions)
    thu = P_MON + timedelta(days=3)
    _, r = later(thu, [PremiumBook("10k")], carried,
                 quotes=legs_at(thu, (15, 29), (15, 31), 0.80))
    [t] = r["premium/10k"].trades
    assert t.reason == "time_exit" and t.closed_at == p_at(15, 30, 2, day=thu)


# --- live and report ------------------------------------------------------------------------------
T1 = "T1test"
LKEY = "T1test:1:1:0"


def _desk(tmp_path, monday_exit=True):
    from tests.books.test_live import settings
    cfg = settings(tmp_path)
    cs = ChannelStore(cfg.CHANNELS_DB_PATH)
    t = at(10, 0).astimezone(timezone.utc)
    cs.save_event(T1, 1, "new", t, ENTRY_12_7, read_at=t.isoformat())
    if monday_exit:
        t2 = mon(11, 0).astimezone(timezone.utc)
        cs.save_event(T1, 2, "new", t2, EXIT, read_at=t2.isoformat())
    cs.conn.close()
    store = BooksStore(cfg.BOOKS_DB_PATH)
    store.add_quotes(FRI_ENTRY_Q + FRI_LATE_Q + mon_spread(mon(11, 0), mon(11, 1), 6.10, 6.20),
                     "schwab")
    return cfg, store


def test_live_final_writes_carry_and_the_next_days_pass_uses_it(tmp_path, caplog):
    from tests.books.test_live import FakeTelegram, go
    cfg, store = _desk(tmp_path)
    tg = FakeTelegram()
    go(cfg, store, tg, at(16, 20))
    rows = store.carry(FRI)
    assert [r["key"] for r in rows["t1_follow/10k"]] == [LKEY]
    assert rows["t1_follow/10k"][0]["prev_pnl"] == pytest.approx(27.50)
    card = "\n".join(t for k, t in store.outbox(FRI) if "|scorecard|" in k)
    assert "t1_follow: 1 open, +$27.50" in card
    go(cfg, store, tg, at(16, 20))                   # idempotent re-run
    assert store.carry(FRI) == rows
    n0 = len(tg.sent)
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, mon(11, 5))
    assert "carry missing" not in caplog.text
    new = tg.sent[n0:]
    assert any(m.startswith("[t1_follow/10k] channel exit SPX 7410/7430C @6.20 11:00 ET")
               for m in new)
    assert not any("filled" in m for m in new)
    assert any(k.startswith(f"2026-12-07|t1_follow/10k|{LKEY}|exit|")
               for k in store.sent_keys("2026-12-07|"))


def test_live_pass_without_the_previous_final_warns_once_and_runs(tmp_path, caplog):
    from tests.books.test_live import FakeTelegram, go
    cfg, store = _desk(tmp_path)
    tg = FakeTelegram()
    with caplog.at_level(logging.WARNING):
        go(cfg, store, tg, mon(11, 5))
        go(cfg, store, tg, mon(11, 6))
    assert caplog.text.count("carry missing for 2026-12-04") == 1
    # ran without carry: the Monday exit links nothing
    assert not any("channel exit" in m for m in tg.sent)


def test_report_chain_over_two_days_equals_the_live_hand_over(tmp_path, monkeypatch):
    from desk.books.report import main, render, replay_sections
    from tests.books.test_live import settings
    cfg, store = _desk(tmp_path)
    store.conn.close()
    other = tmp_path / "copy"
    other.mkdir()
    shutil.copy(cfg.BOOKS_DB_PATH, other / "books.db")
    monkeypatch.setenv("FOLLOW_CHANNEL", T1)
    monkeypatch.setenv("RC_CHANNEL", "")
    out = tmp_path / "rep" / "chain.md"
    assert main(["--chain", "2026-12-04", "2026-12-07", "--books-db", cfg.BOOKS_DB_PATH,
                 "--channels-db", cfg.CHANNELS_DB_PATH, "--out", str(out),
                 "--channels", "t1"]) == 0
    chained = (tmp_path / "rep" / "books-2026-12-07.md").read_text()
    assert (tmp_path / "rep" / "books-2026-12-04.md").exists()
    # the live hand-over on the copy: Friday's final writes the carry, Monday replays with it
    cfg2 = settings(other)
    cfg2.CHANNELS_DB_PATH = cfg.CHANNELS_DB_PATH
    cfg2.RC_CHANNEL = ""
    s2 = BooksStore(other / "books.db")
    live._final(at(16, 20), FRI, cfg2, s2, cfg.CHANNELS_DB_PATH, set())
    a = BooksStore(cfg.BOOKS_DB_PATH)
    assert a.carry(FRI) == s2.carry(FRI) and s2.carry(FRI)
    sections = replay_sections(s2, cfg.CHANNELS_DB_PATH, MON, cfg2, ["t1"])
    assert render(MON, sections) == chained
    [t] = sections[0][2]["t1_follow/10k"].trades
    assert t.reason == "channel_exit" and t.prev_pnl == pytest.approx(27.50)
    # --no-carry: Monday without Friday's positions
    out2 = tmp_path / "rep2" / "m.md"
    assert main(["--day", "2026-12-07", "--no-carry", "--books-db", cfg.BOOKS_DB_PATH,
                 "--channels-db", cfg.CHANNELS_DB_PATH, "--out", str(out2),
                 "--channels", "t1"]) == 0
    assert "| t1_follow/10k | 0 | 0 | 0 | 0.00 |" in out2.read_text()
    a.conn.close()
    s2.conn.close()


def test_store_carry_upserts_per_day_and_account():
    s = BooksStore(":memory:")
    s.put_carry(FRI, "a/1k", [{"key": "k1", "x": 1}, {"key": "k2", "x": 2}])
    s.put_carry(FRI, "b/1k", [{"key": "k1", "x": 3}])
    s.put_carry(FRI, "a/1k", [{"key": "k2", "x": 5}])
    assert s.carry(FRI) == {"a/1k": [{"key": "k2", "x": 5}], "b/1k": [{"key": "k1", "x": 3}]}
    assert s.carry(MON) == {}


# --- fix round 1: event-driven pre-open clock, per-account exit links, restored urgent close ----
SUN = date(2026, 12, 6)


def _weekend(monkeypatch, event_driven):
    """Friday: follow and disciplined enter for Monday; the follow exit limit 7.20 works at the
    close (the disciplined book's Friday has no exit). Friday 16:05 an after-close message
    and 20:00 an after-close entry for Monday (no quotes: its second window opens Monday).
    Sunday's overnight session: 20:30 mid 7.35 (no fill), 21:00:07 mid 7.10 (the limit
    fills), 22:00:03 the disciplined stop (an urgent close that fills only at Monday's open)."""
    import desk.books.replay as R
    monkeypatch.setattr(R, "PREOPEN_EVENT_DRIVEN", event_driven)
    books = lambda: [follow(), disc()]      # noqa: E731
    fri = friday([follow()], FRI_ENTRY_Q + mon_spread(at(11, 0), at(16, 0), 7.20, 7.25),
                 [ev(2, EXIT, at(11, 0))])
    fri.update(friday([disc()]))        # the disciplined position, no Friday exit
    quotes = (mon_spread(mon(20, 30, day=SUN), mon(20, 30, 20, day=SUN), 7.30, 7.40)
              + mon_spread(mon(21, 0, 7, day=SUN), mon(21, 0, 30, day=SUN), 7.05, 7.15)
              + mon_spread(mon(22, 0, 3, day=SUN), mon(22, 0, 9, day=SUN), 14.50, 14.70)
              + mon_spread(mon(9, 30), mon(9, 31), 14.50, 14.70))
    events = [ev(8, "market recap, no trade", at(16, 5)), ev(9, ENTRY_12_7, at(20, 0))]
    n = [0]
    real = R._fill_step

    def counting(ctx, now):
        n[0] += 1
        real(ctx, now)
    monkeypatch.setattr(R, "_fill_step", counting)
    _, res = later(MON, books(), carried_of(fri), events, quotes)
    return res, n[0]


def test_preopen_clock_skips_idle_seconds_with_results_identical_to_every_second(monkeypatch):
    fast, ticks = _weekend(monkeypatch, True)
    slow, every = _weekend(monkeypatch, False)
    assert fast == slow
    f = fast["t1_follow/unlimited"]
    [t] = [t for t in f.trades if t.key == KEY]
    assert (t.reason, t.exit, t.closed_at) == ("channel_exit_limit", 7.20, mon(21, 0, 7, day=SUN))
    assert ("T1:9:9:0", ("entry_second_window",)) in codes(f)
    [d] = [t for t in fast["t1_disciplined/10k"].trades if t.key == KEY]
    assert (d.reason, d.closed_at) == ("stop", mon(9, 30))
    # the Friday 20:00 entry is decided at Monday's 09:30 open (R42 amended 2026-12-08)
    assert [t.opened_at for t in fast["t1_disciplined/10k"].trades if t.key != KEY] \
        in ([], [mon(9, 30, 2)], [mon(9, 30)])
    assert every > 200_000 and ticks < every // 10


def test_an_exit_flag_of_one_account_keeps_the_link_for_another():
    fri = friday([follow(), FollowBook("10k")])
    carried = carried_of(fri)
    carried["t1_follow/unlimited"][0]["book"]["channel_exited"] = True
    exit_q = mon_spread(mon(11, 0), mon(11, 1), 6.10, 6.20)
    _, res = later(MON, [follow(), FollowBook("10k")], carried, [ev(2, EXIT, mon(11, 0))], exit_q)
    [t] = res["t1_follow/10k"].trades
    assert (t.reason, t.closed_at) == ("channel_exit", mon(11, 0, 2))
    # every holder flagged: no link
    carried["t1_follow/10k"][0]["book"]["channel_exited"] = True
    _, res = later(MON, [follow(), FollowBook("10k")], carried, [ev(2, EXIT, mon(11, 0))], exit_q)
    assert res["t1_follow/10k"].trades[0].closed_at is None
    assert ("T1:2:2:0", ("exit_unlinked",)) in codes(res["t1_follow/10k"])


def test_restored_disciplined_urgent_close_works_to_the_expiry_settlement():
    # the stop at 15:59:59 Friday cannot fill after 16:00: its urgent close is carried
    fri = friday([disc()], FRI_ENTRY_Q + mon_spread(at(15, 59, 59), at(16, 0), 14.50, 14.70))
    [row] = fri["t1_disciplined/10k"].carry
    assert row["close"]["reason"] == "stop"
    assert row["close"]["deadline"] == settlement_time(FRI).astimezone(timezone.utc).isoformat()
    _, res = later(MON, [disc()], carried_of(fri),
                   quotes=mon_spread(mon(10, 0), mon(10, 1), 14.50, 14.70))
    [t] = res["t1_disciplined/10k"].trades
    # filled Monday: the restored order works to Monday's settlement, not Friday's
    assert (t.reason, t.closed_at, t.exit) == ("stop", mon(10, 0), 14.70)


def test_next_seen_is_the_first_observation_after_a_time_on_both_sources():
    from desk.books.replay import SqliteQuoteSource
    q = mon_spread(mon(9, 0), mon(9, 0, 2), 7.0, 7.1) + mon_spread(mon(9, 5), mon(9, 5), 7.0, 7.1)
    syms = sorted({x.symbol for x in q})
    store = BooksStore(":memory:")
    store.add_quotes(q, "schwab")
    for src in (ListQuoteSource(q), SqliteQuoteSource(store.conn, mon(8, 0), mon(16, 15))):
        assert src.next_seen(syms, mon(8, 0)) == mon(9, 0)
        assert src.next_seen(syms, mon(9, 0, 2)) == mon(9, 5)
        assert src.next_seen(syms, mon(9, 5)) is None
        assert src.next_seen(["nope"], mon(8, 0)) is None
