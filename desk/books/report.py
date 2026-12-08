"""Milestone report: replays one day of each channel through its five books and explains
follow vs disciplined.

    python -m desk.books.report --day YYYY-MM-DD [--out path.md] [--books-db P] [--channels-db P]
                                [--channels t1,rc,own] [--no-carry]
    python -m desk.books.report --chain FROM TO [--out dir/x.md] [--books-db P] ...

Carry (X4): a day's replay restores the positions the previous session carried out (book_carry,
written by the paper runner's final step); --no-carry replays the day without them. --chain
replays every session day FROM..TO in order, writing book_carry after each day (WRITES the
books db: for local backtests on a copied db, never on the droplet by hand), and writes each
day's report beside --out as books-YYYY-MM-DD.md.

Channels: t1 (FOLLOW_CHANNEL, books t1_*) and rc (RC_CHANNEL, books rc_*); one section each.
"own" adds the desk's own books (rc_fade, premium and their variants), replayed on the same
day's quotes with no channel events: per-account trades, decisions and P&L (no attribution
pairing yet); premium has its own section.
Writes a Markdown report plus per-account trades and minute-equity CSVs beside it (named by
account, so both channels coexist). The report holds keys and numbers only, never alert or
message text. Timestamps are UTC ISO-8601.
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from collections import Counter
from dataclasses import replace
from datetime import date, timedelta, timezone
from pathlib import Path

from desk.books.attribution import attribute, funnel, reconcile
from desk.books.followers import EM_FRACTION, DisciplinedBook, FollowBook
from desk.books.own import SPX_FADE_LIMITS, PremiumBook, RcFadeBook
from desk.books.replay import BookResult, load_replay_input, run_replay
from desk.books.settings import BooksSettings

CHANNELS = {"t1": "FOLLOW_CHANNEL", "rc": "RC_CHANNEL"}    # label -> BooksSettings field
OWN = "own"         # the own-books label
PREMIUM = "premium"     # own-book accounts named premium* get their own section
PREMIUM_NOTE = (
    "Positions carry across days (owner ruling 2026-12-06): a 1-7 DTE premium position still "
    "open at the day's end is reported marked, unrealised (at its last natural-price mark), and "
    "is carried into the next session's replay, where its take profit, stop and "
    "day-before-expiry close keep working until it exits or settles. Carried positions count "
    "toward position_open, the open-risk cap and the daily-cap reserve on later days. A carried "
    "trade's P&L is its full P&L since entry; the day's share is that less its P&L at the "
    "previous day's end.")


def pairs(label: str) -> tuple:
    return tuple((f"{label}_follow/{v}", f"{label}_disciplined/{v}") for v in ("10k", "1k"))


SIGN = ("Sign convention: differences are disciplined minus follower. The follower-only group "
        "is the follower's raw P&L and enters the total as -(follower P&L).")
NOTES = [
    "- Ruling (owner, 2026-12-06, replacing R50's market entry): the follow books work a credit "
    "limit at exactly the alert's credit for 5 minutes, filling (at the limit) when the combo "
    "midpoint reaches it (ruling 2026-12-06: follow limits fill at the midpoint). Unfilled, "
    "they look at the market once: within 0.25 of the alert's credit they fill at the natural "
    "credit (filled_at_market_after_wait), else skip (entry_price_ran). A material edit of a "
    "still-working entry replaces it (edit_replaced_working). A channel exit closes at the "
    "market when that is worth more than $10 at the natural debit, else a debit limit at "
    "entry - 0.10 works until the combo midpoint reaches it or the position settles. The "
    "alert's credit is reported as alert_price; slippage is entry - alert_price (mostly 0; "
    "negative: filled below the alert after the wait). The disciplined books use the alert's "
    "price.",
    "- Ruling R43 (owner, 2026-12-03): t1_follow acts on every alert as it is received, pre- and "
    "after-market included, on live quotes for every leg; if none existed in the 5-minute "
    "window (that market was shut), it gets a second window at the next open + 5 minutes.",
    "- Ruling R42 (owner, 2026-12-03; amended 2026-12-08): t1_disciplined holds entries "
    "received before 09:30 ET (pre-open, overnight) and decides them at 09:30 ET with a 09:40 "
    "deadline. No book is blocked in 09:30-09:45 any more (owner 2026-12-08); a channel exit before then "
    "cancels the held entry (exited_before_decision). It fills in regular hours only.",
    "- Ruling (owner, 2026-12-06): positions carry across days (overnight and weekends) until "
    "exited (channel exit, the book's own exit rules) or expired, with their working closes "
    "(e.g. a follow exit limit). A carried trade keeps its entry and full P&L; the day's share "
    "is its P&L less its P&L at the previous day's end (carried_in counts them).",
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


def make_books(channel_label: str = "t1") -> list:
    f, d = f"{channel_label}_follow", f"{channel_label}_disciplined"
    return [FollowBook("unlimited", name=f), FollowBook("10k", name=f), FollowBook("1k", name=f),
            DisciplinedBook("10k", name=d), DisciplinedBook("1k", name=d)]


def make_own_books() -> list:
    """The pre-registered own-book variants (R56), each in 10k and 1k."""
    variants = (("rc_fade", dict(tp_keep=0.40, stop_mult=2.0, max_hold_min=60)),
                ("rc_fade_tp30", dict(tp_keep=0.30, stop_mult=2.0, max_hold_min=60)),
                ("rc_fade_hold", dict(tp_keep=0.40, stop_mult=2.0, max_hold_min=None)),
                # owner 2026-12-08: "far" against the last 5 sessions (the 14-day ATR still
                # held the late-November selloff); added after the freeze, compared from Dec 9
                ("rc_fade_atr5", dict(tp_keep=0.40, stop_mult=2.0, max_hold_min=60, atr_days=5)))
    # 10k on SPX 10-wide with no per-trade/daily/open-risk cap (as rc_follow); 1k stays on XSP
    # (owner 2026-12-08)
    spx = dict(product="SPX", limits=SPX_FADE_LIMITS)
    rc = [RcFadeBook(v, name=name, **kw, **(spx if v == "10k" else {}))
          for name, kw in variants for v in ("10k", "1k")]
    premium = [PremiumBook(v, name=name, iv_ratio=r)
               for name, r in (("premium", 1.2), ("premium_iv11", 1.1)) for v in ("10k", "1k")]
    return rc + premium


_OWN_ACCOUNTS: frozenset | None = None


def is_own_account(account: str) -> bool:
    """True for the accounts of make_own_books (rc_fade*, premium*); every follow account and
    any other name is False."""
    global _OWN_ACCOUNTS
    if _OWN_ACCOUNTS is None:
        _OWN_ACCOUNTS = frozenset(b.account_name for b in make_own_books())
    return account in _OWN_ACCOUNTS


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
            w.writerow(["key", "opened_at", "entry", "alert_price", "closed_at", "exit", "reason",
                        "pnl", "inferred_link"])
            for t in r.trades:
                w.writerow([t.key, _utc(t.opened_at), t.entry,
                            "" if t.alert_price is None else t.alert_price, _utc(t.closed_at),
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


def _carried(res: dict[str, BookResult], h: str) -> list:
    """X4: per account, the positions carried in from the previous session, how many of them
    closed today, the positions open at the end (carried out) and their marked P&L."""
    L = ["", f"{h} Carried positions", "",
         "| account | carried_in | closed today | open at end | marked P&L of open |",
         "|---|---|---|---|---|"]
    for name, r in sorted(res.items()):
        cin = [t for t in r.trades if t.prev_pnl is not None]
        closed = sum(1 for t in cin if t.closed_at is not None)
        marked = round(sum(c["prev_pnl"] or 0.0 for c in r.carry), 2)
        L.append(f"| {name} | {len(cin)} | {closed} | {len(r.carry)} | {marked:.2f} |")
    return L


def carry_rows(sections) -> dict[str, list[dict]]:
    """account -> its carry rows, over every section."""
    return {name: list(r.carry) for _, _, res, _ in sections for name, r in res.items()}


def put_carry(store, day, sections) -> None:
    """Write the day's book_carry rows for every replayed account (none: its old rows go)."""
    for name, rows in sorted(carry_rows(sections).items()):
        store.put_carry(day, name, rows)


def _section(label: str, events, res: dict[str, BookResult], reproducible: bool, h: str) -> list:
    L = [f"reproducible: {'yes' if reproducible else 'no'}", "", f"{h} Day records", "",
         "| account | e0 | entry halts | worst marked loss | worst with working | breach |",
         "|---|---|---|---|---|---|"]
    for name, r in sorted(res.items()):
        d = r.day
        L.append(f"| {name} | {d.e0:.2f} | {d.entry_halts} | {d.worst_marked_loss:.2f} | "
                 f"{d.worst_with_working:.2f} | {'yes' if d.breach else 'no'} |")
    L += _carried(res, h)
    L += ["", f"{h} Data quality", "",
          "| account | unsettled trades | stale mark points | mark points | non-positive entries |",
          "|---|---|---|---|---|"]
    for name, r in sorted(res.items()):
        unsettled = sum(1 for t in r.trades if t.reason == "unsettled")
        stale = sum(1 for p in r.equity if p.stale)
        # a follow entry may fill at a natural credit <= 0 (after its wait, or a posted <= 0)
        free = sum(1 for t in r.trades if t.entry <= 0 and t.prev_pnl is None) \
            if f"{label}_follow/" in name else 0
        L.append(f"| {name} | {unsettled} | {stale} | {len(r.equity)} | {free} |")
    L += ["", f"{h} Coverage funnel", "",
          "| account | received | supported | affordable | filled | closed |",
          "|---|---|---|---|---|---|"]
    for name, r in sorted(res.items()):
        f = funnel(r, events)
        L.append(f"| {name} | {f.received} | {f.supported} | {f.affordable} | {f.filled} | "
                 f"{f.closed} |")
    L += ["", f"{h} Slippage vs alert price", "",
          "Per follow book, over its filled trades with an alert price: total of entry - "
          "alert_price per spread, and in dollars (1 contract each).", "",
          "| account | trades | slippage per spread | slippage $ |", "|---|---|---|---|"]
    for name, r in sorted(res.items()):
        if not name.startswith(f"{label}_follow/"):
            continue
        priced = [t for t in r.trades if t.alert_price is not None and t.prev_pnl is None]
        slip = round(sum(t.entry - t.alert_price for t in priced), 6)
        L.append(f"| {name} | {len(priced)} | {slip:.2f} | {slip * 100:.2f} |")
    for fname, dname in pairs(label):
        if fname not in res or dname not in res:
            continue
        f, d = res[fname], res[dname]
        a = attribute(f, d)
        eq, resid, ok = reconcile(f, d, a)
        L += ["", f"{h} Attribution {fname} vs {dname}", "",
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
    return L


def _money(x) -> str:
    return "" if x is None else f"{x:.2f}"


def _own_section(res: dict[str, BookResult], reproducible: bool, h: str) -> list:
    """Own books: per-account P&L and day records, realised trades, trades still open at the
    replay end (marked, unrealised: open or unsettled), and decision counts by code."""
    L = [f"reproducible: {'yes' if reproducible else 'no'}", "", f"{h} P&L", "",
         "Realised P&L sums closed trades only; trades open at the replay end are marked "
         "(unrealised) and listed separately. Equity includes both. A trade carried in from an "
         "earlier day shows its full P&L since entry.", "",
         "| account | trades | closed | realised P&L | open (marked) | marked P&L | e0 | "
         "entry halts | worst marked loss | breach |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for name, r in sorted(res.items()):
        d = r.day
        done = [t for t in r.trades if t.closed_at is not None]
        marked = [t for t in r.trades if t.closed_at is None]
        real = round(sum(t.pnl for t in done if t.pnl is not None), 2)
        unreal = round(sum(t.pnl for t in marked if t.pnl is not None), 2)
        L.append(f"| {name} | {len(r.trades)} | {len(done)} | {real:.2f} | {len(marked)} | "
                 f"{unreal:.2f} | {d.e0:.2f} | {d.entry_halts} | {d.worst_marked_loss:.2f} | "
                 f"{'yes' if d.breach else 'no'} |")
    L += _carried(res, h)
    L += ["", f"{h} Trades (realised)", "",
          "| account | key | opened_at | entry | closed_at | exit | reason | pnl |",
          "|---|---|---|---|---|---|---|---|"]
    for name, r in sorted(res.items()):
        for t in r.trades:
            if t.closed_at is not None:
                L.append(f"| {name} | {t.key} | {_utc(t.opened_at)} | {t.entry:.2f} | "
                         f"{_utc(t.closed_at)} | {_money(t.exit)} | {t.reason} | "
                         f"{_money(t.pnl)} |")
    L += ["", f"{h} Open at replay end (marked, unrealised)", "",
          "| account | key | opened_at | entry | mark | reason | marked pnl |",
          "|---|---|---|---|---|---|---|"]
    for name, r in sorted(res.items()):
        for t in r.trades:
            if t.closed_at is None:
                L.append(f"| {name} | {t.key} | {_utc(t.opened_at)} | {t.entry:.2f} | "
                         f"{_money(t.exit)} | {t.reason} | {_money(t.pnl)} |")
    L += ["", f"{h} Decisions", "", "| account | decision | count |", "|---|---|---|"]
    for name, r in sorted(res.items()):
        c = Counter("accepted" if d.accepted else ",".join(d.reasons) for d in r.decisions)
        for code, n in sorted(c.items()):
            L.append(f"| {name} | {code} | {n} |")
    return L


def render(day: date, sections: list[tuple]) -> str:
    """sections: (label, events, results, reproducible) per channel, in order; label "own" is
    the own-books section."""
    L = [f"# Books report {day.isoformat()}", "", "## Notes", ""] + NOTES + ["", SIGN, ""]
    for label, events, res, reproducible in sections:
        if label == OWN:
            prem = {k: v for k, v in res.items() if k.startswith(PREMIUM)}
            rest = {k: v for k, v in res.items() if k not in prem}
            if rest or not prem:
                L += ["## Own books", ""] + _own_section(rest, reproducible, "###") + [""]
            if prem:
                L += ["## Own books: premium", "", PREMIUM_NOTE, ""]
                L += _own_section(prem, reproducible, "###") + [""]
            continue
        L += [f"## Channel {label}", ""] + _section(label, events, res, reproducible, "###") + [""]
    return "\n".join(L).rstrip("\n") + "\n"


def build_report(day: date, inp, res: dict[str, BookResult], reproducible: bool,
                 label: str = "t1") -> str:
    """One channel's report."""
    return render(day, [(label, inp.events, res, reproducible)])


def replay_sections(store, channels_db: str, day: date, cfg, labels,
                    until=None, reproduce: bool = True, carry: bool = True) -> list[tuple]:
    """(label, events, results, reproducible) per label, replayed to `until` (None: the whole
    day). reproduce: replay twice and compare (else reproducible is None). carry: restore the
    previous session's book_carry rows. Only one channel's input (its quote source and cache)
    is resident at a time; store.conn must stay open."""
    sections = []
    for label in labels:
        if label == OWN:
            # no channel events or screenshots: the own books decide on quotes alone
            inp = replace(load_replay_input(store, channels_db, day, "", carry), events=[],
                          screens={})
            first = run_replay(inp, make_own_books(), until)
            reproducible = (first == run_replay(inp, make_own_books(), until)
                            if reproduce else None)
            sections.append((label, [], first, reproducible))
            del inp
            continue
        channel = getattr(cfg, CHANNELS[label])
        if not channel:         # "" disables the channel
            continue
        inp = load_replay_input(store, channels_db, day, channel, carry)
        first = run_replay(inp, make_books(label), until)
        reproducible = (first == run_replay(inp, make_books(label), until)
                        if reproduce else None)
        # keep only the events and results: the quote source and its cache are released
        # before the next channel's replay (one channel's quotes resident at a time)
        sections.append((label, inp.events, first, reproducible))
        del inp
    return sections


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m desk.books.report")
    ap.add_argument("--day")
    ap.add_argument("--chain", nargs=2, metavar=("FROM", "TO"),
                    help="replay each session day FROM..TO in order, writing book_carry after "
                         "each (writes the books db: a copied db, never the droplet's)")
    ap.add_argument("--carry", action=argparse.BooleanOptionalAction, default=True,
                    help="restore the previous session's carried positions (default on)")
    ap.add_argument("--out")
    ap.add_argument("--books-db")
    ap.add_argument("--channels-db")
    ap.add_argument("--channels", default="t1,rc,own",
                    help="comma-separated labels: t1 (FOLLOW_CHANNEL), rc (RC_CHANNEL), "
                         "own (the desk's own books)")
    args = ap.parse_args(argv)
    labels = [x.strip() for x in args.channels.split(",") if x.strip()]
    unknown = [x for x in labels if x not in CHANNELS and x != OWN]
    if unknown or not labels:
        ap.error(f"--channels: unknown label(s) {unknown}; use {sorted(CHANNELS) + [OWN]}")
    if (args.day is None) == (args.chain is None):
        ap.error("give exactly one of --day or --chain FROM TO")
    cfg = BooksSettings()
    books_db = args.books_db or cfg.BOOKS_DB_PATH
    channels_db = args.channels_db or cfg.CHANNELS_DB_PATH
    if args.chain is not None:
        lo, hi = (date.fromisoformat(x) for x in args.chain)
        base = Path(args.out or "reports/chain.md")
        return chain(books_db, channels_db, lo, hi, cfg, labels, base.parent, args.carry)
    day = date.fromisoformat(args.day)
    out = Path(args.out or f"reports/books-{day.isoformat()}.md")

    out.parent.mkdir(parents=True, exist_ok=True)
    store = _RoStore(books_db)
    try:        # quotes load lazily during the replay: the store stays open until it ends
        sections = replay_sections(store, channels_db, day, cfg, labels, carry=args.carry)
    finally:
        store.conn.close()
    for _, _, res, _ in sections:
        write_csvs(res, out)
    out.write_text(render(day, sections))
    print(f"wrote {out}")
    return 0


def chain(books_db: str, channels_db: str, lo: date, hi: date, cfg, labels, out_dir: Path,
          carry: bool = True) -> int:
    """Replay each session day lo..hi in order, writing its book_carry rows after it (the
    paper runner's hand-over), and each day's report and CSVs into out_dir. carry False: the
    first day ignores any stored carry of the session before it."""
    from desk.books.calendar import is_session
    from desk.books.store import BooksStore
    out_dir.mkdir(parents=True, exist_ok=True)
    store = BooksStore(books_db)
    try:
        d, first = lo, True
        while d <= hi:
            if is_session(d):
                sections = replay_sections(store, channels_db, d, cfg, labels,
                                           carry=carry or not first)
                put_carry(store, d, sections)
                out = out_dir / f"books-{d.isoformat()}.md"
                for _, _, res, _ in sections:
                    write_csvs(res, out)
                out.write_text(render(d, sections))
                print(f"wrote {out}")
                first = False
            d += timedelta(days=1)
    finally:
        store.conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
