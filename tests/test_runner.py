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
LONG5 = "SPY261211P00635000"  # v0.2 entries are 5 wide


def oq(symbol, strike, bid, ask, delta, underlying="SPY"):
    return OptionQuote(symbol=symbol, underlying=underlying, expiry=EXP, strike=strike,
                       right="put", bid=bid, ask=ask, delta=delta, iv=0.2, open_interest=500)


def entry_chain(underlying="SPY"):
    s = f"{underlying}261211P00640000"
    l = f"{underlying}261211P00635000"
    return [oq(s, 640.0, 1.80, 1.84, -0.20, underlying), oq(l, 635.0, 0.90, 0.94, -0.12, underlying)]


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
        self.by_cid = {}
        self.lookup_down = False
        self.lookups = []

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
        if not getattr(self, "cancel_ok", True):
            return False
        if order_id in self.cancel_sets:
            self.orders[order_id]["status"] = self.cancel_sets[order_id]
        return True

    def positions(self):
        return self.held

    def get_order_by_client_id(self, cid):
        self.lookups.append(cid)
        if self.lookup_down:
            return None
        for o in self.orders.values():
            if o.get("client_order_id") == cid:
                return o
        return self.by_cid.get(cid, {})


@pytest.fixture
def j():
    return Journal(":memory:")


@pytest.fixture
def settings():
    return Settings(_env_file=None, ALPACA_API_KEY="k", ALPACA_API_SECRET="s", UNIVERSE=["SPY"],
                    EARNINGS_CSV="/nonexistent/earnings.csv")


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
    assert sub["cid"] == f"desk-v0.2-{j.salt}-{ids[0]}" and sub["limit"] == 0.89 and sub["is_credit"] is True
    assert sub["legs"] == [
        {"symbol": SHORT, "side": "sell", "ratio_qty": "1", "position_intent": "sell_to_open"},
        {"symbol": LONG5, "side": "buy", "ratio_qty": "1", "position_intent": "buy_to_open"}]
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
    # Realised loss today of $1,300 trips the 5%-of-equity daily loss limit ($25k book).
    iid = j.log_idea(None, underlying="IWM", decision="taken", reasons=[])
    p = j.add_pending(iid, "old")
    j.mark_open(p, 0.30, NOW)
    j.mark_closing(p, "oldx", "stop")
    j.mark_closed(p, 1.10, NOW, -1300.0)
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    ids = scan(j, settings, c, out)
    row = ideas(j)[-1]
    assert ids == [row["id"]]
    assert row["decision"] == "blocked" and "daily_loss_limit" in json.loads(row["reasons_json"])
    assert c.submitted == []
    assert len(out) == 1 and "daily_loss_limit" in out[0] and "SPY" in out[0]


def test_scan_skips_underlying_with_open_broker_order(j, settings):
    order = {"id": "b7", "client_order_id": f"desk-v0.2-{j.salt}-7", "status": "new", "order_class": "mleg",
             "symbol": "", "legs": [{"symbol": SHORT, "side": "sell"},
                                    {"symbol": LONG, "side": "buy"}]}
    c, out = FakeClient(chains={"SPY": entry_chain()}, open_orders=[order]), Outbox()
    scan(j, settings, c, out)
    [row] = ideas(j)
    assert row["decision"] == "blocked"
    assert json.loads(row["reasons_json"]) == ["strike_overlap"]  # broker order uses the 640P
    assert c.submitted == [] and out == []  # per-ticker blocks are logged, not alerted


def test_scan_ignores_non_desk_and_other_underlying_orders(j, settings):
    orders = [{"id": "a", "client_order_id": "manual-1", "legs": [{"symbol": SHORT}]},
              {"id": "b", "client_order_id": f"desk-v0.2-{j.salt}-3", "legs": [{"symbol": "QQQ261211P00500000"}]}]
    c = FakeClient(chains={"SPY": entry_chain()}, open_orders=orders)
    scan(j, settings, c, Outbox())
    assert ideas(j)[0]["decision"] == "taken"


def test_scan_blocks_when_open_orders_unreachable(j, settings):
    c = FakeClient(chains={"SPY": entry_chain()}, open_orders=None)
    scan(j, settings, c, Outbox())
    [row] = ideas(j)
    assert row["decision"] == "blocked" and json.loads(row["reasons_json"]) == ["broker_unreachable"]
    assert c.submitted == []


def test_scan_blocks_second_trade_on_same_strikes(j, settings):
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    scan(j, settings, c, out)
    scan(j, settings, c, out)  # second scan: pending SPY position already uses 640/635
    assert [r["decision"] for r in ideas(j)] == ["taken", "blocked"]
    assert json.loads(ideas(j)[1]["reasons_json"]) == ["strike_overlap"]
    assert len(c.submitted) == 1 and len(out) == 1  # only the entry alert


def alt_chain(underlying="SPY"):
    s = f"{underlying}261211P00630000"
    l = f"{underlying}261211P00625000"
    return [oq(s, 630.0, 1.80, 1.84, -0.20, underlying), oq(l, 625.0, 0.90, 0.94, -0.12, underlying)]


def test_scan_takes_second_trade_on_ticker_with_different_strikes(j, settings):
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    scan(j, settings, c, out)
    c.chains["SPY"] = alt_chain()  # a later scan finds different strikes
    scan(j, settings, c, out)
    assert [r["decision"] for r in ideas(j)] == ["taken", "taken"]
    assert [s["legs"][0]["symbol"] for s in c.submitted] == [SHORT, "SPY261211P00630000"]


def test_scan_blocks_third_trade_on_ticker_without_alert(j, settings):
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    scan(j, settings, c, out)
    c.chains["SPY"] = alt_chain()
    scan(j, settings, c, out)
    c.chains["SPY"] = [oq("SPY261211P00620000", 620.0, 1.80, 1.84, -0.20),
                       oq("SPY261211P00615000", 615.0, 0.90, 0.94, -0.12)]
    scan(j, settings, c, out)
    assert json.loads(ideas(j)[2]["reasons_json"]) == ["ticker_limit"]
    assert len(c.submitted) == 2 and len(out) == 2  # two entry alerts, no block alert


def test_ticker_count_includes_broker_entry_orders_but_not_exit_orders(j, settings):
    def order(oid, cid, short, long):
        return {"id": oid, "client_order_id": cid, "status": "new",
                "legs": [{"symbol": short}, {"symbol": long}]}
    entries = [order("a", f"desk-v0.2-{j.salt}-1", "SPY261211P00600000", "SPY261211P00595000"),
               order("b", f"desk-v0.2-{j.salt}-2", "SPY261211P00610000", "SPY261211P00605000")]
    c = FakeClient(chains={"SPY": entry_chain()}, open_orders=entries)
    scan(j, settings, c, Outbox())
    assert json.loads(ideas(j)[0]["reasons_json"]) == ["ticker_limit"]
    j2 = Journal(":memory:")
    exits = [order("a", f"desk-v0.2-{j2.salt}-1-x1", "SPY261211P00600000", "SPY261211P00595000"),
             order("b", f"desk-v0.2-{j2.salt}-2-x3", "SPY261211P00610000", "SPY261211P00605000")]
    c2 = FakeClient(chains={"SPY": entry_chain()}, open_orders=exits)
    scan(j2, settings, c2, Outbox())
    assert ideas(j2)[0]["decision"] == "taken"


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
    assert sub["cid"] == f"desk-v0.2-{j.salt}-{iid}-x1"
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
    assert positions(j)[0]["status"] == "open"
    assert len(out) == 1 and "exit submit failed" in out[0] and f"#{iid} SPY" in out[0]
    manage(j, settings, c, out)
    assert [s["cid"] for s in c.submitted] == [f"desk-v0.2-{j.salt}-{iid}-x1",
                                               f"desk-v0.2-{j.salt}-{iid}-x2"]
    assert len(out) == 1  # same ET day: no repeat


def test_manage_adopts_existing_exit_order_instead_of_duplicating(j, settings):
    iid, p = open_position(j)
    j.log_event("exit_submit", {"pos_id": p, "client_order_id": f"desk-v0.2-{j.salt}-{iid}-x1",
                                "limit": 0.63, "reason": "stop"})
    existing = {"id": "xo", "client_order_id": f"desk-v0.2-{j.salt}-{iid}-x1", "status": "new",
                "legs": [{"symbol": SHORT}, {"symbol": LONG}]}
    c = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22), orders={"xo": existing})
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
    assert sub["cid"] == f"desk-v0.2-{j.salt}-{iid}-x1"
    row = positions(j)[0]
    assert row["status"] == "closing" and row["exit_order_id"] == "ord1"
    assert row["exit_reason"] == "stop"


def test_manage_stale_exit_bumps_by_two_cents(j, settings):
    iid, p, order = closing_position(j, age_min=15, limit="0.63")
    # debit mid 0.85 - 0.24 = 0.61 (+0.01 = 0.62) < prev 0.63 + 0.02; natural 0.90 - 0.22 = 0.68
    c = FakeClient(chains=quotes(0.80, 0.90, 0.22, 0.26), orders={"x1": order})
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

    scans = fires(jobs["scan"], 13)  # v0.2: every 30 min, 10:00 through 15:30 ET
    assert scans[:3] == ["Tue 10:00", "Tue 10:30", "Tue 11:00"]
    assert scans[11:] == ["Tue 15:30", "Wed 10:00"]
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


# ---------------- review fixes ----------------

def events(j, kind):
    return [json.loads(r["payload_json"]) for r in
            j.conn.execute("select payload_json from events where kind=? order by id", (kind,))]


def test_scan_entry_reply_lost_but_order_at_broker(j, settings):
    c, out = FakeClient(chains={"SPY": entry_chain()}, submit_result=None), Outbox()
    cid = f"desk-v0.2-{j.salt}-1"
    c.by_cid[cid] = {"id": "late", "status": "accepted", "client_order_id": cid}
    [iid] = scan(j, settings, c, out)
    assert c.lookups == [f"desk-v0.2-{j.salt}-{iid}"]
    row = ideas(j)[0]
    assert row["decision"] == "taken" and row["entry_order_id"] == "late"
    assert json.loads(row["reasons_json"]) == []
    [p] = positions(j)
    assert p["status"] == "pending" and p["entry_order_id"] == "late"
    assert len(out) == 1 and "SELL 2026-12-11 640P" in out[0]


def test_scan_entry_reply_lost_order_rejected_is_submit_failed(j, settings):
    c = FakeClient(chains={"SPY": entry_chain()}, submit_result=None)
    cid = f"desk-v0.2-{j.salt}-1"
    c.by_cid[cid] = {"id": "r", "status": "rejected", "client_order_id": cid}
    scan(j, settings, c, Outbox())
    assert json.loads(ideas(j)[0]["reasons_json"]) == ["submit_failed"] and positions(j) == []


def test_scan_entry_reply_lost_and_lookup_fails_is_unknown(j, settings):
    c, out = FakeClient(chains={"SPY": entry_chain()}, submit_result=None), Outbox()
    c.lookup_down = True
    scan(j, settings, c, out)
    row = ideas(j)[0]
    assert row["decision"] == "blocked" and json.loads(row["reasons_json"]) == ["submit_unknown"]
    assert positions(j) == []
    assert len(out) == 1 and "unknown" in out[0].lower() and "check the broker" in out[0]


def test_scan_blocks_when_broker_holds_option_on_underlying(j, settings):
    c = FakeClient(chains={"SPY": entry_chain()})
    c.held = [{"symbol": "SPY", "qty": "10"}, {"symbol": "QQQ261211P00500000", "qty": "-1"}]
    scan(j, settings, c, Outbox())
    assert ideas(j)[0]["decision"] == "taken"  # SPY stock and QQQ options don't count
    c2 = FakeClient(chains={"SPY": entry_chain()})
    c2.held = [{"symbol": SHORT, "qty": "-1"}]
    j2 = Journal(":memory:")
    scan(j2, settings, c2, Outbox())
    r = ideas(j2)[0]
    assert r["decision"] == "blocked" and json.loads(r["reasons_json"]) == ["strike_overlap"]


def test_scan_blocks_when_positions_unreachable(j, settings):
    c = FakeClient(chains={"SPY": entry_chain()})
    c.held = None
    scan(j, settings, c, Outbox())
    r = ideas(j)[0]
    assert r["decision"] == "blocked" and json.loads(r["reasons_json"]) == ["broker_unreachable"]
    assert c.submitted == []


def test_manage_recovers_lost_exit_reply_then_sync_closes(j, settings):
    iid, p = open_position(j)
    c, out = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22), submit_result=None), Outbox()
    manage(j, settings, c, out)  # exit x1 submitted, reply lost
    assert positions(j)[0]["status"] == "open" and len(c.submitted) == 1
    c.orders["xo"] = {"id": "xo", "status": "filled", "client_order_id": f"desk-v0.2-{j.salt}-{iid}-x1",
                      "filled_avg_price": "0.63", "filled_at": "2026-11-03T15:20:00Z"}
    manage(j, settings, c, out)
    assert len(c.submitted) == 1  # no second exit
    row = positions(j)[0]
    assert row["status"] == "closing" and row["exit_order_id"] == "xo"
    assert row["exit_reason"] == "stop"
    assert len(out) == 2 and "exit submit failed" in out[0]
    assert "recovered" in out[1].lower()
    manage(j, settings, c, out)  # sync closes it
    row = positions(j)[0]
    assert row["status"] == "closed" and row["pnl"] == round((0.30 - 0.63) * 100, 2)
    assert len(c.submitted) == 1


def test_manage_lookup_failure_never_sends_new_exit(j, settings):
    iid, p = open_position(j)
    c, out = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22), submit_result=None), Outbox()
    manage(j, settings, c, out)
    c.lookup_down = True
    c.submit_result = "auto"
    manage(j, settings, c, out)
    assert len(c.submitted) == 1 and positions(j)[0]["status"] == "open"
    assert events(j, "exit_lookup_failed")
    assert len(out) == 1 and "could not be placed" in out[0] and f"#{iid} SPY" in out[0]
    manage(j, settings, c, out)  # same ET day: no second owner alert
    assert len(out) == 1
    nxt = NOW + timedelta(days=1)
    manage(j, settings, c, out, now=nxt)
    assert len(out) == 2 and "broker order lookup failed" in out[1]
    assert len(c.submitted) == 1


def test_manage_terminal_prior_attempt_allows_new_exit(j, settings):
    iid, p = open_position(j)
    c = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22), submit_result=None)
    manage(j, settings, c, Outbox())
    c.by_cid[f"desk-v0.2-{j.salt}-{iid}-x1"] = {"id": "dead", "status": "canceled"}
    c.submit_result = "auto"
    manage(j, settings, c, Outbox())
    assert [s["cid"] for s in c.submitted] == [f"desk-v0.2-{j.salt}-{iid}-x1", f"desk-v0.2-{j.salt}-{iid}-x2"]
    assert positions(j)[0]["status"] == "closing"


@pytest.mark.parametrize("long_bid,long_ask,expect_stop", [(0.21, 0.25, False),
                                                           (0.20, 0.24, True)])
def test_stop_basis_is_idea_credit_mid_not_fill(j, settings, long_bid, long_ask, expect_stop):
    open_position(j, entry=0.29)  # idea credit_mid 0.30 -> alert says stop at $0.60
    c = FakeClient(chains=quotes(0.80, 0.84, long_bid, long_ask))  # debit 0.59 / 0.60
    manage(j, settings, c, Outbox())
    assert (positions(j)[0]["status"] == "closing") is expect_stop


def test_manage_survives_sync_exception(j, settings, monkeypatch):
    open_position(j)

    def boom(journal, client):
        raise KeyError("filled_avg_price")

    monkeypatch.setattr(runner, "sync_orders", boom)
    c = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22))
    manage(j, settings, c, Outbox())
    assert positions(j)[0]["status"] == "closing"
    assert events(j, "job_error")[0]["job"] == "manage:sync"


def test_manage_updates_mark_for_closing_positions(j, settings):
    iid, p, order = closing_position(j, age_min=2)
    c = FakeClient(chains=quotes(0.80, 0.84, 0.30, 0.34), orders={"x1": order})
    manage(j, settings, c, Outbox())
    assert positions(j)[0]["last_mark"] == 0.50


def test_exit_due_but_quotes_missing_alerts_once_per_day(j, settings):
    iid, p = open_position(j)
    late = datetime(2026, 11, 25, 10, 0, tzinfo=ET)  # 16 DTE -> time exit due
    c, out = FakeClient(chains={"SPY": [oq(SHORT, 640.0, 0.80, 0.84, -0.4)]}), Outbox()
    manage(j, settings, c, out, now=late)
    manage(j, settings, c, out, now=late + timedelta(minutes=5))
    assert c.submitted == [] and len(out) == 1
    assert "Exit due" in out[0] and "quotes_missing" in out[0] and "check the broker" in out[0]
    manage(j, settings, c, out, now=late + timedelta(days=1))
    assert len(out) == 2


def test_manage_reprice_submit_failure_alerts_owner(j, settings):
    iid, p, order = closing_position(j, age_min=11)
    c, out = FakeClient(chains=quotes(0.80, 0.84, 0.20, 0.24), orders={"x1": order},
                        submit_result=None), Outbox()
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, out)
    assert positions(j)[0]["status"] == "open"
    assert len(out) == 1 and "exit submit failed" in out[0] and f"#{iid} SPY" in out[0]


class FailingOutbox(list):
    def __call__(self, text):
        self.append(text)
        return False


def test_exit_due_alert_retries_when_send_fails(j, settings):
    iid, p = open_position(j)
    c = FakeClient(chains=quotes(0.80, 0.84, 0.18, 0.22), submit_result=None)
    bad = FailingOutbox()
    manage(j, settings, c, bad)
    assert len(bad) == 1 and events(j, "exit_due_alert") == []
    good = Outbox()
    manage(j, settings, c, good)  # same day, but the earlier alert never went out
    assert len(good) == 1 and len(events(j, "exit_due_alert")) == 1
    manage(j, settings, c, good)
    assert len(good) == 1


# ---------------- final review fixes ----------------

def test_exit_ladder_climbs_across_async_cancels_until_natural_cap(j, settings):
    iid, p = open_position(j)
    # debit mid 0.85 - 0.12 = 0.73 (stop); natural 0.90 - 0.10 = 0.80
    c, out = FakeClient(chains=quotes(0.80, 0.90, 0.10, 0.14)), Outbox()
    t = NOW
    manage(j, settings, c, out, now=t)
    assert [s["limit"] for s in c.submitted] == [0.74]
    for step in range(1, 5):
        oid = positions(j)[0]["exit_order_id"]
        c.cancel_sets[oid] = "pending_cancel"
        t += timedelta(minutes=11)
        manage(j, settings, c, out, now=t)  # stale: cancel requested, not yet confirmed
        assert len(c.submitted) == step and positions(j)[0]["status"] == "closing"
        c.orders[oid]["status"] = "canceled"  # broker confirms asynchronously
        t += timedelta(minutes=5)
        manage(j, settings, c, out, now=t)  # sync reverts; next attempt climbs from journal
        assert len(c.submitted) == step + 1
    assert [s["limit"] for s in c.submitted] == [0.74, 0.76, 0.78, 0.80, 0.80]
    assert [s["cid"][-2:] for s in c.submitted] == ["x1", "x2", "x3", "x4", "x5"]
    # Confirmed-dead attempts are recorded and looked up only once.
    for n in range(1, 5):
        assert c.lookups.count(f"desk-v0.2-{j.salt}-{iid}-x{n}") == 1
    assert len(events(j, "exit_attempt_dead")) == 4
    # One full exit alert for the episode, short reprice lines afterwards.
    assert len(out) == 5 and out[0].startswith("EXIT") and "$0.74" in out[0]
    assert out[1:] == [f"#{iid} SPY exit repriced to ${x} (stop)"
                       for x in ("0.76", "0.78", "0.80", "0.80")]


def test_exit_limit_never_exceeds_spread_width(j, settings):
    iid, p = open_position(j)
    # Deep ITM: debit mid 5.10 - 4.00 = 1.10, natural 1.30, width 1.00.
    c, out = FakeClient(chains=quotes(5.00, 5.20, 3.90, 4.10)), Outbox()
    manage(j, settings, c, out)
    assert [s["limit"] for s in c.submitted] == [1.00]
    oid = positions(j)[0]["exit_order_id"]
    c.cancel_sets[oid] = "canceled"
    manage(j, settings, c, out, now=NOW + timedelta(minutes=11))  # immediate reprice path
    assert [s["limit"] for s in c.submitted] == [1.00, 1.00]
    oid = positions(j)[0]["exit_order_id"]
    c.cancel_sets[oid] = "pending_cancel"
    t = NOW + timedelta(minutes=22)
    manage(j, settings, c, out, now=t)
    c.orders[oid]["status"] = "canceled"
    manage(j, settings, c, out, now=t + timedelta(minutes=5))  # open-flow reprice path
    assert all(s["limit"] <= 1.00 for s in c.submitted) and len(c.submitted) == 3


def test_exit_not_submitted_when_capped_limit_nonpositive(j, settings):
    open_position(j)
    # take profit (debit mid < 0.15) but natural = 0.05 - 0.06 < 0
    c, out = FakeClient(chains=quotes(0.04, 0.05, 0.06, 0.07)), Outbox()
    manage(j, settings, c, out)
    manage(j, settings, c, out, now=NOW + timedelta(minutes=5))  # v0.2: TP confirms on cycle 2
    assert c.submitted == [] and positions(j)[0]["status"] == "open"
    assert events(j, "exit_limit_nonpositive")


def test_stop_with_suspect_quotes_skips_and_alerts_after_three_cycles(j, settings):
    iid, p = open_position(j)
    # short bid 0 and 1.40 wide: debit mid 0.70 - 0.07 = 0.63 looks like a stop
    c, out = FakeClient(chains=quotes(0.00, 1.40, 0.05, 0.09)), Outbox()
    for k in range(2):
        manage(j, settings, c, out, now=NOW + timedelta(minutes=5 * k))
    assert c.submitted == [] and out == []
    assert len(events(j, "quotes_suspect")) == 2
    manage(j, settings, c, out, now=NOW + timedelta(minutes=10))
    assert c.submitted == [] and len(out) == 1
    assert "could not be placed: quotes suspect" in out[0] and f"#{iid} SPY" in out[0]
    manage(j, settings, c, out, now=NOW + timedelta(minutes=15))
    assert len(out) == 1  # once per day


def test_suspect_streak_resets_on_good_quotes(j, settings):
    open_position(j)
    bad, good = quotes(0.00, 1.40, 0.05, 0.09), quotes(0.60, 0.64, 0.30, 0.34)
    c, out = FakeClient(chains=bad), Outbox()
    t = NOW
    for chain in (bad, bad, good, bad, bad):
        c.chains = chain
        manage(j, settings, c, out, now=t)
        t += timedelta(minutes=5)
    assert c.submitted == [] and out == []


def test_take_profit_with_suspect_quotes_is_skipped(j, settings):
    open_position(j)
    # debit mid 0.22 - 0.20 = 0.02 (take profit) but the long leg is 0.40 wide
    c, out = FakeClient(chains=quotes(0.20, 0.24, 0.00, 0.40)), Outbox()
    for k in range(4):
        manage(j, settings, c, out, now=NOW + timedelta(minutes=5 * k))
    assert c.submitted == [] and out == []
    assert events(j, "quotes_suspect")[0]["reason"] == "take_profit"


def test_time_exit_is_not_quote_gated(j, settings):
    open_position(j)
    late = datetime(2026, 11, 25, 10, 0, tzinfo=ET)  # 16 DTE
    c, out = FakeClient(chains=quotes(0.00, 1.40, 0.05, 0.09)), Outbox()
    manage(j, settings, c, out, now=late)
    [sub] = c.submitted
    assert sub["limit"] == 0.64
    assert positions(j)[0]["exit_reason"] == "time_exit"


def test_manage_alerts_entry_filled(j, settings):
    from tests.test_alerts import idea
    iid = j.log_idea(idea(), underlying="SPY", decision="taken", reasons=[], order_id="e1")
    j.add_pending(iid, "e1")
    c = FakeClient(chains=quotes(0.60, 0.64, 0.30, 0.34),
                   orders={"e1": {"id": "e1", "status": "filled", "filled_avg_price": "-0.29",
                                  "filled_at": "2026-11-03T15:00:00Z"}})
    out = Outbox()
    manage(j, settings, c, out)
    assert out == [f"#{iid} SPY paper entry FILLED at $0.29 credit — exits are now managed"]


def test_manage_alerts_entry_cancelled(j, settings):
    from tests.test_alerts import idea
    iid = j.log_idea(idea(), underlying="SPY", decision="taken", reasons=[], order_id="e1")
    j.add_pending(iid, "e1")
    c = FakeClient(orders={"e1": {"id": "e1", "status": "expired"}})
    out = Outbox()
    manage(j, settings, c, out)
    assert out == [f"#{iid} SPY paper entry EXPIRED/CANCELLED unfilled — the bot is not "
                   f"managing this; manage any manual trade yourself from the entry alert"]


def test_manage_alerts_exit_closed(j, settings):
    iid, p, order = closing_position(j, age_min=2)
    order.update(status="filled", filled_avg_price="0.63", filled_at="2026-11-03T15:20:00Z")
    c, out = FakeClient(orders={"x1": order}), Outbox()
    manage(j, settings, c, out)
    assert positions(j)[0]["status"] == "closed"
    assert out == [f"#{iid} SPY closed at $0.63, P&L $-33.00"]


def test_nightly_syncs_late_fill_before_reconcile(j, settings):
    from tests.test_alerts import idea
    iid = j.log_idea(idea(), underlying="SPY", decision="taken", reasons=[], order_id="e1")
    j.add_pending(iid, "e1")
    c = FakeClient(is_open=False,
                   orders={"e1": {"id": "e1", "status": "filled", "filled_avg_price": "-0.29",
                                  "filled_at": "2026-11-03T19:58:00Z"}})
    c.held = [{"symbol": SHORT, "qty": "-1"}, {"symbol": LONG, "qty": "1"}]
    out = Outbox()
    runner.nightly(NOW.replace(hour=16, minute=30), settings=settings, client=c, journal=j,
                   send=out)
    assert positions(j)[0]["status"] == "open"
    assert events(j, "reconcile") == [{"mismatches": []}]
    assert not any("mismatch" in m.lower() for m in out)
    assert "FILLED" in out[0] and "Daily summary" in out[-1]


def test_nightly_summary_survives_sync_and_reconcile_errors(j, settings, monkeypatch):
    def boom(*a, **k):
        raise KeyError("qty")

    monkeypatch.setattr(runner, "sync_orders", boom)
    monkeypatch.setattr(runner, "reconcile", boom)
    out = Outbox()
    runner.nightly(NOW, settings=settings, client=FakeClient(is_open=False), journal=j, send=out)
    assert "Daily summary" in out[-1]
    assert {e["job"] for e in events(j, "job_error")} == {"nightly:sync", "nightly:reconcile"}


def test_block_alert_sent_when_routine_plus_other_reason(j, settings):
    iid = j.log_idea(None, underlying="IWM", decision="taken", reasons=[])
    p = j.add_pending(iid, "old")
    j.mark_open(p, 0.30, NOW)
    j.mark_closing(p, "oldx", "stop")
    j.mark_closed(p, 1.10, NOW, -1300.0)
    c, out = FakeClient(chains={"SPY": entry_chain()}, open_orders=None), Outbox()
    scan(j, settings, c, out)
    reasons = json.loads(ideas(j)[-1]["reasons_json"])
    assert "broker_unreachable" in reasons and "daily_loss_limit" in reasons
    assert len(out) == 1 and "daily_loss_limit" in out[0]


def test_scan_tags_trade_held_through_earnings(j, settings, tmp_path):
    csv = tmp_path / "e.csv"
    csv.write_text("symbol,date\nSPY,2026-12-02\nQQQ,2026-11-20\n")
    settings.EARNINGS_CSV = str(csv)
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    [iid] = scan(j, settings, c, out)
    assert ideas(j)[0]["decision"] == "taken"  # tagged, not blocked
    assert events(j, "earnings_play") == [{"idea_id": iid, "underlying": "SPY",
                                           "earnings": "2026-12-02"}]
    assert "EARNINGS PLAY: reports 2026-12-02" in out[0]


def test_scan_without_earnings_inside_trade_is_untagged(j, settings, tmp_path):
    csv = tmp_path / "e.csv"
    csv.write_text("symbol,date\nSPY,2026-12-20\n")  # after the 12-11 expiry
    settings.EARNINGS_CSV = str(csv)
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    scan(j, settings, c, out)
    assert events(j, "earnings_play") == [] and "EARNINGS" not in out[0]


# ---------------- entry ladder (v0.2) ----------------

def pending_entry(j, settings):
    """Scan places SPY 640/635 at 0.89 credit (mid 0.90, don't chase below 0.85)."""
    c, out = FakeClient(chains={"SPY": entry_chain()}), Outbox()
    [iid] = scan(j, settings, c, out)
    out.clear()
    return iid, c, out


def later(minutes):
    return NOW + timedelta(minutes=minutes)


def test_stale_entry_is_repriced_two_cents_lower(j, settings):
    iid, c, out = pending_entry(j, settings)
    c.cancel_sets["ord1"] = "canceled"
    manage(j, settings, c, out, now=later(11))
    assert c.cancelled == ["ord1"]
    sub = c.submitted[-1]
    assert sub["limit"] == 0.87 and sub["is_credit"] is True
    assert sub["cid"] == f"desk-v0.2-{j.salt}-{iid}-e1"
    assert [leg["position_intent"] for leg in sub["legs"]] == ["sell_to_open", "buy_to_open"]
    [p] = positions(j)
    assert p["status"] == "pending" and p["entry_order_id"] == "ord2"
    assert out == []  # rungs are not alerted; the fill is


def test_fresh_entry_is_left_working(j, settings):
    iid, c, out = pending_entry(j, settings)
    manage(j, settings, c, out, now=later(9))
    assert c.cancelled == [] and len(c.submitted) == 1


def test_entry_ladder_stops_at_dont_chase(j, settings):
    iid, c, out = pending_entry(j, settings)
    c.orders["ord1"]["limit_price"] = "-0.86"
    c.cancel_sets["ord1"] = "canceled"
    manage(j, settings, c, out, now=later(11))
    assert c.submitted[-1]["limit"] == 0.85  # clipped to the floor, not 0.84
    c.orders["ord2"]["submitted_at"] = NOW.isoformat()
    manage(j, settings, c, out, now=later(22))
    assert c.cancelled == ["ord1"] and len(c.submitted) == 2  # at the floor: left working


def test_entry_cancel_unconfirmed_resubmits_next_cycle_without_cancelling_position(j, settings):
    iid, c, out = pending_entry(j, settings)
    manage(j, settings, c, out, now=later(11))  # cancel sent, broker still shows "new"
    assert len(c.submitted) == 1 and positions(j)[0]["status"] == "pending"
    c.orders["ord1"]["status"] = "canceled"
    manage(j, settings, c, out, now=later(16))
    assert positions(j)[0]["status"] == "pending"  # sync left it to the ladder
    assert c.submitted[-1]["limit"] == 0.87 and positions(j)[0]["entry_order_id"] == "ord2"


def test_entry_expired_by_broker_is_still_cancelled(j, settings):
    iid, c, out = pending_entry(j, settings)
    c.orders["ord1"]["status"] = "expired"
    manage(j, settings, c, out, now=later(11))
    assert positions(j)[0]["status"] == "cancelled" and len(c.submitted) == 1
    assert any("EXPIRED/CANCELLED" in m for m in out)


def test_entry_reprice_left_over_from_yesterday_is_dropped(j, settings):
    iid, c, out = pending_entry(j, settings)
    manage(j, settings, c, out, now=later(11))  # cancel unconfirmed
    c.orders["ord1"]["status"] = "canceled"
    manage(j, settings, c, out, now=NOW + timedelta(days=1))
    assert positions(j)[0]["status"] == "cancelled" and len(c.submitted) == 1
    assert any("EXPIRED/CANCELLED" in m for m in out)


def test_entry_resubmit_lost_and_not_at_broker_cancels_position(j, settings):
    iid, c, out = pending_entry(j, settings)
    c.cancel_sets["ord1"] = "canceled"
    c.submit_result = None
    manage(j, settings, c, out, now=later(11))
    assert positions(j)[0]["status"] == "cancelled"
    assert c.lookups[-1] == f"desk-v0.2-{j.salt}-{iid}-e1"
    assert len(out) == 1 and "reprice failed" in out[0]


def test_entry_resubmit_reply_lost_but_order_at_broker_is_adopted(j, settings):
    iid, c, out = pending_entry(j, settings)
    c.cancel_sets["ord1"] = "canceled"
    c.submit_result = None
    cid = f"desk-v0.2-{j.salt}-{iid}-e1"
    c.by_cid[cid] = {"id": "late", "status": "new", "client_order_id": cid}
    manage(j, settings, c, out, now=later(11))
    [p] = positions(j)
    assert p["status"] == "pending" and p["entry_order_id"] == "late" and out == []


# ---------------- take-profit guards (v0.2) ----------------
# open_position: idea credit_mid 0.30 -> take profit at a 0.15 debit, TP cap 0.6 x 0.30 = 0.18.

TP_QUOTES = (0.40, 0.42, 0.26, 0.28)  # debit mid 0.41 - 0.27 = 0.14, legs 2c wide


def test_take_profit_needs_two_consecutive_cycles(j, settings):
    open_position(j)
    c, out = FakeClient(chains=quotes(*TP_QUOTES)), Outbox()
    manage(j, settings, c, out)
    assert c.submitted == [] and positions(j)[0]["status"] == "open"
    manage(j, settings, c, out, now=later(5))
    [sub] = c.submitted
    assert sub["limit"] == 0.15 and positions(j)[0]["exit_reason"] == "take_profit"


def test_take_profit_streak_resets_when_the_mid_bounces(j, settings):
    open_position(j)
    c, out = FakeClient(chains=quotes(*TP_QUOTES)), Outbox()
    manage(j, settings, c, out)
    c.chains = quotes(0.50, 0.52, 0.26, 0.28)  # debit 0.24: no take profit
    manage(j, settings, c, out, now=later(5))
    c.chains = quotes(*TP_QUOTES)
    manage(j, settings, c, out, now=later(10))
    assert c.submitted == []


def test_take_profit_needs_tight_legs(j, settings):
    open_position(j)
    # debit mid 0.41 - 0.27 = 0.14 but the short leg is 12c wide (v0.1's gate allowed 15c)
    c, out = FakeClient(chains=quotes(0.35, 0.47, 0.26, 0.28)), Outbox()
    for k in range(3):
        manage(j, settings, c, out, now=later(5 * k))
    assert c.submitted == []
    assert events(j, "quotes_suspect")[0]["why"] == "short_leg_wide_for_take_profit"


def tp_closing(j, limit):
    iid, p = open_position(j)
    j.log_event("exit_submit", {"pos_id": p, "client_order_id": f"desk-v0.2-{j.salt}-{iid}-x1",
                                "limit": limit, "reason": "take_profit"})
    j.mark_closing(p, "x1", "take_profit")
    order = {"id": "x1", "status": "new", "limit_price": str(limit),
             "client_order_id": f"desk-v0.2-{j.salt}-{iid}-x1",
             "submitted_at": (NOW - timedelta(minutes=11)).isoformat()}
    return iid, p, order


def test_take_profit_ladder_is_capped_below_entry_credit(j, settings):
    iid, p, order = tp_closing(j, 0.17)
    # debit mid 0.35 - 0.21 = 0.14 (still a take profit); natural 0.40 - 0.20 = 0.20 would
    # allow 0.17 + 0.02 = 0.19; the TP cap is 0.18
    c, out = FakeClient(chains=quotes(0.30, 0.40, 0.20, 0.22), orders={"x1": order}), Outbox()
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, out)
    assert c.submitted[-1]["limit"] == 0.18


def test_take_profit_at_cap_is_cancelled_and_position_kept(j, settings):
    iid, p, order = tp_closing(j, 0.18)
    c, out = FakeClient(chains=quotes(0.40, 0.50, 0.20, 0.28), orders={"x1": order}), Outbox()
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, out)
    assert c.cancelled == ["x1"] and c.submitted == []
    assert positions(j)[0]["status"] == "open"
    assert events(j, "take_profit_abandoned") == [{"pos_id": p, "limit": 0.18}]


def test_stop_ladder_is_not_capped_by_take_profit_rule(j, settings):
    iid, p, order = closing_position(j, age_min=11, limit="0.63")
    c, out = FakeClient(chains=quotes(0.80, 0.84, 0.20, 0.24), orders={"x1": order}), Outbox()
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, out)
    assert c.submitted[-1]["limit"] == 0.64


# ---------------- review fixes: stops/time exits never wait on a take profit ----------------

def test_stale_take_profit_exit_turns_into_stop_when_market_moves(j, settings):
    iid, p, order = tp_closing(j, 0.15)
    # debit mid 1.02 - 0.22 = 0.80 >= 2 x 0.30: stop
    c, out = FakeClient(chains=quotes(1.00, 1.04, 0.20, 0.24), orders={"x1": order}), Outbox()
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, out)
    sub = c.submitted[-1]
    assert sub["limit"] == 0.81  # mid 0.80 + 1c, uncapped by the 0.18 TP cap
    row = positions(j)[0]
    assert row["status"] == "closing" and row["exit_reason"] == "stop"


def test_stale_take_profit_exit_is_dropped_when_profit_is_gone(j, settings):
    iid, p, order = tp_closing(j, 0.15)
    c, out = FakeClient(chains=quotes(0.50, 0.52, 0.26, 0.28), orders={"x1": order}), Outbox()
    c.cancel_sets["x1"] = "canceled"  # debit mid 0.24: no longer a take profit
    manage(j, settings, c, out)
    assert c.submitted == [] and positions(j)[0]["status"] == "open"
    assert events(j, "take_profit_abandoned") == [{"pos_id": p, "limit": 0.15}]


IN_TIME_WINDOW = datetime(2026, 11, 25, 10, 15, tzinfo=ET)  # 16 DTE to the 12-11 expiry


def test_loose_take_profit_inside_time_window_becomes_time_exit(j, settings):
    open_position(j)
    # debit mid 0.26 - 0.12 = 0.14 (TP) but the short leg is 12c wide: too loose for a TP
    c, out = FakeClient(chains=quotes(0.20, 0.32, 0.10, 0.14)), Outbox()
    manage(j, settings, c, out, now=IN_TIME_WINDOW)
    [sub] = c.submitted
    assert positions(j)[0]["exit_reason"] == "time_exit"


def test_stale_capped_take_profit_inside_time_window_becomes_time_exit(j, settings):
    iid, p, order = tp_closing(j, 0.18)
    order["submitted_at"] = (IN_TIME_WINDOW - timedelta(minutes=11)).isoformat()
    c, out = FakeClient(chains=quotes(0.30, 0.40, 0.20, 0.22), orders={"x1": order}), Outbox()
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, out, now=IN_TIME_WINDOW)
    assert c.submitted[-1]["limit"] == 0.20  # 0.18 + 0.02, capped at natural, not the TP cap
    assert positions(j)[0]["exit_reason"] == "time_exit"


def test_take_profit_cycles_must_be_back_to_back(j, settings):
    open_position(j)
    c, out = FakeClient(chains=quotes(*TP_QUOTES)), Outbox()
    manage(j, settings, c, out)
    c.chains = {"SPY": []}  # quotes missing for a cycle
    manage(j, settings, c, out, now=later(5))
    c.chains = quotes(*TP_QUOTES)
    manage(j, settings, c, out, now=later(10))
    assert c.submitted == []


def test_take_profit_after_abandon_starts_a_fresh_ladder(j, settings):
    iid, p, order = tp_closing(j, 0.18)
    c, out = FakeClient(chains=quotes(*TP_QUOTES), orders={"x1": order}), Outbox()
    c.cancel_sets["x1"] = "canceled"
    manage(j, settings, c, out)  # at cap, still TP: abandoned
    assert positions(j)[0]["status"] == "open" and c.submitted == []
    manage(j, settings, c, out, now=later(5))
    manage(j, settings, c, out, now=later(10))
    assert c.submitted[-1]["limit"] == 0.15  # mid + 1c, not straight back to the 0.18 cap


# ---------------- review fixes: entry ladder ----------------

def test_entry_resubmit_lookup_unknown_keeps_pending_then_adopts(j, settings):
    iid, c, out = pending_entry(j, settings)
    c.cancel_sets["ord1"] = "canceled"
    c.submit_result = None
    c.lookup_down = True
    manage(j, settings, c, out, now=later(11))
    assert positions(j)[0]["status"] == "pending" and out == []  # unknown: wait, don't drop
    cid = f"desk-v0.2-{j.salt}-{iid}-e1"
    c.lookup_down = False
    c.by_cid[cid] = {"id": "late", "status": "new", "client_order_id": cid}
    manage(j, settings, c, out, now=later(16))
    [p] = positions(j)
    assert p["status"] == "pending" and p["entry_order_id"] == "late"
    assert len(c.submitted) == 2  # no third order


def test_entry_resubmit_lookup_unknown_then_not_found_submits_next_id(j, settings):
    iid, c, out = pending_entry(j, settings)
    c.cancel_sets["ord1"] = "canceled"
    c.submit_result = None
    c.lookup_down = True
    manage(j, settings, c, out, now=later(11))
    c.lookup_down = False
    c.submit_result = "auto"
    manage(j, settings, c, out, now=later(16))  # e1 is a 404: safe to send e2
    assert c.submitted[-1]["cid"] == f"desk-v0.2-{j.salt}-{iid}-e2"
    assert positions(j)[0]["status"] == "pending"


def test_failed_entry_cancel_is_retried_next_cycle(j, settings):
    iid, c, out = pending_entry(j, settings)
    c.cancel_ok = False
    manage(j, settings, c, out, now=later(11))
    assert len(c.submitted) == 1
    c.cancel_ok = True
    c.cancel_sets["ord1"] = "canceled"
    manage(j, settings, c, out, now=later(16))
    assert c.cancelled == ["ord1", "ord1"] and c.submitted[-1]["limit"] == 0.87


def test_entry_reprice_updates_recorded_risk(j, settings):
    iid, c, out = pending_entry(j, settings)
    assert j.open_risk() == 411.0  # (5 - 0.89) x 100
    c.cancel_sets["ord1"] = "canceled"
    manage(j, settings, c, out, now=later(11))
    assert j.open_risk() == 413.0  # (5 - 0.87) x 100
