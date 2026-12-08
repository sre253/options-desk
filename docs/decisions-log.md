# Decisions log: options-desk books

Every decision behind the multi-book paper desk (branch `design/beat-the-alerts`), Dec 2 to Dec 8, 2026, from
newest to oldest. Each entry says who decided, what the rule is now, and why. Later entries override earlier
ones; overridden rules are marked **superseded**.

Who decided:
- **Owner:** decided or approved by the owner.
- **Ruling:** a builder call made while implementing, inside what the owner approved. The owner can override it.

The current rules in one place are in `docs/superpowers/specs/2026-12-08-books-desk-spec.md`. How they are built is
in `docs/superpowers/specs/2026-12-08-books-desk-design.md`.

---

## Still open (waiting on the owner)

| # | Question | Options on the table | Notes |
|---|---|---|---|
| O1 | Should the follow books enter trades from **picture-only posts** (no text, e.g. RC's 10:57 ET SPX 7215/7230C on Dec 8)? | (a) no, as today; (b) read the spread and price from the picture; (c) read the spread from the picture and use the market price at arrival under the 5-minute rule | Today pictures are only used to link exits (R51) |
| O2 | **rc_disciplined** took no trades on Dec 8: all 8 tradable RC alerts were over its $200 per-trade cap (a 15-wide SPX spread risks about $800) | keep the caps, or lift them as for rc_follow and rc_fade/10k | |
| O3 | Paper-follow the **10kto50k** group? | e.g. a new book that follows its SPY single-option trades only, since SPY chains are already recorded | Recorded since Dec 3, not traded. Needs a parser for single long calls and puts |
| O4 | A version of rc_fade with **more than 3 entries a day** | e.g. `rc_fade_atr5_x5`, run next to the others | The existing versions keep the cap of 3 so their results stay comparable |
| O5 | **Which books send real-time alerts** to the groups | today `PAPER_ALERT_ACCOUNTS` = rc_fade/1k, premium/1k, t1_follow/10k, rc_follow/10k | Switching to rc_fade/10k or rc_fade_atr5/10k needs a droplet `.env` change by the owner |
| O6 | **Real fills from paperMoney** (`fill <id> <price>`) to check the simulated index fills | | spec 6.4. Index fills are flagged "uncalibrated" until then |
| O7 | Live executor and the **Santa trade** (Dec 23 entry) | build and dry-run Dec 18–22; live only if the owner adds `santa` to `LIVE_BOOKS` | spec 7 gate unchanged |

Dates to remember:
- **Dec 9 (evening):** Schwab re-login for the books.
- **Dec 17:** RC access ends; final RC archive top-up export; MK watch-only recording ends.
- **After Dec 17:** MK bid/ask study.

---

## 2026-12-08

| # | Who | Decision | Why |
|---|---|---|---|
| D-1208-6 | Owner | **No 9:45 ET block, for any book.** rc_fade looks for setups from 09:30 (was 09:45). The governor's `first_15_min` rule is removed. t1_disciplined decides pre-open, overnight and weekend alerts at 09:30 with a 09:40 deadline (was 09:45/09:55), and decides alerts that arrive from 09:30 straight away. Commit e41d916 | RC trades before 9:45, and the rule kept the desk out of the first moves. Trade-off: turns in the first minutes are more often noise. **Amends R42; replaces the first-15-minutes time rule in spec 6.5** |
| D-1208-5 | Owner | **10kto50k is recorded but not traded.** No change for now; see O3 | Its alerts are single long options; the desk only parses credit spreads |
| D-1208-4 | Owner | **New version rc_fade_atr5:** the same as rc_fade, except that "far" and "turning back" use a 5-session ATR (last 5 trading days) instead of 14. In 10k (SPX 10-wide) and 1k (XSP). Added after the freeze, so it is compared from Dec 9. Commit f6b0144 | ATR14 (≈150 SPX points) was inflated by the late-November selloff, so the trigger needed a 37-point move and missed the day's turns. ATR5 was ≈85 points (a 21-point trigger) |
| D-1208-3 | Ruling | **Daily bars only on session days.** The store drops, and never reads, daily bars for weekends and holidays | A flat Saturday bar (Dec 6) was pulling ATR14 down (141 instead of 150.5) |
| D-1208-2 | Owner | **An alert added by editing a text-less post counts as a new alert.** The first edit within 5 minutes of a picture-only post, when the post had no text row, is entered as "new". Commit 0ca86a2 | RC posts the picture first and adds the text by editing it (messages 53604/53605 on Dec 8 were missed) |
| D-1208-1 | Owner | **"Apples to apples": rc_fade's 10k accounts trade SPX 10-wide, 1 contract, with no per-trade, daily or open-risk cap, like rc_follow. The 1k accounts stay on XSP** (width 1) with their caps. Commit ed6e8b8 | Compare the desk's own fade with RC's own trades on the same product and size. **Supersedes R53 for the 10k accounts** |
| — | Owner | Every production deploy needs the owner's explicit OK; each Dec 8 deploy was approved ("Deploy now") | Standing rule |

Findings that shaped these decisions:
- On Dec 8 RC posted 4 trades and the own books took none with ATR14. RC traded bear calls with the trend and
  posted before the open.
- RC's direction calls are a coin flip (806 calls in 2026: 51% right at 5 min, 48% at 30 min, 48% at the close).
  The high hit rate comes from at-the-money spreads plus a fast take profit.

## 2026-12-07

| # | Who | Decision | Why |
|---|---|---|---|
| D-1207-5 | Owner | **End-of-day trade card:** one PNG after the scorecard, to the same chats. It shows cumulative P&L lines for the 10k books (at most 6) and up to 12 trade cards. Pillow only. Design: `docs/superpowers/specs/2026-12-07-eod-trade-card-design.md`. A web page was offered and deferred | The owner wants to see the day's trades on the phone, "similar to Robinhood" |
| D-1207-4 | Owner | **Phone-friendly daily scorecard** | Easier to read on the iPhone |
| D-1207-3 | Owner | **MK single-option alerts on RC are recorded watch-only until Dec 17.** Their contracts and the stock are quoted; nothing trades them | To study their real bid/ask after access ends |
| D-1207-2 | Owner | **Research only: "I do not want you to enable anything new."** The alert-logic study (MK singles, stock spreads, iron flies, 10kto50k) enables nothing | New behaviour needs owner approval |
| D-1207-1 | Owner | **A dated expiry on a weekend or holiday rolls to the next session** (e.g. "for 12/6" on a Sunday means Monday), books only (`desk/alerts_rc.py` unchanged). **Every skipped entry gets a Telegram line** | An RC SPX alert dated Sunday was dropped silently |

## 2026-12-06

| # | Who | Decision | Why |
|---|---|---|---|
| D-1206-3 | Owner | **Positions carry across days** (overnight and weekends) until exited or expired, with their working closes. A carried trade keeps its entry and full P&L; the day's share is the change since the previous day's end | Matches what the owner actually does |
| D-1206-2 | Owner | **Follow-book limits fill at the midpoint:** a working limit fills (at the limit) when the combo midpoint reaches it | Closer to real fills than waiting for the natural price |
| D-1206-1 | Owner | **The follow books (t1_follow, rc_follow) enter like the owner does:** a limit at the posted credit for 5 minutes. If unfilled, look at the market once: take it if the natural credit ≥ posted − 0.25, else skip (`entry_price_ran`). A material edit of a still-working entry replaces it. **Exits:** when a channel exit would make more than $10 at the natural debit, close at the market; else a debit limit at entry − 0.10 works until filled or settled. **Supersedes R50** | R50's "sell at the market at once" did not match how a follower trades |

## 2026-12-04

| # | Who | Decision | Why |
|---|---|---|---|
| D-1204-3 | Owner | **Own-book alerts go to their own Telegram group** ("Desk Own Alerts"). The follow books, pre-open note and login reminder stay in the main books group; the scorecard goes to both | Keep the desk's own ideas separate from the copies |
| D-1204-2 | Owner | **Overnight passes:** the paper runner also runs from 20:15 ET the evening before a session (Cboe's overnight session opens) and 00:00–09:30 | RC posts in the overnight session |
| D-1204-1 | Owner | **Schwab login reminder** at 16:30 ET when the login expires within 48 h | Refresh tokens last 7 days |

## 2026-12-03

| # | Who | Decision | Why |
|---|---|---|---|
| D-1203-12 | Owner | **The multi-book design is approved for paper** after three review passes (`docs/superpowers/specs/2026-12-02-multi-book-desk-design.md`) | |
| D-1203-11 | Owner | **Priority: the desk's own books (rc_fade, premium) running and tuned on paper before RC ends on Dec 17.** The follow books are the yardstick. Agreed order: (1) store screenshots and read them with Claude to link exits; (2) parser: conditional "when you see…" is not an exit, "tomorrow's" exits are scoped to the next expiry; (3) follower fills; (4) rc_follow and rc_disciplined in the daily report, replay loads only the symbols it needs, daily auto report; (5) books Telegram alerts and summary; (6) rc_fade and premium on recorded chains with pre-registered variants | Side-by-side days with RC are only possible until Dec 17. About 9 trading days can catch bugs, not prove an edge |
| D-1203-10 | Owner | **R56: pre-registered variants,** each in 10k and 1k: rc_fade (TP 40% kept, 2× stop, 60 min), rc_fade_tp30 (30%), rc_fade_hold (no time limit, 0DTE only), premium (IV/RV ≥ 1.2), premium_iv11 (≥ 1.1). Frozen at the first forward session (Dec 8) | Tuning by comparing variants fixed in advance, not by fitting 2026 data |
| D-1203-9 | Owner | **R55:** the paper runner re-runs today's replay to "now" every 60 s instead of a long-lived engine | Simple and deterministic; restarts are safe |
| D-1203-8 | Owner | **R54:** premium trades XSP and SPY, width 2 on 10k and 1 on 1k, evaluated every 30 min from 10:00 to 15:00 ET | Fits the $200 / $100 caps |
| D-1203-7 | Owner | **R53:** rc_fade trades XSP, width 2 on 10k and 1 on 1k. **Superseded for 10k by D-1208-1** | An SPX 5-wide at-the-money spread exceeded the $200 cap |
| D-1203-6 | Owner | **R52:** a conditional exit ("when/if/once you see … in gains, book …") is not an exit. **R51:** a generic exit ("take gains" with no strikes or side) links only to spreads shown in a screenshot from the same channel within ±120 s, else `exit_unlinked`; the latest-trade guess is removed | A wrong exit is worse than a missed one |
| D-1203-5 | Owner | **R50:** follow books sell at the market on arrival. **Superseded by D-1206-1** | |
| D-1203-4 | Owner | **R44:** the recorder polls from 20:00 ET the evening before a session day to 17:00 ET on it | So out-of-hours follower fills have quotes |
| D-1203-3 | Owner | **R43:** t1_follow acts on every alert as it arrives, at any hour, on live quotes for every leg. If that market was shut for the whole window, it gets a second window at the next open. **R42:** t1_disciplined holds alerts received before 09:45 and decides them at 09:45 (09:55 deadline). **R42 amended by D-1208-6** (09:30) | The follower copies the owner blindly; the disciplined book was not to be rejected just for the first 15 minutes |
| D-1203-2 | Owner | **Schwab app, option A:** the desk shares TradeWise's Schwab developer app (Schwab allows one per person) but has its own login and token file. Login isolation test planned. Owner put the keys and the books bot token in the droplet `.env` | One app per individual |
| D-1203-1 | Owner | **Live limits:** $100 per trade, $100 daily. **Manual trades only in Schwab paperMoney;** the live margin account is bot-only. **t1_disciplined/10k keeps its $200 per-trade cap** even though it skips most SPX alerts. Build method: subagent-driven. Recorder chain recording deployed with a backup, restarting only the books unit | |

Builder rulings during milestones 1 and 2 (summary; the full ledgers are under `.superpowers/sdd/`, which git ignores):
- **Quotes:**
  - Quotes store both the exchange time and the time the desk observed them. Freshness and fills use the
    observation time (R33).
  - For options a zero bid is real. Only indexes fall back to the last price (R11).
- **Fills and positions:**
  - Simulated fills happen in regular hours only, except the follow books' fills (R16, R43).
  - `Position.qty` is the number of spreads; prices are per spread (R18).
  - The governor compares positions on the underlying (SPX and SPXW count as one, R20).
  - Affordability is re-checked at fill (`unaffordable_at_fill`).
- **Parser:**
  - An unknown expiry is unresolvable, never "today".
  - The expiry is resolved from the posted time.
  - SPXW (PM) on third Fridays unless "AM" or "monthly" (R35).
  - Skip implausible credits, outside [0.10, width) (R35, R37).
  - Entries without a verb are dropped (R36).
  - "took" counts only with strikes (R38).
  - Cosmetic edits never re-open an alert, and an edit never re-opens an exited alert (R23).
- **Parser blind check:** failed its gate three times; attempts were stopped (R31, R41) and the result reported to
  the owner. Each fresh sample showed a new long tail of patterns.
- **rc_fade:**
  - The day's open comes from exchange time at or after 09:30, so the previous close is never the open.
  - The 60-minute versions take no entries after close − 75 min.
  - rc_fade_hold trades 0DTE only.
  - Stops and time exits close at the natural price.
  - On an early close, the 0DTE cutoff is close − 3 h.
- **premium:**
  - IV and delta use trading time.
  - It uses the farthest event-free expiry within 1–7 DTE.
- **Telegram:** a channel fault marks nothing as sent and logs one error a day; the backlog is never discarded.
- **Screenshot links:** a screenshot-linked exit acts when the screenshot arrived, not when Claude read it (no
  look-ahead).

## 2026-12-02

| # | Who | Decision | Why |
|---|---|---|---|
| D-1202-7 | Owner | **Approach C:** several books on paper at once; only winners go live; plus a one-off Santa experiment | Both A (RC-style) and B (premium) inside one engine, judged on the same days |
| D-1202-6 | Owner | **Products:** index options (SPX, NDX, XSP, RUT and the minis) plus ETFs and tickers. **No futures** | |
| D-1202-5 | Owner | **Both alerts and an auto-trading bot** | |
| D-1202-4 | Owner | **Brokers:** Schwab for quotes and live trading (the $1k live account is a Schwab margin account with spread approval, confirmed Dec 3). Paper = simulated fills on Schwab quotes. **No Interactive Brokers** (account and data rules). Robinhood and Webull not used | Schwab has no API paper trading |
| D-1202-3 | Owner | **$1,000 live to start,** at Schwab, as soon as a book passes the gate (spec 7). Santa rally trade as a labelled experiment | |
| D-1202-2 | Owner | **The books have their own Telegram bot and private group,** never v0.2's chat. **v0.2 (`options-desk` unit) is never touched** | Isolation |
| D-1202-1 | Owner | **RC subscription cancelled; access ends Dec 17.** OptionT1 (free) stays as the live benchmark. Research archive kept outside the repo (`rc-archive`) | |

---

## Standing rules (apply to everything)

- **Secrets:**
  - API keys, codes and 2FA never go in chat. They live only in the droplet `.env`, put there by the owner.
  - `.env` files are not read.
  - The Telegram bot token is never printed or logged.
  - TradeWise's Telegram session file is never copied.
- **Deploys:**
  - Deploy with ssh + `git archive`, never GitHub, and don't push.
  - Every production deploy needs the owner's explicit OK.
  - Normally only `options-desk-paper` is restarted.
- **Privacy:**
  - No real channel message text or screenshots in the repo, tests, commits or reports.
  - Archives and `docs/research/r8s8/matched_spreads.csv` stay untracked.
  - Statements stay local, account numbers are masked, and personal details are never repeated.
- **Hands off:** v0.2 and `desk/alerts_rc.py` behaviour are not changed.
- **Droplet:**
  - No full-day replays by hand on the droplet (it has ~1 GB RAM and once froze for 15 minutes). Copy the database
    locally instead.
  - Back up `books.db` only between 17:00 and 20:00 ET.
- **New behaviour needs the owner's approval.** Research enables nothing on its own.
- **2026 data is development data.** Only forward paper results count toward the live gate. A rule change to a
  book restarts its window; new ideas go in as new versions next to the old.
