# Options desk books: project spec (current state, 2026-12-08)

What the desk is for, what it must do, and the rules each book follows today. It consolidates the approved
design of Dec 2–3 (`2026-12-02-multi-book-desk-design.md`, still the reference for the live policy and the
governor details) and every later decision (`docs/decisions-log.md`). Where they differ, this document and the
decisions log win. How it is built: `2026-12-08-books-desk-design.md`.

## 1. Purpose

The owner followed RC's alert channels through 2026 and lost money. RC access ends on **Dec 17, 2026**. The owner
wants a desk of their own that:
1. **posts trade alerts in the RC style** that they can trade by hand, and
2. **can trade them itself**, but only with real money once a book has earned it on paper.

**The question the desk answers:** do the desk's own rules (structure, exits, discipline, its own entries) beat
following the alerts with the same money on the same days?

### What the research established (and the desk is built on)

- **RC's direction calls are a coin flip.** 806 SPX/SPY calls in 2026 were right 51% of the time at 5 minutes,
  48% at 30 minutes and 48% at the close.
- **His high hit rate comes from how the trades are built:** at-the-money credit spreads plus a quick take profit
  are touched by ordinary noise. Held to expiry, the same trades averaged about −$1.
- **RC's style:**
  - his levels are the prior close ± k × ATR
  - he fades the day's move after a small turn has started, and sells at the money
  - he often posts before the open
- **The owner's 2026 losses came from three habits:** holding to expiry, overlapping and stacked trades, and
  "double size". Closing early made +$40k; holding cost −$82k.
- **So any edge has to come from structure, exits and discipline.** Option sellers being paid more than the moves
  that actually happen is the one effect with long-run evidence.

## 2. Goals, non-goals, anti-goals

**Goals**
- Several strategies ("books") run side by side on paper, on the same recorded quotes, each with its own money.
- Telegram alerts for each new decision, fill and exit, plus a daily scorecard and trade card.
- A fair comparison: the desk's books against a literal follower of the same channel.
- Real money ($1,000 at Schwab) only behind a book that passed the gate (section 7), or the labelled Santa
  experiment.
- The own books running and tuned on paper before RC ends on Dec 17.

**Non-goals (for now)**
- Futures.
- Trading shares in the 23-hour session.
- Copying RC's direction logic (there is nothing to copy).
- A web UI (a web page was offered for the trade card and deferred).
- Changing the v0.2 bot.

**Anti-goals (a failure even if it "works")**
- A live position whose maximum loss isn't known and capped before the order is sent.
- Size multipliers ("double size").
- Stacking a new order onto an existing position on a disciplined book.
- A scorecard that counts "booked gains" instead of net P&L after costs.
- A live order the owner didn't enable.

## 3. Sources and users

- **Channels read:**
  - **OptionT1**: free; the live benchmark after Dec 17.
  - **RC Premium**, plus a mirror that posts the same texts: until Dec 17.
  - **10kto50kchallenge 2026**: recorded only (single long options; not traded, see decisions-log O3).
- **Screenshots** from the followed channels are read by Claude. They are used only to link a bare "take gains"
  exit to the spreads they show.
- **User:** the owner, on an iPhone, through two private Telegram groups:
  - the **books group**: follow books, pre-open note, login reminder, scorecard
  - the **own alerts group**: the desk's own books, scorecard

## 4. Books (rules as of 2026-12-08)

Every book has its own simulated accounts: a **10k** copy ($10,000) and a **1k** live-sized copy ($1,000); the
follow books also have **unlimited**. All trade 1 contract; there are no multipliers.

### 4.1 Follow books (the yardstick): `t1_follow`, `rc_follow`

The follow books copy the channel the way the owner does:
- **Entry:**
  - Work a limit at the posted credit for 5 minutes. It fills at the limit when the combo midpoint reaches it.
  - If still unfilled, look at the market once: take it if the natural credit ≥ posted − 0.25, else skip
    (`entry_price_ran`).
- **Edits:** a material edit of a still-working entry replaces it. An alert added by editing a picture-only post
  within 5 minutes counts as new.
- **Hours:** any hour, whenever every leg has a live quote. If that market was shut for the whole window, the entry
  gets a second window at the next open.
- **Exits:**
  - Only when the channel says to close or book gains for that trade.
  - If the exit would make more than $10 at the natural price, close at the market. Otherwise work a limit at
    entry − 0.10 until it fills or the position settles.
  - A bare "take gains" links only to the spreads in a same-channel screenshot within ±120 s.
  - A conditional "when you see…" is not an exit.
- **No governor:** overlaps are kept. Positions carry overnight and over weekends until exited or expired.
- **Picture-only posts are not entered** (decisions-log O1).

### 4.2 Disciplined books: `t1_disciplined`, `rc_disciplined`

The disciplined books take the same alerts, through the governor (4.5), with the desk's exits:
- **Timing:**
  - Alerts received before the open (pre-open, overnight, weekend) are decided at 09:30 ET (deadline 09:40).
  - Alerts received from 09:30 are decided at receipt.
  - A channel exit before 09:30 cancels a held entry.
  - Fills happen in regular hours only.
- **Exits:** take profit when the cost to close ≤ 60% of the credit, stop at 2× the credit, a time exit at 15:45 ET
  on expiry day (15:30 for ETF options), event exits, or a channel exit, whichever comes first.
- **Caps:** 10k: $200 per trade / $500 daily / $3,000 open risk. 1k: $100 / $100 / $300. The caps reject most SPX
  alerts (decisions-log O2).

### 4.3 `rc_fade` family: the desk's own RC-style entries

| Item | Rule |
|---|---|
| When | Evaluated once a minute from 09:30 ET in regular hours |
| Trigger | The day's move from the open ≥ 0.25 × ATR; that extreme was made within the last 30 min; the price has since come back ≥ 0.05 × ATR from it |
| Side | Fade: a bear call after an up move, a bull put after a down move |
| Strikes | Short strike at or just beyond the current price on the faded side |
| Product | 10k: SPX, 10-wide, no per-trade/daily/open-risk cap (like rc_follow). 1k: XSP, 1-wide, with the 1k caps |
| Expiry | 0DTE before 13:00 ET (close − 3 h on an early close), else the next session |
| Frequency | At most 3 entries per index per day, one open at a time |
| Exits | Take profit (priced at mid, stepping toward natural), stop at 2× credit and time exit at the natural price |
| Entry window | The 60-minute versions enter until close − 75 min; rc_fade_hold enters 0DTE only |

The versions, fixed in advance and compared side by side:

| Version | Take profit (credit kept) | Stop | Time limit | ATR window | Compared from |
|---|---|---|---|---|---|
| `rc_fade` | 40% | 2× | 60 min | 14 sessions | Dec 8 |
| `rc_fade_tp30` | 30% | 2× | 60 min | 14 | Dec 8 |
| `rc_fade_hold` | 40% | 2× | none (0DTE, to settlement) | 14 | Dec 8 |
| `rc_fade_atr5` | 40% | 2× | 60 min | 5 | Dec 9 |

ATR = the simple average of the last n daily true ranges, on session days only.

### 4.4 `premium` family: selective premium selling

| Item | Rule |
|---|---|
| Products and slots | XSP and SPY, at 10:00, 10:30 … 15:00 ET |
| Expiry | The farthest recorded expiry 1–7 days out with no calendar event in its life |
| Filter | At-the-money IV ≥ ratio × realised vol (10 days): `premium` 1.2, `premium_iv11` 1.1 |
| Side | With the 20/50-day trend; no trend → iron condor |
| Strikes | Put short ≤ min(spot − expected move, day low), call short ≥ max(spot + EM, day high), and abs(delta) ≤ 0.20; width 2 on 10k, 1 on 1k; credit ≥ 0.10 |
| Exits | Take profit at 50%, stop at 2×, close by 15:30 ET on the session before expiry |
| Frequency | At most 1 new position per underlying per day; positions carry across days |

### 4.5 Governor (disciplined books, every own book, and any live account; not the follow books)

The rc_fade 10k accounts go through it too, but with no money caps (`SPX_FADE_LIMITS`): only the time, event and
overlap rules can stop them.

- **Whole-position check:** reject an order that widens a spread, removes a protecting leg, overlaps a strike
  already short, or pushes max loss over the cap.
- **Time rules:**
  - no entries from 10 min before to 15 min after FOMC, CPI, NFP, PCE or GDP
  - none after 13:45 on FOMC days
  - no new 0DTE after 15:00 ET
  - there is **no** first-15-minutes rule (removed Dec 8)
- **Losses:** two losses on one side of one underlying close that side for the day.
- **Daily loss cap:**
  - enforced in advance: current loss + reserved max losses + the new order ≤ cap
  - marked every minute at the natural price
  - breaches are scored from the minute-by-minute equity ledger

### 4.6 Recorded only

- **MK single-option alerts on RC:** quoted until Dec 17 for a later bid/ask study, never traded.
- **10kto50k:** posts are stored. There is no book.
- **`santa`:** planned. One XSP bull put entered Dec 23 between 15:00 and 15:45 ET, about 0.25 delta, max loss
  ≤ $100, exits Jan 5. Labelled EXPERIMENT and never counted toward any gate.

## 5. Requirements

### 5.1 Data
- Record bid/ask/last for every alerted contract and a strike ladder around it.
- Record near-the-money chains:
  - SPX ±150 points
  - XSP and SPY ±20
  - 5 expiries each
- Record daily bars for $SPX, $XSP and SPY.
- Record settlement values.
- Polling runs from 20:00 ET the evening before a session to 17:00 ET on it.
- Store every channel message as a timestamped event: new, edit and delete, keeping the original.
- Store the time the desk received each message (`read_at`) and use it as the decision clock.

### 5.2 Simulation
- **One fill model for every book.** An order fills only:
  - after the decision time + 2 s
  - on live quotes for every leg (observed within 5 s)
  - at a price that satisfies its limit
- **Costs:** commission and fees per contract.
- **Missing or stale marks are recorded, never filled in.**
- **Deterministic replay:**
  - Running the books in reverse order gives the same results.
  - Neither a quote from before receipt nor a later edit can improve a fill.

### 5.3 Outputs
- **Telegram:**
  - one message per new decision, fill, exit and skip, for the accounts listed in `PAPER_ALERT_ACCOUNTS`
  - own books go to the own group
- **Pre-open note** at 9:00 ET.
- **Schwab login reminder** 48 h before expiry, at 16:30 ET.
- **After the close (≈16:20 ET):**
  - the phone scorecard
  - the trade card PNG
  - the written report (`data/reports/books-<day>.md` plus per-book trade and equity CSVs)
- **Report contents:**
  - net P&L after costs, worst loss, breaches, wins and losses, open risk
  - the coverage funnel (received → supported → affordable → filled → closed)
  - attribution of follow vs disciplined (follower-only, disciplined-only, both), summing to the full difference

### 5.4 Operations and safety
- **Separate from v0.2:** own units, database and Telegram bot. v0.2 is never touched.
- **Fits the droplet:** 1 vCPU, 961 MB RAM shared with TradeWise. The paper runner is capped at 300 MB.
- **Survives restarts:** the paper runner rebuilds the whole day from recorded data on every pass.
- **Logs:** never log tokens, secrets, message text or URLs with query strings.

## 6. How the books are judged

- **The comparator for a candidate book is `t1_follow/10k` over the same dates** (and `rc_follow` until Dec 17).
- **Paper gate for a first small live run:**
  - at least 4 weeks and 30 closed trades of the 1k live-sized copy, with positive net P&L after costs and zero
    breaches of its $100 daily cap
  - the 10k copy must have higher net P&L than `t1_follow/10k`, with max drawdown and worst day no worse
  - at least 20 `t1_follow/10k` fills in the window
- **Passing makes a book eligible only.** Going live also needs:
  - verified spread permissions
  - an order preview
  - a restart-and-reconcile drill
  - the owner adding the book to `LIVE_BOOKS`
- **For the first 4 live weeks** the owner confirms each entry (`Y <id>` within 2 minutes). Exits never wait.
- **Kill rule:** a $200 drawdown from peak, or any governor bug, sends everything back to paper.
- **Data and rule changes:**
  - 2026 is development data: only forward paper results count
  - a rule change restarts a book's window
  - new ideas run as new versions next to the old

## 7. Timeline

| Date | What |
|---|---|
| Dec 8 | Own books' first forward session (rc_fade_atr5 from Dec 9) |
| Dec 9 evening | Schwab re-login |
| Dec 17 | RC access ends; final archive export; rc_follow, rc_disciplined and MK recording end |
| Dec 18–22 | Live executor and Telegram confirmation, paper dry run |
| Dec 23 | `santa` entry (paper; live only if enabled) |
| Jan 5, 2027 | `santa` exit; first gate reviews from early January |

## 8. Open questions

See "Still open" in `docs/decisions-log.md`:
- picture-only entries
- rc_disciplined caps
- following 10kto50k
- a 5-entry rc_fade version
- which books alert in real time
- paperMoney fills
- the live executor and Santa
