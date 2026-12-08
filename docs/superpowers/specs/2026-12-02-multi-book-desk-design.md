# Multi-book desk: RC-style alerts and an auto-trader that only goes live on evidence

Date: 2026-12-02. Branch: `design/beat-the-alerts`. Status: approved for paper implementation by the owner on 2026-12-03, after three review passes. Live release still needs the section 7 prerequisites.

Builds on:
- `docs/2026-12-02-roadmap-beat-the-alerts.md`
- the research in `docs/research/`, especially `2026-12-02-rc-direction-calls.md`, `2026-12-02-r8-s8-levels.md`
  and `2026-12-02-rc-indicator-guide.md`
- the running v0.2 paper bot (`desk/runner.py`)

## 1. Intent

The owner followed the RC alert channels through 2026 and lost money. The RC subscription ends on Dec 17. The owner
wants their own desk with two outputs:
- **alerts** in the RC style, which they can trade by hand
- **an auto-trading bot** that places the same trades itself

The goal is to make money back, starting with a small live account this month. One reason for the timing is the
year-end "Santa rally".

What the research established, and what this design is built around:

- **RC's direction calls are a coin flip.** 806 SPX/SPY spread alerts in 2026 were right 48–51% of the time at
  every horizon from 5 minutes to the close. His style is to fade the day's move after a small turn, and sell at
  the money.
- **His trades look like wins because of how they're built,** not because of the direction:
  - an at-the-money spread plus a 35–40% take-profit is touched by ordinary noise (about ±9 SPX points within an
    hour)
  - held to expiry, the same trades averaged about −$1
- **The owner's 2026 losses came from three habits:** holding to expiry, overlapping and stacked trades, and
  "double size" calls. Closing early made +$40k; holding cost −$82k.
- **So any edge has to come from structure, exits and discipline:** where to sell, how much to risk, when to take
  profit and stop. Option sellers being paid a premium over realised moves is the one effect with long-run
  evidence.
- **The Santa window** (last 5 trading days of December plus the first 2 of January):
  - up in 76% of years since 1951, averaging +1.2%
  - weaker recently: 70% of years and +0.55% since 2006, and down in 2023, 2024 and 2025
  - it is a tilt, not a sure thing

### The core experiment

The desk is built around one experiment that has an answer even if every independent strategy fails: **if the owner
followed OptionT1 with fixed capital, would the desk's rules have produced a better result over the same days?**

| Book | Behaviour | Question it answers |
|---|---|---|
| `t1_follow` | Every supported OptionT1 alert at 1 contract, within available capital; alert exits honoured; overlaps kept; the rest settles per contract | What could a one-contract follower actually earn? |
| `t1_disciplined` | The same alert stream, through the governor, with the desk's exits; every rejected alert is logged with its reason | Does discipline improve the owner's existing source of ideas? |
| `rc_fade` | Own entries from the ATR move and first turn; the same risk budget and execution as `t1_disciplined` | Does the desk gain from generating its own entries? |
| `premium` | Own entries when implied vol exceeds realised by the threshold, with explicit strike bounds, product eligibility and event rules | Does selective premium selling earn its place? |

- **Reported separately:** `rc_follow` (until Dec 17) and `santa` (one trade). Neither contributes trades to another
  book's qualification.
- **First milestone:** one complete trading day replayed end to end through `t1_follow` and `t1_disciplined`. The
  deliverable is two independently reproducible equity curves and an explanation of every dollar of difference. It
  comes before more products or the live executor (section 8).

## 2. Goals, non-goals, anti-goals

**Goals**
- One engine runs several strategies ("books") side by side on paper. Every trade idea goes out as a Telegram
  alert and, where enabled, is executed by the bot.
- **Products, each traded only when its options trade:**
  - Index options: SPX, XSP, NDX, XND, RUT, MRUT.
  - ETF options: SPY, QQQ, IWM.
  - Single-stock options from a watchlist.
- **A daily and weekly scorecard** comparing every book with an OptionT1-follow benchmark and with each other.
- **Real money only behind a book that has passed its pass/fail test,** or behind an explicitly labelled one-off
  experiment (the Santa trade). Live starts with $1,000.
- **Live as early as December 2026,** for the Santa trade if the owner enables it.

**Non-goals (v1)**
- Futures. Neither Alpaca nor this design trades them.
- Trading shares in the new 23-hour session. It is used for data only (section 6.6).
- Copying RC's direction logic. There is nothing to copy (section 1).
- A web UI. Telegram plus written reports is enough.
- Changing or replacing the running v0.2 bot.

**Anti-goals (a failure even if it "works")**
- Any position whose maximum loss isn't known and capped before the order is sent.
- Holding short options into expiry or into a scheduled data release.
- Stacking: a new order that widens an existing position or overlaps it on the same expiry and side.
- Size multipliers ("double size", "don't miss").
- A scorecard that counts "booked gains" instead of net P&L after costs.
- A live order the owner didn't enable.

## 3. Constraints

- **Accounts:**
  - **Schwab** (official Trader API, the desk's own developer app):
    - quotes and chains for index and ETF options
    - the live executor; the **live $1,000 account is at Schwab** (owner, Dec 2)
  - **No Interactive Brokers.** The owner decided on Dec 2 that its account and market-data rules are too much for
    now.
  - **Alpaca** stays with the v0.2 bot. The new unit only uses Alpaca for market data: minute bars and overnight share
    quotes.
  - Robinhood and Webull are not used.
- **Schwab has no API paper trading** (paperMoney only works inside thinkorswim). So:
  - **the bot's paper trades** are simulated fills on Schwab's live bid/ask (`sim`, section 6.4)
  - **the owner may also enter alerts by hand** in thinkorswim paperMoney, as a second, independent check
- **Schwab app:** Schwab allows an individual only one developer app, so the desk **shares TradeWise's app** (same
  key, secret and callback URL) but keeps **its own login and token file**, separate from TradeWise's (option A,
  chosen by the owner on 2026-12-03). Refresh tokens expire after 7 days, so the owner re-logs-in weekly in a
  browser, prompted by Telegram.
  - **Login isolation test, before any recording:** Schwab says a new OAuth login invalidates the app's current
    access token. Whether TradeWise's refresh token survives the desk's login is unconfirmed. So the first desk
    login is done outside market hours, and TradeWise is checked straight after it, after its next token refresh,
    and the next morning. If TradeWise breaks, fall back to option B: the desk reads TradeWise's token file
    read-only and never refreshes it.
  - **Either side's weekly login can kill the other's access token.** Both must recover by refreshing on a 401.
  - **Shared request limit:** the desk uses at most 60 Schwab requests a minute, half the app's limit as reported
    (about 120, unconfirmed). It batches quotes, up to 200 symbols per request, and backs off on 429.
- **Alpaca can't trade index options.** ETF/stock options and shares only, with real paper trading.
- **Live capital is $1,000 to start.** The owner said spreads are allowed in a cash account at collateral =
  width − credit, but Schwab's published terms say spreads need a margin account (or IRA limited margin) with
  spread (Level 2) approval. Margin accounts also have a FINRA minimum of $2,000 equity.
- **Live account (owner, Dec 3):** the Schwab account is a **margin account with spread approval**.
  - The bot still checks the account type and options level through the API at start-up, and every live order
    against reported buying power.
  - **Live capital is a configured figure** (`LIVE_CAPITAL=1000`), not the account's total equity. The $100/$300
    limits apply to it even if the account holds more.
  - **Robinhood** (a cash account with spread approval) has no options-trading API. It can only be used to place
    alerts by hand.
- **The 23-hour session (from Sun Dec 6, 9 pm – 4 am ET):**
  - covers stocks and ETFs only, limit orders only
  - stock and ETF options still trade only in regular hours
  - Cboe's overnight session covers some index options (SPX, XSP); whether Schwab's API accepts orders in it is
    unverified
- **RC Premium and 2K access ends Dec 17.** OptionT1 stays (free) and is the live benchmark.
- **Security and deployment:**
  - API keys live only in `/opt/options-desk/.env` on the droplet
  - deploys use ssh + `git archive`, never GitHub
  - statements and the channel archive stay out of the repo
- **Runtime:** a Python 3 package `desk` on the droplet, with SQLite, APScheduler and systemd units, as today.

## 4. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | **RC-style only.** Near-the-money 0–2 DTE spreads several times a day, fading the day's move after the first turn, with our exits and risk rules. | Familiar, many alerts; the year of data says break-even before costs | One book inside C |
| B | **Premium seller only.** Fewer spreads beyond the expected move, 1–7 DTE, only when options are rich vs realised moves | The one effect with long-run evidence; few trades a week, occasional sharp losing days | One book inside C |
| **C** | **Several books on paper at once, only winners go live**, plus a one-off Santa experiment | More to build up front; the scorecard is needed from day one | **Chosen by the owner** (Dec 2) |

## 5. Decided by the owner

- Approach C.
- Products: index options (SPX, NDX, XSP, RUT and their minis) plus tickers. No futures.
- Both alerts and an auto-trading bot.
- Brokers: Schwab for quotes and live trading (the $1k live account is a Schwab margin account with spread approval). The bot's paper trades are simulated on Schwab quotes, and the owner may also enter alerts by hand in paperMoney. No Interactive Brokers for now. Robinhood and Webull are not used.
- $1,000 live to start, as soon as possible, at Schwab, on a margin account with spread approval (owner, Dec 3).
- Santa rally trade as an experiment this December.

## 6. Design

### 6.1 Shape

```
market data ──► books (pure: snapshot → trade ideas) ──► governor (risk rules) ──┬─► Telegram alert
 Schwab: index chains + index quotes                                             └─► executor
 Alpaca: ETF/stock chains, minute bars, overnight share quotes                        ├─ sim (Schwab quotes)
 calendar: holidays, events                                                           ├─ Alpaca paper / live
                                                                                      └─ Schwab live (gated)
positions + fills ──► manager (exits each minute) ──► same executors + alerts
everything ──► journal (books.db) ──► scorecard (daily / weekly)
```

- **A new systemd unit, `options-desk-books`, with its own database `data/books.db`.** The v0.2 bot
  (`options-desk`, `desk.db`) keeps running untouched.
- **No interference with v0.2:**
  - separate unit, database and Telegram bot
  - no orders on v0.2's Alpaca paper account
  - `desk.db` is opened read-only, for fill calibration only
  - the only shared item is the Alpaca data key, used to read quotes
- **Shared code is reused:**
  - `desk/broker/alpaca.py`
  - `desk/alerts.py` (Telegram send)
  - `desk/ta/indicators.py` (Wilder ATR)
  - the order-ladder ideas in `desk/runner.py` (reprice steps, don't-chase, stale-order handling, cancel retries)
- **Books are pure functions,** so they can be unit-tested and replayed.
- **Shared observations, isolated capital:** every simulated account sees the same timestamped alerts, quotes,
  calendar and contract definitions.
- **The journal is a log of events.** For every decision it stores:
  - the source alert or signal and its observation time
  - the contract and the quotes used
  - the order intent
  - acceptance or the rejection reason
  - fills, and the eventual exit or settlement

  An edited alert is a new timestamped event, so a replay reconstructs what the desk knew at the time.
- **Acceptance tests in the spec:**
  1. Running the books in reverse order gives identical per-book trades and equity curves.
  2. Replaying an alert, or restarting after an order was submitted, produces exactly one economic position. If a
     broker response was lost, the executor reconciles the outstanding order before any retry.
- **Quote recording:** from day one, the desk records the option quotes of every alerted or candidate contract
  minute by minute. There is no SPX option history to replay otherwise, so these recorded quotes are what the first
  milestone and every later replay run on.
  The recorder polls from 20:00 ET the evening before a session day through 17:00 ET on it (close + 60 min, which
  keeps the settlement retries), so `t1_follow`'s out-of-hours fills have quotes (ruling R44 of 2026-12-03).

### 6.2 Books (v1)

Every book declares its products, schedule, structure and exits. The parameters below are the v1 starting values;
none is fitted further on 2026 data, which is development data (section 7).

**`rc_fade`: approach A, the RC-style benchmark-plus-discipline**

| Item | Rule |
|---|---|
| Trigger | Underlying moved ≥ 0.25 × ATR(14) from the open, made a new day extreme within the last 30 min, then retraced ≥ 0.05 × ATR from it (the "first turn") |
| Side | Fade: bear call after an up-move, bull put after a down-move |
| Structure | Short strike = nearest listed strike at or just beyond the current price on the faded side; width per product (6.3); 0DTE before 13:00 ET, else next expiry |
| Exits | Take profit at 40% of credit, stop at 2× credit, time exit at 15:45 ET on expiry day or 60 min after entry, whichever comes first |
| Frequency | At most 3 entries per underlying per day, never two open at once on the same underlying |

**`premium`: approach B**

| Item | Rule |
|---|---|
| Filter | Implied vol at the target expiry ≥ 1.2 × realised vol over the last 10 days (from daily closes); no event within the trade's life (6.5) |
| Side | With the 20/50-day trend (the existing `trend()` in `credit_spread.py`), or both sides as an iron condor when there is no trend |
| Structure | 1–7 DTE; **abs(short delta) ≤ 0.20** (so a put at −0.40 fails) and, with EM = 1.0 × expected move to expiry (from the ATM straddle): **put short strike ≤ min(spot − EM, today's low)**; **call short strike ≥ max(spot + EM, today's high)**. Width per product (6.3). Worked examples in 6.7 are test fixtures |
| Exits | Take profit at 50%, stop at 2× credit; close by 15:30 ET on the day before expiry |
| Frequency | At most 1 new position per underlying per day |

**`santa`: one-off experiment**

- **Trade:** one bull put spread on XSP (SPY if XSP isn't tradable), entered Dec 23 between 15:00 and 15:45 ET,
  expiring Jan 5–6, 2027.
- **Short strike:** about 0.25 delta.
- **Max loss:** ≤ $100, so it fits the live daily cap (6.3) with no special case.
- **Exits:** take profit at 50% or stop at 2× credit. Otherwise close on Jan 5 at 15:30 ET.
- **Tagging:** labelled EXPERIMENT in every alert and on the scorecard, and never counted toward any book's pass
  mark.

**`t1_follow`: the literal benchmark (decides qualification)**
- **Not subject to the governor** (6.5). It copies what a follower does:
  - **Entries:** every priceable OptionT1 credit-spread alert at 1 contract, including overlapping and stacked alerts.
    "Double size" is ignored.
  - **Exits:** only when an alert says to close or book gains (linked by the parser to that trade, or applied to every
    open trade it names). Otherwise the trade is held to expiry.
  - **Variants and buying power:**
    - **`t1_follow/unlimited`:** no capital limit; collateral is tracked, never used to block. It describes the
      channel only and is never a comparator.
    - **`t1_follow/10k`:** funded with $10,000 cash. An alert whose collateral doesn't fit the remaining cash is
      recorded `unaffordable`. **This is the qualification comparator** (section 7).
    - **`t1_follow/1k`:** funded with $1,000, reported for coverage only.
  - **Fills:** the same `sim` model as every book (6.4). The clock starts when the desk **received** the alert (the
    reader's `read_at`), not the message's posted minute. A fill needs a quote observed after receipt plus the
    modelled submission delay. The limit is the alert's quoted credit if given, else mid at that moment. An unfilled
    limit expires after 10 minutes and is recorded as unfilled.
  - **Any hour (owner decision 2026-12-03, ruling R43):** `t1_follow` does what the owner does, blindly, so it is not
    limited to regular hours. Its entries and channel exits fill pre-market, after-market or overnight whenever every
    leg has a live quote (seen within 5 s, observed at least 2 s after submission); the entry deadline is receipt +
    10 minutes. If no leg-complete live quote exists at all in that window (that contract's market is shut), the
    entry gets a second window at the next regular open + 10 minutes. The log records which window filled it.
  - **Settlement:** index options settle at their official settlement value (AM or PM per contract, cash). ETF options
    settle at intrinsic value from the 16:00 close, with assignment of an in-the-money short assumed.
  - **Capital:** each variant has its own balance. An alert whose collateral doesn't fit the remaining cash is recorded
    as `unaffordable`, not substituted. Replacing an SPX alert with XSP would be a different trade and would need its
    own named benchmark.
  - **Coverage funnel**, reported weekly per variant: alerts received → supported (parsed and priceable) →
    affordable → filled → closed.

**`t1_disciplined`: the same alerts, with the desk's discipline**
- Consumes exactly the alert stream `t1_follow` sees, with the same receipt-time fill rule.
- **Variants:** `/10k` and `/1k`, matching `t1_follow`'s funded variants.
- **Entries:** the governor's checks apply in full (time rules, events, whole-position and overlap check, daily cap,
  no multipliers). Every rejection is logged with its reason.
- **Entries received before the open (owner decision 2026-12-03, ruling R42; amended 2026-12-08):** an alert
  received pre-open, overnight or over a weekend is held and decided by the governor at 09:30:00 ET of its session
  (that is the governor's clock), with a 09:40:00 deadline (was 09:45/09:55 until 2026-12-08). An alert received
  from 09:30 is decided at receipt. A channel exit before 09:30 cancels the held entry (`exited_before_decision`).
  `t1_disciplined` still fills only in regular hours.
- **Exits:** whichever comes first of:
  - take profit when the cost to close ≤ 60% of the entry credit (that is, 40% of the credit kept)
  - stop when the cost to close ≥ 2× the entry credit
  - time exit at 15:45 ET on expiry day (15:30 for American-style ETF options)
  - the event exits in 6.5
  - a channel close or "book gains" for that trade
- **After the desk has exited,** a later channel close for that trade is logged and ignored.
- **Pairing:** every `t1_follow` and `t1_disciplined` record carries the source alert's ID, so the weekly decision
  report (6.8) can pair them. Every alert filled by at least one book falls in exactly one of three groups (an alert
  neither book filled appears in the coverage counts and contributes zero to the difference):
  1. **follower-only:** skipped by discipline, or rejected by the governor
  2. **disciplined-only:** for example, an early exit freed collateral that the follower still had tied up
  3. **both filled:** the difference here comes from changed exits
- **The three groups must add up to the full difference** in the two books' equity. Positions still open at the
  report cutoff use the same cutoff mark as the equity curve.
- **Launch:** starts the same day as `t1_follow` (section 8).
- **Plumbing:** the Telegram channel reader (`desk/channels.py`, `channels.db`) and the RC alert parser, moved from
  `docs/research/r8s8/` to `desk/alerts_rc.py`.
  - **Reader change needed:** today the reader subscribes to new messages only and ignores repeats of a message ID
    (`unique(channel, message_id)`). It must also subscribe to edits and deletions and store each as a separate
    timestamped event, keeping the original.
  - **Replay test:** neither a quote from before receipt nor a later edit can improve the original fill. An edit can
    only create a new, later decision.
- **Until Dec 17,** `rc_follow` follows RC Premium the same way, for information.

### 6.2a Owner rulings for milestone 2 (2026-12-03)

- **R50 (2026-12-03):** `t1_follow`/`rc_follow` sell at the market. The entry limit is the natural credit (combo bid) of the first leg-complete live quote observed at least 2 s after receipt. The alert's own credit is kept for reporting as `alert_price`.
- **R51 (2026-12-03):** a generic exit ("take gains" with no strikes or side) links only to the spreads named in a screenshot from the same channel, posted within ±120 s. Otherwise it is `exit_unlinked`. The latest-trade inference is removed.
- **R52 (2026-12-03):** a conditional exit ("when/if/once you see … in gains, book …") is not an exit.
- **R53 (2026-12-03):** `rc_fade` trades XSP. An SPX 5-wide at-the-money spread exceeds the $200 per-trade cap. Width 2 on 10k, 1 on 1k.
- **R54 (2026-12-03):** `premium` trades XSP and SPY, width 2 on 10k and 1 on 1k. It is evaluated every 30 min from 10:00 to 15:00 ET.
- **R55 (2026-12-03):** the paper runner re-runs today's replay to "now" every 60 s, rather than keeping a long-lived incremental engine.
- **R56 (2026-12-03):** the pre-registered tuning variants listed in Tasks 7 and 8 of the milestone 2 plan (`docs/superpowers/plans/2026-12-04-books-milestone-2.md`): `rc_fade` (0.40, 2.0, 60), `rc_fade_tp30` (0.30, 2.0, 60), `rc_fade_hold` (0.40, 2.0, None), and `premium` (1.2), `premium_iv11` (1.1), each in 10k and 1k.
- premium picks the farthest event-free expiry within 1–7 DTE (controller ruling 2026-12-03, before the freeze).

### 6.3 Products, sizing and schedules

| Product | Where | Strikes / width | Paper sizing ($10k reference) | Live ($1k) |
|---|---|---|---|---|
| XSP | Schwab | $1 strikes; 1–5 wide | yes | yes, 1–2 wide |
| SPX | Schwab | 5 wide | yes | no (too large) |
| NDX / XND | Schwab | NDX 25 wide; XND as available | yes | XND only, if a width fits the cap |
| RUT / MRUT | Schwab | RUT 5–10 wide; MRUT 1 wide | yes | MRUT only, if it fits |
| SPY, QQQ, IWM | Schwab (Alpaca quotes as backup) | $1 strikes; 1–5 wide | yes | yes, 1–2 wide |
| Single stocks | Schwab | $1–5 | yes (`premium` only) | no in v1 |

**Account variants.** Each has its own simulated balance, and the cap is checked per 6.5 using natural-price marks:

| Variant | Starting balance | Max loss per trade | Daily loss cap | Open risk cap |
|---|---|---|---|---|
| Full-size paper (each book) | $10,000 | $200 | $500 | $3,000 |
| Live-sized paper copy (each book) | $1,000 | $100 | $100 | $300 |
| Live account (all live books together) | `LIVE_CAPITAL` ($1,000), not total account equity | $100 | $100 | $300 |

- Live orders are also checked against the broker's reported buying power.
- The section 7 gate uses the **live-sized copy's** own figures.
- **Contracts:** 1 per trade. No multipliers, ever.
- **American-style ETF and stock options:** closed before the final 30 minutes of expiry day, and before an
  ex-dividend date when the short leg is in the money, to avoid assignment. Index options are European and
  cash-settled.

### 6.4 Executors

- **`sim`:** the one fill model for every paper book and product.
  - **When an order can fill:** only after the decision time plus a modelled submission delay (default 2 s), on fresh
    quotes for **all** legs (no leg quote older than 5 s), and only at a price that satisfies its limit. Regular hours
    only, except `t1_follow` orders, which fill at any hour (ruling R43 of 2026-12-03, section 6.2). `t1_follow`/`rc_follow` entry limits follow R50 (section 6.2a).
  - **What it costs:** for a combo quoted at bid B / ask A (width W = A − B), with an improvement fraction f
    (starting at 0.5, set by calibration):
    - **Selling for a credit** (entries): executable credit = B + f × W. A sell limit fills if executable credit ≥
      the limit, and fills at the limit.
    - **Buying for a debit** (exits): executable debit = A − f × W. A buy limit fills if executable debit ≤ the
      limit, and fills at the limit.
    - **Fixtures** (combo $0.80 / $1.20): f = 0 gives a $0.80 credit and a $1.20 debit, the natural prices. f = 0.5
      gives $1.00 on both sides. A sell limit of $0.80 fills at f = 0.
  - **Deadlines:** an unfilled order is cancelled at its deadline (10 minutes for entries) and recorded as unfilled.
  - **Exits** work the same way in reverse.
  - **Costs:** commission and fees per contract, including Schwab's index-option fees.
  - **Stale data:** missing or stale marks are recorded explicitly, never filled in silently.
- **The new books never place orders on the v0.2 bot's Alpaca paper account,** so v0.2's nightly reconcile is
  unaffected.
- **`schwab_live`:** real index and ETF option orders on the $1k Schwab account, used only when a book is enabled
  for live. It's dry-run first (orders built and previewed, not sent).
  - **If the desk app isn't approved by Dec 18:** `santa` is still alerted. The owner can place it by hand at Schwab
    (or Robinhood), the bot tracks it as a manual live position, and the owner closes it by hand when the bot alerts
    an exit.
- **Calibration of `sim`:** it covers every submitted limit, not just the ones that filled.
  - **Replay:** every order the v0.2 bot submitted to Alpaca paper (read-only from `desk.db`: limit, submit time,
    reprices, cancel time, fill or no fill) is replayed through `sim` on the quotes of the same minutes.
  - **Fill outcome:** a table of filled vs not filled, `sim` against Alpaca. Target: `sim` fills no more than 5% of
    the limits Alpaca left unfilled.
  - **Fill price:** average gap ≤ $5 per spread where both filled.
  - **Coverage** is reported per product.
  - **Index spreads aren't verified by this check**, because v0.2 only trades ETFs. Index-option `sim` results carry
    an "uncalibrated" flag on the scorecard until real index fills exist. Those come from the owner's paperMoney
    fills (`fill <id> <price>`, and `nofill <id>` for a limit that didn't fill) or from first live fills.
  - The weekly scorecard shows all of the above.

### 6.5 Governor (applies to every candidate book including `t1_disciplined`, every variant and the live account; not to `t1_follow` or `rc_follow`)

- **Whole-position check:** before any order, compute the combined position per underlying and expiry. Reject if
  it widens a spread, removes a protecting leg, overlaps a strike already short, or pushes max loss over the cap.
- **Time rules:**
  - ~~no entries in the first 15 min of regular hours~~ removed by the owner 2026-12-08: entries are allowed from
    09:30 for every book (rc_fade also evaluates from 09:30, was 09:45)
  - no entries from 10 min before to 15 min after a scheduled event: FOMC, CPI, NFP, PCE and GDP, from a dated
    calendar file kept in the repo and refreshed weekly
  - no new 0DTE entries after 15:00 ET
  - nothing short held into the final 15 min of expiry day
- **No stacking after losses:** two losses on one side and underlying in a day close that side for the day.
- **Daily loss cap, enforced by reserving room in advance:**
  - Applies to each simulated account with its own limits (6.3 table) and to the live account.
  - **Start-of-day equity (E0)** is adjusted for deposits and withdrawals. It is the marked equity at the previous session's final mark (16:00 ET for ETF options,
    16:15 ET for index options). A loss between yesterday's close and today's first mark counts toward today.
    The first mark of the day is taken at the open.
  - **Marking:** open positions are marked every minute at the cost to close at the natural price (ask for short
    legs, bid for long legs), not at mid.
  - **Current loss** = E0 − marked equity.
  - **Reserved** = for each open position, its max loss minus its current marked loss; plus the full max loss of
    every working entry order, as if all of them fill. A working exit releases capacity only after its fill is
    confirmed.
  - **A new order is accepted only if** current loss + reserved + the new order's max loss ≤ the daily cap. This
    formula is the only limit on how many positions can be open at once. With $100 trades under a $100 cap it allows
    one; with smaller trades it allows more.
  - **Positions carried overnight are reserved too.** If their reserve alone exceeds the cap at the open, no new
    entries that day.
  - **Breaches are scored from the minute-by-minute equity ledger:** any minute where E0 − marked equity exceeds the
    cap is a breach for that day. That includes gaps through a stop and days with no new order. Blocking later
    orders doesn't erase it.
  - **Three things are recorded separately** each day for each account:
    1. entry halts (an order refused by the cap check)
    2. the worst marked loss (max of E0 − marked equity)
    3. the worst marked loss plus the exposure of working orders at that minute

    Only (2) decides a breach.
  - This replaces the after-the-fact check in `desk/risk.py` (`day_pnl <= -cap`) for the new books. v0.2 keeps its
    own.
- **Live gate:** a book trades real money only if all of these hold:
  1. its name is in `LIVE_BOOKS` in `.env` (empty by default)
  2. it has passed its gate (section 7), or it is `santa`
  3. for the first 4 live weeks, the owner confirms each **entry** in Telegram (reply `Y <id>` within 2 minutes;
     silence = no entry)
- **Exit authority is granted at entry.** Confirming an entry authorises every exit that position's rules can
  trigger: take profit, stop, time exit, event exit, expiry exit and kill-rule close. Exits never wait for a reply.
  The owner can also send `close <id>` at any time.
- **The manager keeps every live position until Schwab confirms it's closed:**
  - **Positions survive restarts:** on start-up the manager reloads open and closing positions from `books.db`,
    checks them against Schwab's positions and orders, and resumes managing them.
  - **Order intents are saved before sending.** Every live order intent (book, legs, quantity, limit, time) is saved
    as `submitting` before it's sent.
  - **On restart, unresolved intents are reconciled first.** Schwab's orders since the intent time are searched for a
    match on legs, quantity and limit.
    - **Match found:** the order is adopted and managed.
    - **No match, and the intent's window has passed:** the intent is marked `not_sent`, never retried blindly.
    - **Ambiguous:** new live entries are blocked and the owner is alerted until it's resolved.
  - **Unknown Schwab positions:** anything at Schwab the journal can't attribute is alerted, never touched, and new
    entries on that underlying are blocked while it's unresolved.
  - **Closing orders that don't fill:**
    - the close ladders from mid toward the natural price every minute
    - if it hasn't filled after 5 minutes at the natural price, it pays up to 0.05 beyond natural and alerts the
      owner
    - for a mandatory exit within 20 minutes of expiry, it keeps crossing in 0.05 steps up to the spread's width
      and alerts every step
  - **When a kill rule fires:**
    - working live entries are cancelled
    - no new live entries are accepted
    - open live positions stay under live management with their exits until closed
    - the books' paper copies continue
- **Tests:**
  - a crash after Schwab accepts an entry but before the response is saved, which must end with exactly one broker
    order and one managed position
  - a missed `Y` reply (no entry is placed), a missed reply while a stop is due (the exit still goes), a
  service restart with an open position and a working close, an unfilled close near expiry, and a kill rule with a
  working entry plus an open position.

### 6.6 The 23-hour session

v1 uses the overnight session for **information only**:
- **SPY/QQQ/IWM overnight share quotes** (via Alpaca) are logged. The overnight move and gap go into the morning
  snapshot as features the books can use later; no v1 rule uses them yet.
- **The manager posts a pre-open Telegram note at 9:00 ET:** overnight move, gap vs the prior close, distance of
  every open short strike from the indicated open, and any position at risk.
- **Cboe overnight index-option trading:** the builder verifies whether Schwab's API accepts SPX/XSP orders in that
  session. If it does, `premium` may enter or exit XSP/SPX there later, as a separate approval. It is not in v1.

### 6.7 Alerts

- **Separate Telegram from v0.2** (owner, Dec 2): the books use their own bot and their own private group (the owner
  and the bot only), never v0.2's chat. A group rather than a channel, because the owner's `Y <id>` and
  `fill <id> <price>` replies have to reach the bot.
- **Settings:** `BOOKS_TELEGRAM_BOT_TOKEN` and `BOOKS_TELEGRAM_CHAT_ID` in the droplet `.env`.
  - The books never fall back to v0.2's `TELEGRAM_*` settings; if their own are missing, they log and don't send.
  - The bot only accepts commands from that chat ID.

The same message goes to the owner whether the trade is paper or live:

```
[premium] PAPER live-sized  #42  XSP bull put  exp 2026-12-11
SELL 673P / BUY 672P   qty 1
Limit credit $0.18 (don't chase below $0.15)
Max loss $82 · collateral $82
Take profit: buy back at $0.09 · Stop: $0.36 · Time exit: 12/10 15:30 ET
Why: IV 1.35× realised, trend up; spot 686.2, EM 12.8 → put bound min(673.4, day low 682.0) = 673.4; 673 ≤ 673.4
```

Worked fixtures for the strike rule (6.2), each also requiring |delta| ≤ 0.20:
- **Put (reviewer's case):** spot 680, EM 7, day low 675 → bound min(673, 675) = 673 → short put ≤ 673.
- **Call (mirror):** spot 680, EM 7, day high 684 → bound max(687, 684) = 687 → short call ≥ 687.
- **Put:** spot 686.2, EM 12.8, day low 682.0 → bound 673.4 → highest eligible short strike 673.
- **Call:** spot 686.2, EM 12.8, day high 689.5 → bound max(699.0, 689.5) = 699.0 → lowest eligible short strike
  699.

- **Follow-ups for each trade:** filled at X, take profit hit, stop hit, closed with net P&L.
- **Live trades:** the header reads LIVE. For the first 4 weeks entries wait for the `Y <id>` confirmation; exits never wait (6.5).
- **Other messages:**
  - the 9:00 ET pre-open note
  - a 16:15 ET daily scorecard
  - a Friday weekly report
  - the Schwab weekly re-login reminder

### 6.8 Scorecard

Every book gets the same report:
- net P&L after costs
- max drawdown
- worst day
- daily cap breaches
- number of trades
- average win and average loss
- break-even win rate and actual win rate
- open risk

- Shown next to `t1_follow` (and `rc_follow` until Dec 17). Every number traces to journal rows and quotes.
- **The coverage funnel** for the follower books (6.2).
- **The decision report** (weekly, and at every gate):
  - paired daily P&L difference vs the comparator
  - the share of the advantage that came from the single best day
  - for `t1_follow` vs `t1_disciplined`, the three-group split (follower-only, disciplined-only, both filled), summing to the full equity difference

## 7. Gate for real money

- **This section is the single live policy.** The roadmap's Phase 6 points here.
- **2026 is development data.** The research that shaped these books used it, so no 2026 backtest counts as
  confirmation. Only forward paper trading does. Each book's parameters, costs and scoring are frozen at its first
  forward session, and a rule change restarts its window.
- **First small live run:** judged on the book's **live-sized paper copy** (the same contract sizes it would trade
  live). The copy needs at least 4 weeks and at least 30 of its own closed trades, with:
  - positive net P&L after costs
  - **performance vs the funded follower, at equal capital:** the candidate's **$10k copy** must have higher net P&L
    than `t1_follow/10k` over identical dates, with max drawdown and worst day no worse. No scaling between account
    sizes.
  - **operational fitness at live size:** the candidate's **$1k live-sized copy** must have positive net P&L after
    costs and zero breaches of its $100 daily cap, scored from its equity ledger (6.5)
  - **minimum comparator activity**, frozen before the clock starts: at least 20 filled `t1_follow/10k` trades in the
    window
  - if either count falls short (30 candidate closes, 20 comparator fills), the window extends for both
- **Why the funded $10k follower is the comparator:**
  - Most OptionT1 alerts are SPX spreads 10–15 wide, which a $1k follower can't afford, so `t1_follow/1k` would trade
    too little to compare against. It's reported for coverage only.
  - The unlimited ledger can carry more simultaneous collateral than any real account, so it describes the channel
    but never sets the bar.
- **Live release is a separate decision.** Passing the gate makes a book *eligible*. Enabling it also needs:
  - verified spread permissions on the actual Schwab account
  - a confirmed order preview for the intended product and size
  - a successful restart-and-reconcile drill
- **Wording:** a 4-week, 30-trade pass qualifies a small operational pilot only. The claim that the desk "beat the
  alerts" is reserved for the longer standard below, reported with its dates, trade counts and dollar difference.
- **Before any size increase:** the roadmap's Phase 5 standard. That means at least 8 weeks and 60 of the book's own
  closed trades, positive net P&L, higher than every forward comparator, drawdown and worst day no worse, and zero
  breaches.
- **`santa`:** exempt as a labelled experiment, live only if the owner adds it to `LIVE_BOOKS`.
- **Kill rules:**
  - live drawdown of $200 from peak → all live books stop new entries and go back to paper; open live positions stay
    managed until closed (6.5); the owner reviews
  - any governor bug → the same

## 8. Timeline

| Dates | What |
|---|---|
| Dec 3–7 | Event journal, alert parser (with the blind-labelled check), quote recorder, `sim` fill model, governor, `t1_follow` and `t1_disciplined`. Tests first. Quote recording starts as soon as a quote source is up |
| First recorded full day (target Dec 8–10) | **Milestone 1:** that day replayed end to end through `t1_follow` and `t1_disciplined`, with two reproducible equity curves and every dollar of difference explained. Acceptance tests: the credit/debit fill fixtures (6.4), and the three-group attribution summing exactly to the equity difference at the cutoff mark |
| Dec 4–8 (milestone 2) | Own books (`rc_fade`, `premium`) on paper; own books start their forward sessions on Dec 8. After milestone 1: `rc_follow` added; paper runs daily; alerts to the books Telegram group |
| After the login isolation test passes (weekend Dec 5–6) | Index books start on `sim` with Schwab quotes; `schwab_live` is built and dry-run |
| Dec 17 | Final RC archive export; `rc_follow` ends |
| Dec 18–22 | Live executor + Telegram confirmation tested with a paper dry run |
| Dec 23 | `santa` entry (paper always; live if enabled) |
| Jan 5, 2027 | `santa` exit; first weekly gate reviews from early January |

## 8a. Calls made after the builder check (proposals; the owner can override)

- **Paper books are fully isolated.**
  - One physical database, but each (book, sizing variant) has its own simulated account: starting capital,
    positions, working orders, equity marks and limits.
  - Paper books never block or net against each other. There is no cross-book ownership on paper.
  - The whole-position check runs per simulated account.
  - **Acceptance test:** replaying the same day's inputs with the books processed in reverse order gives identical
    per-book results.
- **The live account is shared, so ownership applies there only.**
  - A live position belongs to one book.
  - A live entry is refused (`owned_by_other_book`) if another live book holds the same underlying, expiry and side.
  - The whole-position check and daily cap run on the combined live account.
  - A refused live entry doesn't change that book's paper copies.
- **Benchmarks:** fully defined in 6.2.
  - A netted view of `t1_follow` is shown alongside.
  - Alerts that can't be priced (futures, single-leg, naked, image-only) are skipped and counted on the scorecard.
  - OptionT1 reposts the same RC wording (checked in the Dec 2 channel log), so the research parser carries over.
- **Two copies of every book from day one:**
  - a $10k full-size copy
  - a $1k live-sized copy (XSP/SPY/QQQ/IWM, 1–2 wide, $100 cap)
- **The section 7 gate has two parts:**
  - relative performance at $10k, against the funded `t1_follow/10k`
  - operational fitness at $1k, on the live-sized copy's own trades and cap
- Both copies keep running after a book goes live, so paper and live can be compared.
- **Events and multi-day holds:**
  - Before an 8:30 ET release (CPI, NFP, PCE, GDP), positions whose short strike is within 1.0× the expected move
    close by 15:45 ET the day before.
  - Positions further out may be held.
  - FOMC days: no new entries after 13:45 ET; 0DTE positions close by 14:00 ET.
  - `premium` may pick an expiry that spans an event only under the same 1.0× rule.
  - `santa` is exempt; no top-tier release falls between Dec 23 and Jan 5.

## 9. Left to the builder

- Module layout inside `desk/`, schema of `books.db`, and the exact APScheduler jobs.
- The Schwab client (OAuth flow; the owner re-logs-in weekly, prompted by Telegram, token storage outside the repo, quote and chain endpoints) and the exact fee table.
- How the `sim` fill model reads multi-leg quotes and cancels stale limits.
- The source of the event calendar (a hand-maintained file is fine).
- The format of the weekly report beyond the fields in 6.8.
