import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from desk import runner
from desk.config import Settings
from desk.journal import Journal
from desk.models import OptionQuote

ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 11, 3, 10, 15, tzinfo=ET)
EXP = date(2026, 12, 11)
SHORT = "SPY261211P00640000"
LONG = "SPY261211P00639000"


def oq(symbol, strike, bid, ask, delta, underlying="SPY"):
    return OptionQuote(symbol=symbol, underlying=underlying, expiry=EXP, strike=strike,
                       right="put", bid=bid, ask=ask, delta=delta, iv=0.2, open_interest=500)


def entry_chain(underlying="SPY"):
    s = f"{underlying}261211P00640000"
    l = f"{underlying}261211P00639000"
    return [oq(s, 640.0, 0.80, 0.84, -0.20, underlying), oq(l, 639.0, 0.50, 0.54, -0.17, underlying)]


class FakeClient:
    def __init__(self, *, is_open=True, closes=None, chains=None, orders=None, open_orders=(),
                 submit_result="auto"):
        self._clock = {"is_open": is_open} if is_open is not None else None
        self._closes = closes if closes is not None else [500.0 + i for i in range(80)]
        self.chains = chains if chains is not None else {}
        self.orders = orders or {}
        self._open_orders = list(open_orders) if open_orders is not None else None
        self.submit_result = submit_result
        self.submitted = []
        self.cancelled = []
        self.cancel_sets = {}
        self.chain_calls = []
        self.held = []

    def clock(self):
        return self._clock

    def daily_closes(self, underlying, days=80):
        assert days == 80
        return self._closes

    def option_chain(self, underlying, right, exp_from, exp_to):
        self.chain_calls.append((underlying, right, exp_from, exp_to))
        return self.chains.get(underlying)

    def open_orders(self):
        return self._open_orders

    def submit_spread(self, legs, limit_price, is_credit, client_order_id):
        self.submitted.append({"legs": legs, "limit": limit_price, "is_credit": is_credit,
                               "cid": client_order_id})
        if self.submit_result == "auto":
            oid = f"ord{len(self.submitted)}"
            self.orders[oid] = {"id": oid, "status": "new", "client_order_id": client_order_id,
                                "limit_price": str(limit_price if not is_credit else -limit_price),
                                "submitted_at": NOW.isoformat()}
            return self.orders[oid]
        return self.submit_result

    def get_order(self, order_id):
        return self.orders.get(order_id)

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        if order_id in self.cancel_sets:
            self.orders[order_id]["status"] = self.cancel_sets[order_id]
        return True

    def positions(self):
        return self.held


@pytest.fixture
def j():
    return Journal(":memory:")


@pytest.fixture
def settings():
    return Settings(_env_file=None, ALPACA_API_KEY="k", ALPACA_API_SECRET="s", UNIVERSE=["SPY"])


class Outbox(list):
    def __call__(self, text):
        self.append(text)
        return True


def ideas(j):
    return [dict(r) for r in j.conn.execute("select * from ideas order by id")]


def positions(j):
    return [dict(r) for r in j.conn.execute("select * from positions order by id")]


def scan(j, settings, client, out):
    return runner.scan_once(NOW, settings=settings, client=client, journal=j, send=out)


def manage(j, settings, client, out, now=NOW):
    return runner.manage_once(now, settings=settings, client=client, journal=j, send=out)


# ---------------- scan ----------------

def test_scan_does_nothing_when_market_closed(j, settings):
    c, out = FakeClient(is_open=False, chains={"SPY": entry_chain()}), Outbox()
    assert scan(j, settings, c, out) == []
    assert ideas(j) == [] and c.submitted == [] and out == []
    c2 = FakeClient(is_open=None, chains={"SPY": entry_chain()})
    assert scan(j, settings, c2, out) == [] and ideas(j) == []


def test_scan_takes_allowed_idea(j, settings):
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    ids = scan(j, settings, c, out)
    assert len(ids) == 1
    [row] = ideas(j)
    assert row["decision"] == "taken" and row["entry_order_id"] == "ord1"
    [sub] = c.submitted
    assert sub["cid"] == f"desk-v0-{ids[0]}" and sub["limit"] == 0.29 and sub["is_credit"] is True
    assert sub["legs"] == [
        {"symbol": SHORT, "side": "sell", "ratio_qty": "1", "position_intent": "sell_to_open"},
        {"symbol": LONG, "side": "buy", "ratio_qty": "1", "position_intent": "buy_to_open"}]
    [p] = positions(j)
    assert p["status"] == "pending" and p["entry_order_id"] == "ord1" and p["idea_id"] == ids[0]
    assert len(out) == 1 and "SELL 2026-12-11 640P" in out[0]
    assert c.chain_calls == [("SPY", "put", date(2026, 12, 3), date(2026, 12, 18))]


def test_scan_bear_uses_calls(j, settings):
    c = FakeClient(closes=[600.0 - i for i in range(80)], chains={"SPY": []})
    scan(j, settings, c, Outbox())
    assert c.chain_calls[0][1] == "call"
    [row] = ideas(j)
    assert row["decision"] == "skipped" and json.loads(row["reasons_json"]) == ["no_expiry_in_window"]


def test_scan_skips_no_trend_without_alert(j, settings):
    c, out = FakeClient(closes=[500.0] * 80, chains={"SPY": entry_chain()}), Outbox()
    ids = scan(j, settings, c, out)
    [row] = ideas(j)
    assert ids == [row["id"]]
    assert row["decision"] == "skipped" and json.loads(row["reasons_json"]) == ["no_trend"]
    assert out == [] and c.submitted == [] and c.chain_calls == []


def test_scan_skips_when_chain_unavailable(j, settings):
    c, out = FakeClient(chains={}), Outbox()
    scan(j, settings, c, out)
    [row] = ideas(j)
    assert row["decision"] == "skipped" and json.loads(row["reasons_json"]) == ["chain_unavailable"]
    assert out == []


def test_scan_logs_blocked_idea_and_sends_no_order(j, settings):
    # Realised loss today of $80 trips the daily loss limit.
    iid = j.log_idea(None, underlying="IWM", decision="taken", reasons=[])
    p = j.add_pending(iid, "old")
    j.mark_open(p, 0.30, NOW)
    j.mark_closing(p, "oldx", "stop")
    j.mark_closed(p, 1.10, NOW, -80.0)
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    ids = scan(j, settings, c, out)
    row = ideas(j)[-1]
    assert ids == [row["id"]]
    assert row["decision"] == "blocked" and "daily_loss_limit" in json.loads(row["reasons_json"])
    assert c.submitted == []
    assert len(out) == 1 and "daily_loss_limit" in out[0] and "SPY" in out[0]


def test_scan_skips_underlying_with_open_broker_order(j, settings):
    order = {"id": "b7", "client_order_id": "desk-v0-7", "status": "new",
             "legs": [{"symbol": SHORT}, {"symbol": LONG}]}
    c, out = FakeClient(chains={"SPY": entry_chain()}, open_orders=[order]), Outbox()
    scan(j, settings, c, out)
    [row] = ideas(j)
    assert row["decision"] == "blocked"
    assert json.loads(row["reasons_json"]) == ["duplicate_underlying"]
    assert c.submitted == [] and len(out) == 1


def test_scan_ignores_non_desk_and_other_underlying_orders(j, settings):
    orders = [{"id": "a", "client_order_id": "manual-1", "legs": [{"symbol": SHORT}]},
              {"id": "b", "client_order_id": "desk-v0-3", "legs": [{"symbol": "QQQ261211P00500000"}]}]
    c = FakeClient(chains={"SPY": entry_chain()}, open_orders=orders)
    scan(j, settings, c, Outbox())
    assert ideas(j)[0]["decision"] == "taken"


def test_scan_blocks_when_open_orders_unreachable(j, settings):
    c = FakeClient(chains={"SPY": entry_chain()}, open_orders=None)
    scan(j, settings, c, Outbox())
    [row] = ideas(j)
    assert row["decision"] == "blocked" and "duplicate_underlying" in json.loads(row["reasons_json"])
    assert c.submitted == []


def test_scan_blocks_on_journal_position(j, settings):
    c = FakeClient(chains={"SPY": entry_chain()})
    scan(j, settings, c, Outbox())
    scan(j, settings, c, Outbox())  # second scan: pending SPY position exists
    assert [r["decision"] for r in ideas(j)] == ["taken", "blocked"]
    assert len(c.submitted) == 1


def test_scan_submit_failure_keeps_idea_unpositioned(j, settings):
    c, out = FakeClient(chains={"SPY": entry_chain()}, submit_result=None), Outbox()
    ids = scan(j, settings, c, out)
    [row] = ideas(j)
    assert ids == [row["id"]]
    assert row["decision"] == "blocked" and json.loads(row["reasons_json"]) == ["submit_failed"]
    assert positions(j) == []
    assert len(out) == 1 and "submit_failed" in out[0]


# ---------------- manage ----------------

def open_position(j, entry=0.30):
    from tests.test_alerts import idea
    iid = j.log_idea(idea(), underlying="SPY", decision="taken", reasons=[], order_id="e1")
    p = j.add_pending(iid, "e1")
    j.mark_open(p, entry, NOW - timedelta(days=3))
    return iid, p


def quotes(short_bid, short_ask, long_bid, long_ask):
    return {"SPY": [oq(SHORT, 640.0, short_bid, short_ask, -0.4),
                    oq(LONG, 639.0, long_bid, long_ask, -0.35)]}


def test_manage_places_stop_exit(j, settings):
    iid, p = open_position(j)
    c, out = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22)), Outbox()  # debit mid 0.62
    manage(j, settings, c, out)
    [sub] = c.submitted
    assert sub["limit"] == 0.63 and sub["is_credit"] is False
    assert sub["cid"] == f"desk-v0-{iid}-x1"
    assert sub["legs"] == [
        {"symbol": SHORT, "side": "buy", "ratio_qty": "1", "position_intent": "buy_to_close"},
        {"symbol": LONG, "side": "sell", "ratio_qty": "1", "position_intent": "sell_to_close"}]
    [row] = positions(j)
    assert row["status"] == "closing" and row["exit_reason"] == "stop"
    assert row["exit_order_id"] == "ord1" and row["last_mark"] == 0.62
    assert len(out) == 1 and "stop" in out[0] and "$0.63" in out[0]
    assert c.chain_calls == [("SPY", "put", EXP, EXP)]


def test_manage_market_closed_does_nothing(j, settings):
    open_position(j)
    c = FakeClient(is_open=False, chains=quotes(0.80, 0.84, 0.18, 0.22))
    manage(j, settings, c, Outbox())
    assert c.submitted == [] and positions(j)[0]["status"] == "open"


def test_manage_no_exit_only_updates_mark(j, settings):
    open_position(j)
    c, out = FakeClient(chains=quotes(0.60, 0.64, 0.30, 0.34)), Outbox()  # mid 0.30
    manage(j, settings, c, out)
    assert c.submitted == [] and out == []
    assert positions(j)[0]["last_mark"] == 0.30 and positions(j)[0]["status"] == "open"


def test_manage_missing_quote_skips_position(j, settings):
    open_position(j)
    c = FakeClient(chains={"SPY": [oq(SHORT, 640.0, 0.80, 0.84, -0.4)]})
    manage(j, settings, c, Outbox())
    assert c.submitted == [] and positions(j)[0]["status"] == "open"
    kinds = [r["kind"] for r in j.conn.execute("select kind from events")]
    assert "quotes_missing" in kinds


def test_manage_exit_submit_failure_retries_with_new_id(j, settings):
    iid, p = open_position(j)
    c, out = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22), submit_result=None), Outbox()
    manage(j, settings, c, out)
    assert positions(j)[0]["status"] == "open" and out == []
    manage(j, settings, c, out)
    assert [s["cid"] for s in c.submitted] == [f"desk-v0-{iid}-x1", f"desk-v0-{iid}-x2"]


def test_manage_adopts_existing_exit_order_instead_of_duplicating(j, settings):
    iid, p = open_position(j)
    existing = {"id": "xo", "client_order_id": f"desk-v0-{iid}-x1", "status": "new",
                "legs": [{"symbol": SHORT}, {"symbol": LONG}]}
    c = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22), open_orders=[existing],
                   orders={"xo": existing})
    manage(j, settings, c, Outbox())
    assert c.submitted == []
    row = positions(j)[0]
    assert row["status"] == "closing" and row["exit_order_id"] == "xo"


def closing_position(j, age_min, status="new", limit="0.63"):
    iid, p = open_position(j)
    j.mark_closing(p, "x1", "stop")
    order = {"id": "x1", "status": status, "limit_price": limit,
             "submitted_at": (NOW - timedelta(minutes=age_min)).astimezone(timezone.utc)
             .isoformat().replace("+00:00", "Z")}
    return iid, p, order


def test_manage_stale_exit_cancels_and_resubmits_capped(j, settings):
    iid, p, order = closing_position(j, age_min=11, limit="0.63")
    # natural = 0.84 - 0.20 = 0.64 caps 0.63 + 0.02 = 0.65
    c, out = FakeClient(chains=quotes(0.80, 0.84, 0.20, 0.24), orders={"x1": order}), Outbox()
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, out)
    assert c.cancelled == ["x1"]
    [sub] = c.submitted
    assert sub["limit"] == 0.64 and sub["is_credit"] is False
    assert sub["cid"] == f"desk-v0-{iid}-x1"
    row = positions(j)[0]
    assert row["status"] == "closing" and row["exit_order_id"] == "ord1"
    assert row["exit_reason"] == "stop"


def test_manage_stale_exit_bumps_by_two_cents(j, settings):
    iid, p, order = closing_position(j, age_min=15, limit="0.63")
    c = FakeClient(chains=quotes(0.80, 0.84, 0.10, 0.14), orders={"x1": order})  # natural 0.74
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, Outbox())
    assert c.submitted[0]["limit"] == 0.65


def test_manage_stale_exit_waits_for_cancel_confirmation(j, settings):
    iid, p, order = closing_position(j, age_min=11)
    c = FakeClient(chains=quotes(0.80, 0.84, 0.20, 0.24), orders={"x1": order})
    c.cancel_sets["x1"] = "pending_cancel"
    manage(j, settings, c, Outbox())
    assert c.cancelled == ["x1"] and c.submitted == []
    row = positions(j)[0]
    assert row["status"] == "closing" and row["exit_order_id"] == "x1"


def test_manage_fresh_exit_not_touched(j, settings):
    iid, p, order = closing_position(j, age_min=5)
    c = FakeClient(chains=quotes(0.80, 0.84, 0.20, 0.24), orders={"x1": order})
    manage(j, settings, c, Outbox())
    assert c.cancelled == [] and c.submitted == []


def test_manage_stale_exit_resubmit_failure_reverts_to_open(j, settings):
    iid, p, order = closing_position(j, age_min=11)
    c = FakeClient(chains=quotes(0.80, 0.84, 0.20, 0.24), orders={"x1": order},
                   submit_result=None)
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, Outbox())
    row = positions(j)[0]
    assert row["status"] == "open" and row["exit_order_id"] is None


# ---------------- nightly / jobs ----------------

def test_nightly_sends_mismatches_and_daily(j, settings):
    open_position(j)
    j.conn.execute("update ideas set created_at='2026-11-03T15:00:00+00:00'")
    c, out = FakeClient(is_open=False), Outbox()
    c.held = [{"symbol": SHORT, "qty": "-1"}]
    runner.nightly(NOW.replace(hour=16, minute=30), settings=settings, client=c, journal=j,
                   send=out)
    assert len(out) == 2
    assert "mismatch" in out[0].lower() and LONG in out[0]
    assert "Open positions: 1" in out[1] and "taken 1" in out[1]


def test_nightly_no_mismatch_sends_only_daily(j, settings):
    c, out = FakeClient(is_open=False), Outbox()
    runner.nightly(NOW, settings=settings, client=c, journal=j, send=out)
    assert len(out) == 1 and "Equity" in out[0]


def test_run_job_catches_and_records_errors(j, caplog):
    def boom(now, **kw):
        raise KeyError("filled_avg_price")

    assert runner.run_job("manage", boom, journal=j) is None
    [ev] = [dict(r) for r in j.conn.execute("select * from events where kind='job_error'")]
    payload = json.loads(ev["payload_json"])
    assert payload["job"] == "manage" and payload["error"] == "KeyError"


def test_build_scheduler_jobs():
    sched = runner.build_scheduler(lambda: None, lambda: None, lambda: None)
    jobs = {jb.id: jb for jb in sched.get_jobs()}
    assert set(jobs) == {"scan", "manage", "nightly"}
    start = datetime(2026, 11, 3, 0, 0, tzinfo=ET)  # Tuesday

    def fires(job, n):
        t, out = start, []
        for _ in range(n):
            t = job.trigger.get_next_fire_time(None, t)
            out.append(t.strftime("%a %H:%M"))
            t = t + timedelta(seconds=1)
        return out

    assert fires(jobs["scan"], 3) == ["Tue 10:15", "Tue 14:30", "Wed 10:15"]
    assert fires(jobs["nightly"], 4) == ["Tue 16:30", "Wed 16:30", "Thu 16:30", "Fri 16:30"]
    m = fires(jobs["manage"], 77)
    assert m[0] == "Tue 09:35" and m[4] == "Tue 09:55" and m[5] == "Tue 10:00"
    assert m[76] == "Tue 15:55"
    assert jobs["manage"].trigger.get_next_fire_time(
        None, datetime(2026, 11, 3, 15, 56, tzinfo=ET)).strftime("%a %H:%M") == "Wed 09:35"
    assert jobs["nightly"].trigger.get_next_fire_time(
        None, datetime(2026, 11, 7, 0, 0, tzinfo=ET)).strftime("%a") == "Mon"
    for jb in jobs.values():
        assert jb.coalesce is True and jb.max_instances == 1 and jb.misfire_grace_time == 300


def test_ideas_on_counts_by_decision(j):
    j.log_idea(None, underlying="SPY", decision="skipped", reasons=["no_trend"])
    j.log_idea(None, underlying="QQQ", decision="skipped", reasons=["no_trend"])
    j.log_idea(None, underlying="IWM", decision="blocked", reasons=["kill_switch"])
    j.conn.execute("update ideas set created_at='2026-11-04T03:00:00+00:00' where underlying='IWM'")
    # 03:00 UTC Nov 4 = 22:00 ET Nov 3
    j.conn.execute("update ideas set created_at='2026-11-03T15:00:00+00:00' where underlying!='IWM'")
    assert j.ideas_on(date(2026, 11, 3)) == {"taken": 0, "blocked": 1, "skipped": 2}
    assert j.ideas_on(date(2026, 11, 4)) == {"taken": 0, "blocked": 0, "skipped": 0}
