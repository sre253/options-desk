# Roadmap: an options desk that beats the RC alerts (Dec 2026 – Jun 2027)

Revised 2026-12-02. The RC Premium subscription ends **Dec 17, 2026**; OptionT1 is free and stays available.

## 1. Goal

Build a desk whose book beats following the RC alerts. "Beat" is measured the same way every week:

> Over a common forward paper window of at least 8 weeks, in which the candidate book closes at least 60 trades,
> at the same capital and cost assumptions, a candidate book:
> 1. has **positive net P&L** after commissions and slippage
> 2. has **higher net P&L than each forward comparator** (section 2)
> 3. has **max drawdown and worst day no worse** than each comparator's
> 4. has **zero daily-cap breaches**, scored from the equity ledger (see the governor's cap definition in the
>    design doc)
>
> If the candidate hasn't closed 60 trades by week 8, the common window extends for every book.
> Candidates, benchmarks, costs and scoring are frozen before the first forward session. A rule change restarts
> that book's window.

Win rate is not a measure. His high win rate is exactly how followers lose
(`research/2026-12-02-r8-s8-levels.md`, `research/2026-12-02-rc-drive-strategies.md`).

**Where the edge over him can come from,** most certain first:

1. **Discipline.** The 2026 losses came from three things:
   - holding into expiry
   - overlapping alerts that doubled the width
   - "double size" calls

   Refusing them needs rules, not forecasts.
2. **Real fills and our own exits.** His posted spreads are break-even held to expiry. Any edge is the
   volatility premium plus early profit-taking, and both can be measured on real quotes.
3. **Independent context signals:** ATR stretch, trend, channel, prior highs and lows, event calendar. Each is
   kept only if it wins out of sample.

## 2. The benchmarks (what we have to beat)

The live RC Premium and 2K feeds end on Dec 17. Only benchmarks whose inputs stay observable after that date can be
**forward comparators** in the Phase 5 race:

| Benchmark | Source | Forward comparator? |
|---|---|---|
| **RC replay** | Archived 2026 RC Premium + 2K alerts, replayed on real quotes, literal and netted | no (history only, development data) |
| **OptionT1 live** | OptionT1 alerts followed in real time (same owner, free channel) | **yes** |
| **RC-style proxy** | Rule generator fitted to his 2026 alerts, trading live quotes the way he does | **yes** (inputs are prices only) |
| **RC 9am CS rule** | His documented rule: morning direction, 0.35-delta credit spread, 0DTE held to expiry, 2× stop (`research/2026-12-02-rc-indicator-guide.md`) | **yes**, with direction from the first 30 minutes (his label isn't observable after Dec 17) |
| **RC 2pm forecast rule** | His posted 3pm close forecasts, scored against the 2pm price; iron fly/condor around the forecast | only if OptionT1 keeps posting the forecasts; otherwise history only |

His ~40 "Challenge Tracker" spreadsheets (Jan–Jul 2026) are his own reported results. Phase 1 checks each
tracker week against the same alerts replayed on real prices.

- **"Literal"** means every alert at posted size, exits only when he says, and the rest settles at expiry.
- **"Netted"** means the same trades, with overlapping alerts merged the way a broker merges them.

## 3. What already exists

| Piece | Where | State |
|---|---|---|
| Telegram reader (RC Premium, 2K, OptionT1 + 9 more) | `desk/channels.py`, unit `options-desk-channels` | live, read-only |
| Paper bot: credit spreads, entry ladder, take profit, stop, time exit | `desk/runner.py`, `desk/strategy/credit_spread.py`, `desk/rules.py` | live on Alpaca paper, v0.2 |
| Risk gate: daily loss 5%, open risk 30%, kill switch | `desk/risk.py` | live |
| Alpaca client, cached daily history, backtest pieces | `desk/broker/`, `desk/backtest/` | daily resolution |
| Indicators (Wilder ATR) and chart setups | `desk/ta/`, `desk/setups/` | built |
| Alert parser prototype, 375 matched spreads | `docs/research/r8s8/` | research scripts |
| Channel archive: full text history of all 3 channels (139k msgs), Aug+ media, strategy-folder files | `~/Documents/Personal_Projects/rc-archive/` (outside repo) | saved Dec 2 |

## 4. Phases

Every phase ends with a gate whose pass/fail test is written before the work starts. A failed gate stops or
redirects the work.

### Phase 0: archive and foundations (Dec 2 – Dec 17), fixed deadline

**Archive, before access ends:**
- Download the 2026 photos from RC Premium and 2K. Text history is already saved; Aug–Dec media is already
  saved.
- Final top-up export of text and media on the evening of Dec 17.
- Keep the droplet reader logging to `data/channels.db` until access ends.

**Foundations:**
- Commit the research docs and scripts.
- Promote the parser to `desk/alerts_rc.py`, with tests. It handles:
  - strikes, side, expiry and credit
  - "double size" and "don't miss"
  - "book gains" and "take loss"
  - image-only alerts (OCR of the screenshots, or skip and log)
- Data access, with keys only in the droplet `.env`:
  - Alpaca option quotes and minute bars (SPY/QQQ/IWM since Feb 2024)
  - a Schwab developer app for live SPX/XSP chains
- One shared assumptions file: capital, commission per contract, slippage model, trading calendar.

**Gate:**
- the archive holds 2026 text and photos for both paid channels, checked by message counts against Dec 17
- **Parser, scored blind:**
  - Hand-label a random sample of at least 20 raw channel days before looking at parser output. The sample includes
    non-alert chatter, repeats across channels, image-only alerts and exits.
  - Score false entries, missed entries, duplicate bookings, and exits linked to the wrong trade.
  - Pass: at most 2% false entries, at most 5% missed entries, and at least 95% of exits linked correctly. Image-only
    alerts are counted and reported separately.

### Phase 1: benchmark books (Dec 8 – Jan 16)

- **RC replay:** run all archived 2026 alerts through the parser and build both the literal and the netted book.
  - **Intraday exits are judged only where real option quotes exist:** SPY/QQQ/IWM from Alpaca (Feb 2024 on), and SPX
    only if SPX quote history is bought.
  - **SPX alerts without quotes** go into a separate **expiry study** (held to expiry on index closes). It can't show
    whether a target or stop was hit first, so it isn't used for exit or governor results.
  - Publish the share of alerts each study excludes.
- **2026 is development data.** The Aug–Dec research already shaped the rules, so nothing measured on 2026 counts as
  independent confirmation.
- **Live paper ledger:** follow RC Premium and 2K alerts until Dec 17, then OptionT1, at quoted mid minus
  slippage.
- **RC-style proxy:**
  - Fit his 2026 behaviour: short strike distance from price (median about 0 ATR), width, credit as a share of
    width, entry-time mix, side versus the day's move, posts per day, and the "double size" rate.
  - Generate those trades on live quotes.
- **Daily Telegram scorecard** for every book: P&L, drawdown, worst day, open risk, and the count of
  overlapping and "double size" alerts.

**Gate:**
- the live ledger misses no alerts and books none twice, checked against the archive, through Dec 17 and then
  for 10 trading days on OptionT1
- the proxy's 2026 monthly P&L lands inside the replay's monthly range

### Phase 2: risk governor, "RC + discipline" (Jan 5 – Feb 13)

The same entries as the benchmarks, passed through rules that refuse the losing patterns. It runs on the
replay, OptionT1 live and the proxy.

- **Whole-position check:** before any order, compute the combined position on that expiry. Reject if it
  widens a spread, closes a protecting leg, or pushes max loss over the cap.
- **Fixed dollar risk:** 1–2% of capital per position and 5% per day. No size multipliers; "double size" is
  ignored.
- **Time rules:**
  - no entries in the first 15 minutes
  - no entries within 5 minutes of a scheduled event (needs an event calendar)
  - no overnight 0DTE entries
  - nothing held into the last 30 minutes of expiry day unless far out of the money
- **Our own exits:** take profit at a fixed share of credit, a stop at a multiple of credit, and a time stop.
  This uses the v0.2 exit logic already in `rules.py`.
- **No cover trades:** after the daily cap, or two losses on one side, stop for the day.

**Gate:**
- **Historical** (development data, chronological folds): on alerts with usable intraday quotes, RC + discipline
  shows a lower worst day and drawdown than the literal and netted replay, with net P&L no worse. The excluded
  share is reported.
- **Forward:** over 4 weeks, positive net P&L, higher net P&L than OptionT1-literal and the proxy, drawdown and
  worst day no worse, zero cap breaches.

### Phase 3: minute-level backtest engine on real quotes (Jan 12 – Mar 9)

- **Data:**
  - Alpaca minute bars and option bid/ask, cached in the existing SQLite history store
  - SPX/XSP history isn't available from Alpaca or Schwab. **Decide by Jan 5 whether to buy it** (ThetaData or
    Polygon/Massive, about $30–80 a month). That's before the Phase 2 gate, because SPX is 277 of the 375 sampled
    spreads. Without it, SPX stays in the expiry study only and the excluded share is published.
- **Engine:**
  - fills at bid/ask plus a configurable slip
  - per-contract commission
  - index cash settlement and ETF assignment
  - one standard report: average win, average loss, break-even win rate, worst day, max drawdown, and results
    by month and regime
- **Discipline:**
  - walk-forward testing in chronological folds
  - **2026 is development data.** There is no untouched historical hold-out; confirmation comes only from forward
    paper trading
  - every test pre-registered: hypothesis, parameters, pass bar
- **First runs:** re-price the RC replay on minute quotes, and measure the volatility premium by delta, time
  of day and ATR stretch.

**Gate:** the engine reproduces timestamped orders, fills and settlements from the v0.2 paper bot's Alpaca record
within about $5 per spread. The RC replay's held-to-expiry result is reported as an outcome, not a pass condition: a
more accurate engine may overturn the earlier break-even finding.

### Phase 4: signal lab (Feb 16 – Apr 13)

Each idea is a filter or structure on top of the Phase 2 rules:

| Hypothesis | Pass bar (out-of-fold in chronological folds, at least 100 trades, not one-month dependent) |
|---|---|
| Sell premium only when implied vol is well above recent realized vol | positive expectancy after costs at a fixed delta |
| Fade a ±1 ATR stretch only after it stalls, with the strike beyond the extreme | beats an unfiltered strike at the same distance |
| Trade with the trend (SuperTrend / channel slope) | improves both the RC replay and our own entries |
| Skip event days and the first 15 minutes | lower worst day without losing net P&L |
| Structure choice: 5–10 wide, iron condor, or one-sided | best return per dollar of max loss |
| Exit grid: take profit at 30/50/70%, stop at 1.5/2× credit, time stop | best drawdown-adjusted result |

The indicators are built in `desk/ta/`, each tested against a reference series: SuperTrend, HalfTrend,
regression channel ± ATR, prior highs and lows, prev close ± k·ATR levels.

**Gate:** at most two survivors go forward. Zero survivors is a valid result.

### Phase 5: forward paper race (Apr 13 – Jun 8, 8+ weeks)

- **Forward comparators** (section 2):
  - OptionT1-literal
  - RC-style proxy, literal and netted
  - RC 9am CS rule
  - RC 2pm rule, only if its forecasts are still observable
- **Candidates:**
  - RC + discipline
  - the lab survivors
- **Frozen before the first session:** candidates, comparators, costs and scoring. A bug fix restarts that book's
  window.
- Weekly comparison report on the measures in section 1.

**Gate (the "beats" test):** the section 1 definition. The candidate needs positive net P&L, higher net P&L than each
comparator, no worse drawdown or worst day, and zero cap breaches, with at least 60 of its own closed trades in a
common window of at least 8 weeks.

### Phase 6: live trading

**The live policy is defined in one place only:** `superpowers/specs/2026-12-02-multi-book-desk-design.md`, sections
6.3, 6.5 and 7. It records the owner's Dec 2 decisions. Where this roadmap and that document differ on live trading,
the design document wins. In summary:
- **Broker:** Schwab API, on a $1,000 cash account.
- **Dollar limits:** fixed per trade, per day and for open risk, sized for $1k (the design document has the exact
  amounts). Every order goes through the governor, with Telegram confirmation for the first 4 weeks.
- **First live order:** either the labelled Santa experiment, or a book whose live-sized paper copy has passed the
  first-live gate there.
- **Size increases:** only after the full Phase 5 standard.
- **Scaling and kill rules:** as in the design document, section 7.

## 5. Timeline

```
           Dec        Jan        Feb        Mar        Apr        May        Jun
P0 archive ███▌ (hard stop Dec 17)
P1 bench     ████████▌
P2 governor        ██████▌
P3 engine          ████████████
P4 lab                       ████████████
P5 race                                   ████████████████
P6 live                                                       ███ (if P5 passes)
```

## 6. Ground rules

- **Data privacy:**
  - keys live only in the droplet `.env`
  - account statements and the channel archive stay out of the repo
  - deploys follow the ssh + git archive process
- **Every scorecard number traces back** to ledger rows and quotes.
- **Tests first** for the parser, the governor and the fill logic.
- **One page per decision** in `docs/`: what was tested, the bar, the result. A failed idea isn't revisited
  without new data.

## 7. What this does not promise

- It doesn't promise to make back past losses by a date. It promises a measured answer, by about April 2027,
  to whether anything beats following the alerts.
- If nothing passes, the known win is to stop following unfiltered alerts. Phase 2's rules alone would have
  avoided most of the 2026 damage.
