"""Milestone report: replays one day through the five books and explains follow vs disciplined.

    python -m desk.books.report --day YYYY-MM-DD [--out path.md] [--books-db P] [--channels-db P]

Writes a Markdown report plus per-account trades and minute-equity CSVs beside it. The report
holds keys and numbers only, never alert or message text. Timestamps are UTC ISO-8601.
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from datetime import date, timezone
from pathlib import Path

from desk.books.attribution import attribute, funnel, reconcile
from desk.books.followers import EM_FRACTION, DisciplinedBook, FollowBook
from desk.books.replay import BookResult, load_replay_input, run_replay
from desk.books.settings import BooksSettings

PAIRS = (("t1_follow/10k", "t1_disciplined/10k"), ("t1_follow/1k", "t1_disciplined/1k"))
SIGN = ("Sign convention: differences are disciplined minus follower. The follower-only group "
        "is the follower's raw P&L and enters the total as -(follower P&L).")
NOTES = [
    "- Ruling R43 (owner, 2026-12-03): t1_follow acts on every alert as it is received, pre- and "
    "after-market included, filling within 10 minutes on live quotes for every leg; if none "
    "existed (that market was shut), it gets a second window at the next open + 10 minutes.",
    "- Ruling R42 (owner, 2026-12-03): t1_disciplined holds entries received before 09:45 ET "
    "(pre-open, the first 15 minutes, overnight) and decides them at 09:45 ET with a 09:55 "
    "deadline, so they are no longer rejected with first_15_min; a channel exit before then "
    "cancels the held entry (exited_before_decision). It fills in regular hours only.",
    "- Known limitation: positions are not carried across days, so a follower exit read after "
    "16:15 ET (the settlement time) on the entry day is not applied.",
    f"- Expected move for event exits is a placeholder: EM_FRACTION = {EM_FRACTION:.0%} of spot, "
    "not the ATM straddle (no implied-move source yet).",
    "- Unsettled trades expired with no recorded settlement value (or are AM-settled); they are "
    "reported at their last mark. Stale mark points are minutes whose marks used a quote not "
    "observed within 5 s.",
]


class _RoStore:
    """Read-only books.db handle with the .conn that load_replay_input expects."""

    def __init__(self, path: str):
        self.conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row


def make_books() -> list:
    return [FollowBook("unlimited"), FollowBook("10k"), FollowBook("1k"),
            DisciplinedBook("10k"), DisciplinedBook("1k")]


def _utc(ts) -> str:
    return "" if ts is None else ts.astimezone(timezone.utc).isoformat()


def _slug(account: str) -> str:
    return account.replace("/", "-")


def write_csvs(res: dict[str, BookResult], base: Path) -> list[Path]:
    paths = []
    for name, r in sorted(res.items()):
        p = base.with_name(f"{base.stem}-{_slug(name)}-trades.csv")
        with p.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["key", "opened_at", "entry", "closed_at", "exit", "reason", "pnl",
                        "inferred_link"])
            for t in r.trades:
                w.writerow([t.key, _utc(t.opened_at), t.entry, _utc(t.closed_at),
                            "" if t.exit is None else t.exit, t.reason,
                            "" if t.pnl is None else t.pnl, int(t.inferred_link)])
        paths.append(p)
        p = base.with_name(f"{base.stem}-{_slug(name)}-equity.csv")
        with p.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["ts", "equity", "stale"])
            for e in r.equity:
                w.writerow([_utc(e.ts), e.equity, int(e.stale)])
        paths.append(p)
    return paths


def build_report(day: date, inp, res: dict[str, BookResult], reproducible: bool) -> str:
    L = [f"# Books report {day.isoformat()}", "", SIGN, "",
         f"reproducible: {'yes' if reproducible else 'no'}", "", "## Day records", "",
         "| account | e0 | entry halts | worst marked loss | worst with working | breach |",
         "|---|---|---|---|---|---|"]
    L[2:2] = ["## Notes", ""] + NOTES + [""]
    for name, r in sorted(res.items()):
        d = r.day
        L.append(f"| {name} | {d.e0:.2f} | {d.entry_halts} | {d.worst_marked_loss:.2f} | "
                 f"{d.worst_with_working:.2f} | {'yes' if d.breach else 'no'} |")
    L += ["", "## Data quality", "",
          "| account | unsettled trades | stale mark points | mark points |", "|---|---|---|---|"]
    for name, r in sorted(res.items()):
        unsettled = sum(1 for t in r.trades if t.reason == "unsettled")
        stale = sum(1 for p in r.equity if p.stale)
        L.append(f"| {name} | {unsettled} | {stale} | {len(r.equity)} |")
    L += ["", "## Coverage funnel", "",
          "| account | received | supported | affordable | filled | closed |",
          "|---|---|---|---|---|---|"]
    for name, r in sorted(res.items()):
        f = funnel(r, inp.events)
        L.append(f"| {name} | {f.received} | {f.supported} | {f.affordable} | {f.filled} | "
                 f"{f.closed} |")
    for fname, dname in PAIRS:
        if fname not in res or dname not in res:
            continue
        f, d = res[fname], res[dname]
        a = attribute(f, d)
        eq, resid, ok = reconcile(f, d, a)
        L += ["", f"## Attribution {fname} vs {dname}", "",
              "| group | amount |", "|---|---|",
              f"| follower_only (follower raw P&L) | {a.follower_only:.2f} |",
              f"| disciplined_only | {a.disciplined_only:.2f} |",
              f"| both_filled (disciplined - follower) | {a.both_filled:.2f} |",
              f"| total_diff = -follower_only + disciplined_only + both_filled | "
              f"{a.total_diff:.2f} |", "",
              f"Equity change difference (disciplined - follower): {eq:.2f}; residual vs "
              f"total_diff: {resid:.2f}; reconciliation: {'PASS' if ok else 'FAIL'}", "",
              "| key | group | follower | disciplined | diff |", "|---|---|---|---|---|"]
        for p in a.per_alert:
            fv = "" if p.follower is None else f"{p.follower:.2f}"
            dv = "" if p.disciplined is None else f"{p.disciplined:.2f}"
            L.append(f"| {p.key} | {p.group} | {fv} | {dv} | {p.diff:.2f} |")
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.books.report")
    ap.add_argument("--day", required=True)
    ap.add_argument("--out")
    ap.add_argument("--books-db")
    ap.add_argument("--channels-db")
    args = ap.parse_args(argv)
    day = date.fromisoformat(args.day)
    cfg = BooksSettings()
    books_db = args.books_db or cfg.BOOKS_DB_PATH
    channels_db = args.channels_db or cfg.CHANNELS_DB_PATH
    out = Path(args.out or f"reports/books-{day.isoformat()}.md")

    store = _RoStore(books_db)
    try:
        inp = load_replay_input(store, channels_db, day, cfg.FOLLOW_CHANNEL)
    finally:
        store.conn.close()
    first = run_replay(inp, make_books())
    reproducible = first == run_replay(inp, make_books())

    out.parent.mkdir(parents=True, exist_ok=True)
    write_csvs(first, out)
    out.write_text(build_report(day, inp, first, reproducible))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
