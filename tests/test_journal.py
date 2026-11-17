import json
from datetime import date, datetime, timezone

import pytest

from desk.journal import Journal
from tests.test_risk import make_idea

T = datetime(2026, 11, 3, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def j():
    return Journal(":memory:")


def new_pos(j, max_loss=70.0, order="o1"):
    iid = j.log_idea(make_idea(max_loss), underlying="SPY", decision="taken", reasons=[], order_id=order)
    return j.add_pending(iid, order)


def test_blocked_idea_is_logged(j):
    iid = j.log_idea(make_idea(80), underlying="SPY", decision="blocked", reasons=["max_loss_over_cap"])
    row = j.conn.execute("select * from ideas where id=?", (iid,)).fetchone()
    assert row["decision"] == "blocked"
    assert json.loads(row["reasons_json"]) == ["max_loss_over_cap"]
    assert row["max_loss"] == 80 and row["rules_version"] == "v0.2"


def test_log_idea_none_and_update(j):
    iid = j.log_idea(None, underlying="QQQ", decision="skipped", reasons=["no_trend"])
    row = j.conn.execute("select * from ideas where id=?", (iid,)).fetchone()
    assert row["underlying"] == "QQQ" and row["max_loss"] is None and row["legs_json"] is None
    j.update_idea(iid, decision="blocked", reasons=["submit_failed"], order_id="x")
    row = j.conn.execute("select * from ideas where id=?", (iid,)).fetchone()
    assert row["decision"] == "blocked" and row["entry_order_id"] == "x"
    assert json.loads(row["reasons_json"]) == ["submit_failed"]


def test_illegal_transition_raises(j):
    p = new_pos(j)
    with pytest.raises(ValueError):
        j.mark_closed(p, 0.1, T, 10.0)
    with pytest.raises(ValueError):
        j.mark_closing(p, "e1", "stop")
    j.mark_open(p, 0.3, T)
    with pytest.raises(ValueError):
        j.mark_cancelled(p)
    j.mark_closing(p, "e1", "stop")
    j.mark_open(p, 0.3, T)  # closing -> open allowed
    j.mark_closing(p, "e2", "stop")
    j.mark_closed(p, 0.1, T, 10.0)
    with pytest.raises(ValueError):
        j.mark_open(p, 0.3, T)


def test_pending_and_open_lists(j):
    p = new_pos(j)
    assert [r["id"] for r in j.pending_positions()] == [p]
    assert j.open_positions() == []
    j.mark_open(p, 0.3, T)
    assert j.pending_positions() == []
    assert [r["id"] for r in j.open_positions()] == [p]
    j.mark_closing(p, "e1", "tp")
    assert [r["id"] for r in j.open_positions()] == [p]  # closing still tracked


def test_equity_and_open_risk(j):
    a = new_pos(j, 50.0, "o1")
    j.mark_open(a, 0.3, T)
    j.mark_closing(a, "e", "tp")
    j.mark_closed(a, 0.15, T, 30.0)
    b = new_pos(j, 70.0, "o2")
    j.mark_open(b, 0.3, T)
    assert j.equity(500) == 530
    assert j.open_risk() == 70


def test_peak_equity(j):
    for i, pnl in enumerate([40.0, -60.0, 10.0]):
        p = new_pos(j, 50.0, f"o{i}")
        j.mark_open(p, 0.3, T)
        j.mark_closing(p, "e", "x")
        j.mark_closed(p, 0.1, datetime(2026, 11, 3, 15, i, tzinfo=timezone.utc), pnl)
    assert j.peak_equity(500) == 540
    assert j.equity(500) == 490
    assert Journal(":memory:").peak_equity(500) == 500


def test_day_pnl_includes_open_loss(j):
    a = new_pos(j, 70.0, "o1")
    j.mark_open(a, 0.3, T)
    j.mark_closing(a, "e", "stop")
    j.mark_closed(a, 0.6, T, -30.0)
    b = new_pos(j, 70.0, "o2")
    j.mark_open(b, 0.30, T)
    j.update_mark(b, 0.60)
    assert j.day_pnl(date(2026, 11, 3)) == -60.0


def test_day_pnl_uses_et_date(j):
    a = new_pos(j)
    j.mark_open(a, 0.3, T)
    j.mark_closing(a, "e", "x")
    # 2026-11-04 02:00 UTC is 2026-11-03 21:00 ET
    j.mark_closed(a, 0.6, datetime(2026, 11, 4, 2, 0, tzinfo=timezone.utc), -30.0)
    assert j.day_pnl(date(2026, 11, 3)) == -30.0
    assert j.day_pnl(date(2026, 11, 4)) == 0.0


def test_events(j):
    j.log_event("x", {"a": 1})
    assert j.conn.execute("select kind from events").fetchone()["kind"] == "x"


def test_day_pnl_open_gain_counts_zero(j):
    b = new_pos(j, 70.0, "o2")
    j.mark_open(b, 0.30, T)
    j.update_mark(b, 0.10)
    assert j.day_pnl(date(2026, 11, 3)) == 0.0


def test_revert_to_open_keeps_entry_clears_exit(j):
    p = new_pos(j)
    j.mark_open(p, 0.3, T)
    j.mark_closing(p, "exit1", "stop")
    j.revert_to_open(p)
    row = j.conn.execute("select * from positions where id=?", (p,)).fetchone()
    assert row["status"] == "open" and row["entry_price"] == 0.3 and row["opened_at"] is not None
    assert row["exit_order_id"] is None and row["exit_reason"] is None


def test_revert_to_open_only_from_closing(j):
    p = new_pos(j)
    with pytest.raises(ValueError):
        j.revert_to_open(p)
    j.mark_open(p, 0.3, T)
    with pytest.raises(ValueError):
        j.revert_to_open(p)


def test_salt_is_random_per_db_and_persistent(tmp_path):
    import re
    a, b = Journal(":memory:"), Journal(":memory:")
    assert re.fullmatch(r"[0-9a-f]{6}", a.salt) and a.salt != b.salt
    path = str(tmp_path / "desk.db")
    first = Journal(path).salt
    assert Journal(path).salt == first


def test_skipped_idea_records_rules_version(j):
    iid = j.log_idea(None, underlying="QQQ", decision="skipped", reasons=["no_trend"],
                     rules_version="v0.1")
    row = j.conn.execute("select * from ideas where id=?", (iid,)).fetchone()
    assert row["rules_version"] == "v0.1"
