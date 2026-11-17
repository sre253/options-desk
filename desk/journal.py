"""SQLite journal: ideas, positions, events."""
import json
import secrets
import sqlite3
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

_ALLOWED = {
    "pending": {"open", "cancelled"},
    "open": {"closing"},
    "closing": {"closed", "open"},
}

_SCHEMA = """
create table if not exists ideas (
    id integer primary key autoincrement,
    created_at text, rules_version text, strategy text, underlying text, direction text,
    legs_json text, quotes_json text, credit_mid real, limit_price real, dont_chase_price real,
    max_loss real, max_gain real, decision text, reasons_json text, entry_order_id text
);
create table if not exists positions (
    id integer primary key autoincrement,
    idea_id integer references ideas(id), status text, entry_order_id text, entry_price real,
    opened_at text, exit_order_id text, exit_reason text, exit_price real, closed_at text,
    pnl real, last_mark real
);
create table if not exists events (
    id integer primary key autoincrement, ts text, kind text, payload_json text
);
create table if not exists meta (key text primary key, value text);
"""


def _iso(ts) -> str:
    if ts is None:
        ts = datetime.now(timezone.utc)
    if isinstance(ts, str):
        return ts
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat()


def _now() -> str:
    return _iso(None)


class Journal:
    def __init__(self, db_path: str):
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        # Per-database salt keeps client_order_ids unique across DB resets (idea ids restart at 1).
        self.conn.execute("insert or ignore into meta (key, value) values ('salt', ?)",
                          (secrets.token_hex(3),))
        self.conn.commit()
        self.salt: str = self.conn.execute(
            "select value from meta where key='salt'").fetchone()["value"]

    # ---- ideas ----
    def log_idea(self, idea, *, underlying: str, decision: str, reasons: list[str],
                 order_id: str | None = None, rules_version: str | None = None) -> int:
        if idea is None:
            cur = self.conn.execute(
                "insert into ideas (created_at, rules_version, underlying, decision, reasons_json,"
                " entry_order_id) values (?,?,?,?,?,?)",
                (_now(), rules_version, underlying, decision, json.dumps(reasons), order_id),
            )
        else:
            legs = [
                {"symbol": q.symbol, "side": side, "strike": q.strike, "right": q.right,
                 "expiry": q.expiry.isoformat()}
                for q, side in ((idea.short, "sell"), (idea.long, "buy"))
            ]
            quotes = [
                {"symbol": q.symbol, "bid": q.bid, "ask": q.ask, "mid": q.mid, "delta": q.delta,
                 "iv": q.iv, "open_interest": q.open_interest}
                for q in (idea.short, idea.long)
            ]
            cur = self.conn.execute(
                "insert into ideas (created_at, rules_version, strategy, underlying, direction,"
                " legs_json, quotes_json, credit_mid, limit_price, dont_chase_price, max_loss,"
                " max_gain, decision, reasons_json, entry_order_id)"
                " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (_now(), idea.rules_version, idea.strategy, underlying, idea.direction,
                 json.dumps(legs), json.dumps(quotes), idea.credit_mid, idea.limit_price,
                 idea.dont_chase_price, idea.max_loss, idea.max_gain, decision,
                 json.dumps(reasons), order_id),
            )
        self.conn.commit()
        return cur.lastrowid

    def update_idea(self, idea_id: int, *, decision: str, reasons: list[str],
                    order_id: str | None = None) -> None:
        self.conn.execute(
            "update ideas set decision=?, reasons_json=?, entry_order_id=coalesce(?, entry_order_id)"
            " where id=?",
            (decision, json.dumps(reasons), order_id, idea_id),
        )
        self.conn.commit()

    def ideas_on(self, day: date) -> dict[str, int]:
        """Idea counts by decision for an ET calendar day."""
        out = {"taken": 0, "blocked": 0, "skipped": 0}
        for r in self.conn.execute("select created_at, decision from ideas"):
            ts = datetime.fromisoformat(r["created_at"])
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if ts.astimezone(ET).date() == day:
                out[r["decision"]] = out.get(r["decision"], 0) + 1
        return out

    def events_of(self, kind: str, **match) -> list[dict]:
        """Payloads of events of `kind` whose payload contains every key=value in `match`."""
        out = []
        for r in self.conn.execute(
                "select payload_json from events where kind=? order by id", (kind,)):
            p = json.loads(r["payload_json"])
            if all(p.get(k) == v for k, v in match.items()):
                out.append(p)
        return out

    def exit_attempt_list(self, pos_id: int) -> list[dict]:
        """Prior exit submits for a position: {pos_id, client_order_id, limit, reason}."""
        return self.events_of("exit_submit", pos_id=pos_id)

    def exit_attempts(self, pos_id: int) -> int:
        """Number of exit orders attempted for a position (drives unique client_order_ids)."""
        return len(self.exit_attempt_list(pos_id))

    # ---- positions ----
    def add_pending(self, idea_id: int, order_id: str) -> int:
        cur = self.conn.execute(
            "insert into positions (idea_id, status, entry_order_id) values (?, 'pending', ?)",
            (idea_id, order_id),
        )
        self.conn.commit()
        return cur.lastrowid

    def _transition(self, pos_id: int, new: str, **fields) -> None:
        row = self.conn.execute("select status from positions where id=?", (pos_id,)).fetchone()
        if row is None:
            raise ValueError(f"unknown position {pos_id}")
        if new not in _ALLOWED.get(row["status"], set()):
            raise ValueError(f"illegal transition {row['status']} -> {new}")
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(
            f"update positions set status=?{', ' + sets if sets else ''} where id=?",
            (new, *fields.values(), pos_id),
        )
        self.conn.commit()

    def mark_open(self, pos_id: int, price: float, ts) -> None:
        self._transition(pos_id, "open", entry_price=price, opened_at=_iso(ts))

    def mark_closing(self, pos_id: int, exit_order_id: str, reason: str) -> None:
        self._transition(pos_id, "closing", exit_order_id=exit_order_id, exit_reason=reason)

    def mark_closed(self, pos_id: int, price: float, ts, pnl: float) -> None:
        self._transition(pos_id, "closed", exit_price=price, closed_at=_iso(ts), pnl=pnl)

    def revert_to_open(self, pos_id: int) -> None:
        """Exit order ended unfilled: closing -> open, keeping entry data."""
        row = self.conn.execute("select status from positions where id=?", (pos_id,)).fetchone()
        if row is None or row["status"] != "closing":
            raise ValueError(f"revert_to_open requires closing, got {row['status'] if row else None}")
        self._transition(pos_id, "open", exit_order_id=None, exit_reason=None)

    def update_entry_order(self, pos_id: int, order_id: str, limit: float | None = None,
                           width: float | None = None) -> None:
        """Entry repriced: the pending position now waits on the replacement order. With the new
        credit limit and spread width, the idea's limit / max loss / max gain follow it, so open
        and per-ticker risk count the lower credit."""
        row = self.conn.execute("select status, idea_id from positions where id=?",
                                (pos_id,)).fetchone()
        if row is None or row["status"] != "pending":
            raise ValueError(f"update_entry_order requires pending, got {row['status'] if row else None}")
        self.conn.execute("update positions set entry_order_id=? where id=?", (order_id, pos_id))
        if limit is not None and width is not None:
            self.conn.execute(
                "update ideas set limit_price=?, max_loss=?, max_gain=? where id=?",
                (limit, round((width - limit) * 100, 2), round(limit * 100, 2), row["idea_id"]))
        self.conn.commit()

    def mark_cancelled(self, pos_id: int) -> None:
        self._transition(pos_id, "cancelled")

    def update_mark(self, pos_id: int, mark: float) -> None:
        self.conn.execute("update positions set last_mark=? where id=?", (mark, pos_id))
        self.conn.commit()

    def _by_status(self, statuses: tuple[str, ...]) -> list[dict]:
        marks = ",".join("?" * len(statuses))
        rows = self.conn.execute(
            f"select p.*, i.underlying as underlying, i.legs_json as legs_json,"
            f" i.max_loss as max_loss, i.credit_mid as credit_mid,"
            f" i.dont_chase_price as dont_chase_price"
            f" from positions p left join ideas i on i.id = p.idea_id"
            f" where p.status in ({marks}) order by p.id",
            statuses,
        ).fetchall()
        return [dict(r) for r in rows]

    def open_positions(self) -> list[dict]:
        """Positions that are open or closing (still held at the broker)."""
        return self._by_status(("open", "closing"))

    def pending_positions(self) -> list[dict]:
        return self._by_status(("pending",))

    def position(self, pos_id: int) -> dict | None:
        """One position (any status) joined with its idea's underlying/legs."""
        row = self.conn.execute(
            "select p.*, i.underlying as underlying, i.legs_json as legs_json,"
            " i.max_loss as max_loss, i.credit_mid as credit_mid"
            " from positions p left join ideas i on i.id = p.idea_id where p.id=?",
            (pos_id,),
        ).fetchone()
        return dict(row) if row else None

    # ---- small persistent counters (survive restarts) ----
    def counter(self, key: str) -> int:
        row = self.conn.execute("select value from meta where key=?", (key,)).fetchone()
        return int(row["value"]) if row else 0

    def set_counter(self, key: str, value: int) -> None:
        self.conn.execute("insert or replace into meta (key, value) values (?, ?)",
                          (key, str(value)))
        self.conn.commit()

    # ---- risk inputs ----
    def _closed_pnls(self) -> list[float]:
        rows = self.conn.execute(
            "select pnl from positions where status='closed' order by closed_at, id"
        ).fetchall()
        return [r["pnl"] or 0.0 for r in rows]

    def equity(self, account_size: float) -> float:
        return round(account_size + sum(self._closed_pnls()), 2)

    def peak_equity(self, account_size: float) -> float:
        eq = peak = account_size
        for pnl in self._closed_pnls():
            eq += pnl
            peak = max(peak, eq)
        return round(peak, 2)

    def open_risk(self) -> float:
        row = self.conn.execute(
            "select coalesce(sum(i.max_loss), 0) as r from positions p"
            " join ideas i on i.id = p.idea_id"
            " where p.status in ('pending','open','closing')"
        ).fetchone()
        return round(row["r"], 2)

    def day_pnl(self, today: date) -> float:
        total = 0.0
        for r in self.conn.execute(
            "select pnl, closed_at from positions where status='closed' and closed_at is not null"
        ):
            closed = datetime.fromisoformat(r["closed_at"])
            if closed.tzinfo is None:
                closed = closed.replace(tzinfo=timezone.utc)
            if closed.astimezone(ET).date() == today:
                total += r["pnl"] or 0.0
        for r in self.conn.execute(
            "select entry_price, last_mark from positions"
            " where status in ('open','closing') and last_mark is not null and entry_price is not null"
        ):
            total += min(0.0, round((r["entry_price"] - r["last_mark"]) * 100, 2))
        return round(total, 2)

    # ---- events ----
    def log_event(self, kind: str, payload: dict | None = None) -> int:
        cur = self.conn.execute(
            "insert into events (ts, kind, payload_json) values (?,?,?)",
            (_now(), kind, json.dumps(payload or {}, default=str)),
        )
        self.conn.commit()
        return cur.lastrowid
