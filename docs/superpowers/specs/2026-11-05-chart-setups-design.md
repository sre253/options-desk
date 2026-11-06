# Options Desk — chart-driven setups (design)

Status: owner-approved direction, 2026-11-05. This amends
`2026-11-03-options-desk-design.md`. Where the two disagree, this document wins. Everything this
document does not mention stays as the original says: risk rules, broker sync, alerts and manual
execution, and the paper-first gates.

## 1. Intent

The owner looked at the first live ideas from rules v0/v0.1. Those rules pick direction from a 20/50-day
moving-average check, then pick the short strike by delta, roughly "a 20% chance of finishing in the
money." The owner's verdict: that is **guessing the strikes**. They want trades that come from **what the
chart shows**:

- direction from a recognisable chart setup;
- the point where the idea is proven wrong, from the chart;
- the target, from the chart;
- option strikes placed **at chart levels**, not at a probability number.

The owner does not read charts. The bot does the chart reading, with exact, testable rules. Every alert
shows the chart and the levels, so the owner can check the bot and learn from it.

The owner wants the techniques they have heard about tested **side by side** on real data, with the data
deciding which ones the bot uses. Nothing gets used because it is popular.

## 2. Goals, non-goals, anti-goals

**Goals**
- A **setup library**. Each technique is defined as exact rules on daily bars and produces a signal:
  direction, trigger level, invalidation level, target level.
- A **backtest** that runs every setup, and chosen combinations, side by side on a watchlist of about 20–30
  liquid tickers. It uses real option prices and the owner's risk rules, and reports each setup against the
  proof bars (§4.5).
- **Chart-anchored option construction**: the strikes come from the setup's levels (§4.4).
- The paper bot then trades **only the setups that pass**, under a new rules version.
- **Alerts include a chart image** with the levels drawn, plus one plain sentence explaining the setup.

**Non-goals (for now)**
- Intraday or day-trade setups. These come after the daily setups are proven (owner decided).
- A TradingView integration (§4.7).
- Live (real-money) automated trading. Unchanged from the original design.

**Anti-goals**
- Indicator soup. Do not stack ten indicators until the backtest looks good. Every rule has to be stated in
  advance and tested on held-out data.
- Patterns that only a human can see. If a pattern cannot be defined exactly enough to backtest, it is not
  traded.
- Breaking the risk rules to fit a setup. A setup whose natural stop needs more than the per-trade cap is
  skipped, not resized past the cap.

## 3. Constraints (unchanged from the original design, restated)

- **Per-trade loss cap**: $75 at a $500 account, using the `max(5% eq, $75)` formula capped at 15% of
  equity.
- **Open risk cap**: 30% of equity.
- **Daily loss limit**: $75.
- **Kill switch**: 25% drawdown from peak.
- **Defined-risk structures only.**
- **Idea log**: every idea is logged, including skipped and blocked ones.
- **Alpaca paper trading only.** The owner places real trades by hand (Robinhood is preferred for $1-wide
  spreads because Schwab's commission is about $1.03 per spread each way).
- **Data**: Alpaca daily stock bars, and Alpaca option daily bars from Feb 2024 onwards. There is no
  historical bid/ask or greeks for options, so the backtest needs a modelled fill cost (§6).
- **Keys**: the owner types every key into `.env` personally. Never ask for one in chat.

## 4. Decisions

### 4.1 Timeframe (owner decided)
Daily charts first, for swing trades held days to weeks. Signals are evaluated on **completed daily bars
only**. This fixes the v0 problem where a partial intraday bar flipped the trend reading. Live entries for a
signal confirmed at yesterday's close are placed during the next session, at the existing scan times.
Day-trade setups on 5–15 minute charts are a later phase.

### 4.2 Watchlist (owner decided: expand)
About 20–30 tickers with very liquid options and tight quotes. Candidates (designer's call, to be
confirmed by liquidity data):
- **ETFs**: SPY, QQQ, IWM, XLF, XLE, GLD
- **Large-cap stocks**: AAPL, MSFT, NVDA, AMZN, META, GOOGL, AMD, TSLA, JPM, and similar names

The builder finalises the list by measuring option quote width and open interest, and logs why each
ticker is in or out.

**Earnings blackout** for single stocks: no new entry if the company reports earnings within the
position's planned holding window. At minimum, no entry within 7 calendar days before a report. The data
source is the builder's choice.

### 4.3 Setups to test side by side (owner listed most of these)

| Setup | Signal (the builder pins exact parameters) | Natural use |
|---|---|---|
| Support/resistance levels | Swing highs and lows clustered within a tolerance; strength = number of touches, plus volume | The base for most of the others |
| Double / triple bottom | 2–3 lows within a tolerance, a minimum number of bars apart, with a meaningful bounce between them | Bullish: the floor holds |
| Double / triple top | Mirror of the bottom | Bearish: the ceiling holds |
| Range ("chop") | A clear floor and ceiling, each touched at least twice, with price inside the range | Neutral: both hold |
| Breakdown / breakout of the above | A close beyond the level, ideally on above-average volume | Directional, following the break |
| MACD | 12/26/9 crossovers, and the histogram turning | Momentum confirmation |
| Reverse MACD | The price at which MACD would cross on the next bar | A level to plan entries around |
| Bollinger Bands | 20/2 bands: touches, squeeze then expansion, "riding" the band | Where price is unlikely to go; volatility state |
| RSI | 14-period, 30/70 levels and divergence | An "overstretched" filter |
| Heikin-Ashi | Runs of same-colour candles, or a colour flip | Trend persistence (a reading aid only; never use its prices for orders) |
| Hammer / shooting star | Candle shape rules, and only when the candle is at a support or resistance level | Reversal confirmation at a level |
| Cup and handle | Exact depth, recovery and handle limits | Bullish breakout |
| Golden / death cross | 50-day crossing the 200-day | Tested twice: as a **trigger**, and as a **regime filter** |

**Indicators without their own levels (designer's call — owner to confirm):**
- **Filters and confirmations only:** MACD, Reverse MACD, RSI, Heikin-Ashi and the golden/death cross have
  no floor, ceiling or target of their own. They appear only in combinations with a level-based setup.
- **Bollinger Bands** are tested standalone too, because the bands are levels. The band is the
  floor/ceiling; the middle band is the target.
- **Golden/death cross as a trigger** borrows the nearest support/resistance level for its invalidation and
  target.

Combinations are tested too. Example: "trend filter + double bottom + hammer at the level." The builder
limits how many combinations are tried and records every one tried, so nothing is cherry-picked (§4.5,
last row).

### 4.4 From chart levels to option trades

| Chart situation | Structure | Strikes |
|---|---|---|
| A floor that should hold (double/triple bottom, range floor, support with a bullish confirmation) | Sell a put credit spread | Short strike at or just **below the floor**; long strike 1 width lower |
| A ceiling that should hold | Sell a call credit spread | Short strike at or just **above the ceiling** |
| A range with both edges clear | Iron condor | Short strikes beyond the floor and the ceiling |
| A breakout or breakdown with a target | **Buy** a debit spread | Spans from near the money toward the target level (§4.6 gate applies) |

- **Width**: the widest spread whose maximum loss fits the per-trade cap. At $500 this is usually $1.
- **Expiry**: long enough for the setup's typical holding time. The backtest chooses from a small set,
  such as about 21–45 days.
- **Exits**:
  - **Chart invalidation**: a daily close beyond the level.
  - **Profit target**: for credit spreads, a fraction of the maximum credit; for debit spreads, price
    reaching the target level.
  - **Time exit**.
  - **The money stop**: kept as a backstop, whichever comes first.
- **Fees**: the backtest and the paper P&L subtract an estimated commission. It is configurable, defaulting
  to about $0.03 per contract for Robinhood-style fees. The owner can set it to the Schwab rate.

### 4.5 Proof bars (owner approved, 2026-11-05)
A setup, or combination, is eligible for paper trading only if **all** of these hold:

| Bar | Selling spreads | Buying spreads |
|---|---|---|
| Backtest trades | ≥ 30 | ≥ 30 |
| Win rate | ≥ 65% | ≥ 45% |
| Profit after fees | Positive overall **and** positive in 2024 (Feb–Dec) and in 2025, each on its own | Same |
| Worst losing streak / drawdown | Stays inside the 25% kill switch at $500 sizing | Same |
| Held-out check | Parameters are tuned on Feb 2024 – Dec 2025. The setup still passes the bars above on Jan – Oct 2026, untouched | Same |

**How the bars are measured (designer's call — owner to confirm):**
- **Trades, win rate and profit are measured at the signal level.** Every qualifying entry across the whole
  watchlist is simulated, with portfolio caps ignored and overlapping entries allowed. The ≥30-trade minimum
  counts trades across the full Feb 2024 – Oct 2026 window.
- **The held-out window (Jan – Oct 2026) must have at least 10 trades**, and must meet the win-rate and
  positive-profit bars on its own. A rare setup with fewer held-out trades is reported as
  "insufficient evidence" and stays off.
- **A win means net P&L after fees is above zero.** A scratch exit at a small loss is a loss.
- **Drawdown is checked twice:**
  1. for each setup alone, in a $500 portfolio run with the real caps;
  2. for **all passing setups trading together**, in a combined $500 portfolio run.

  If the combined run breaks the 25% kill switch, setups are dropped weakest-first, by held-out
  expectancy, until it passes.
- **Held-out discipline:** the candidates (setups, combinations, parameters) are chosen using
  Feb 2024 – Dec 2025 only. Only the candidates that pass in-sample are run on 2026, **once**. Nothing is
  re-tuned after looking at 2026. Every candidate tried is recorded with its in-sample result.

**Supersedes:** these bars replace the "about 100+ held-out trades" and "drawdown under about 15%" go-live
wording in the original design, for chart setups. Going live with real money is still a separate, later
decision.

### 4.6 The council (TradingAgents-style AI review)
- **For selling spreads**: the council can only **block** or annotate. This is unchanged from the original
  design.
- **For buying spreads** (owner decided): a buy trade is sent only when **both** of these hold:
  1. the setup passed the proof bars;
  2. the council reaches **consensus to proceed** on that specific trade.

  No consensus, or the council is unavailable, means no buy trade. That idea is logged as
  `blocked: no_council_consensus`.
- The council never creates an idea. The setup library creates ideas. This keeps the original rule.
- **Inputs**: the chart levels and image summary, recent news, upcoming events (earnings, CPI, FOMC, jobs
  reports) and market regime.
- **Output**: a vote, with a short bull case, bear case, and "what would flip it". The output is attached to
  the alert.
- **Keys and cost**: it needs `ANTHROPIC_API_KEY`, which the owner adds personally. There is a daily
  spend cap. Estimated cost is a few dollars a month.

### 4.7 Charting tools
- No paid charting tool. Signals are computed from Alpaca bars in code.
- **TradingView** has no data or chart API for personal accounts. Scraping it, or logging in as the owner, is
  out (it breaks TradingView's terms and would need the owner's credentials). The owner uses their account
  only to eyeball the bot's levels. TradingView webhook alerts into the bot are a possible later addition.
- **Chart images** for alerts are rendered by the bot: candles, the levels, the stop and the target, sent as a
  Telegram photo with the text alert.

### 4.8 What happens to the running bot
- Rules **v0.1** keeps paper trading until the first chart setups pass the proof bars. It keeps exercising
  orders, exits and reconciliation.
- Passing setups go live on paper as rules **v1-chart**, a new version string. Results are always reported
  per version.
- **When v1-chart starts, v0.1 stops taking new entries** (designer's call — owner to confirm). Its open
  positions are managed to their exits. There is one $500 risk budget, so v1-chart's paper results compare
  cleanly with its backtest.
- **Debit (buy) setups are backtested now.** The council is not needed to backtest them, and it cannot be
  backtested anyway, because there is no historical news input. They are judged on the proof bars alone.
  **Live paper buy trades wait until the council exists.** Until then, passing buy ideas are logged as
  `blocked: no_council_consensus`, and the nightly what-if tracking records how they would have done.

## 5. Reuse
Reused as-is:
- the risk gate (`desk/risk.py`)
- the journal, idea log and salted client ids
- the Alpaca client and mleg orders
- the exit ladder and quote gate
- sync and reconcile
- Telegram alerts
- the scheduler and the systemd deploy

New pieces:
- the setup library
- level-to-strike construction
- the backtest engine
- chart rendering
- the earnings and event calendar
- the council (later)

## 6. Left to the builder
- Exact parameters for every setup, stated before running the held-out period.
- The fill model for historical option trades: Alpaca has option bars only, with no bid/ask, so model a
  spread cost from bars plus a penalty, and later check it against paper fills.
- How option strikes and expiries are snapped to the nearest listed contracts.
- The earnings and event data source.
- The chart image library.
- The final watchlist, from the liquidity measurements.
- How combinations are chosen, with a cap on how many are tried and every one recorded.

## 7. Open questions
None blocking. These are for the owner to confirm while reading:
- The commission default (Robinhood-style) versus Schwab's rate.
- The candidate watchlist.

## 8. Amendment, 2026-11-05 (later): stock trades and natural sizing

Where this section disagrees with the sections above, this section wins.

### 8.1 Stock trades, buy-only (owner decided)
- Every **bullish** setup is tested and alerted two ways, side by side:
  - its option structure (§4.4);
  - a **stock purchase**.
- **Bearish setups stay options-only.** There is no short selling of stock (owner decided: no margin, capped risk).
- **Entry:** the next session after the signal, priced at the session's close in the backtest.
- **Stop:** the setup's `invalid_below` level, exited on a daily close below it. This matches §4.4 chart invalidation.
- **Target:**
  - Setups with a target level (breakout, cup and handle, Bollinger Bands): sell at that target.
  - Floor setups without one (double/triple bottom, range floor, hammer, golden cross): target = entry + 2 × (entry − stop). That is a 2R target (designer's call — owner to confirm).
- **Time exit:** 30 trading days (designer's call — owner to confirm).
- **Earnings blackout** applies as for options (§4.2), over the planned holding window.
- **Costs:**
  - Commission is zero.
  - Slippage is 0.05% of price per side (designer's call).
  - Fractional shares are not used. Robinhood supports them; Schwab and Alpaca paper are whole-share.

### 8.2 Natural sizing, with loss limits as percentages (owner decided)
The owner ruled that a fixed $500 account limits the ability to test ideas. Setups are tested at their
natural size, while **the loss limits keep the same percentages**.

- **Limits as percentages of current equity.** These replace every dollar figure above; the $75 floor is
  dropped.

  | Limit | Rule |
  |---|---|
  | Per-trade max loss | 5% of equity (the original design's growth formula) |
  | Open risk across all positions | 30% of equity |
  | Daily loss limit | 5% of equity, which equals one full per-trade loss. At $500 the original $75 daily limit equalled the $75 per-trade cap, and this keeps that relationship (designer's call — owner to confirm) |
  | Kill switch | Equity at or below 75% of its peak (a 25% drawdown) |

- **Option width is natural, not cap-forced.**
  - The long strike is the listed strike nearest to **1 × ATR14** (raw) beyond the short strike, and at least one strike away.
  - Quantity = floor(per-trade limit ÷ max loss per spread), with a minimum of 1.
  - If one spread alone exceeds the per-trade limit, the trade is skipped with reason `over_cap`.
- **Stock quantity:**
  - Shares = floor(per-trade limit ÷ (entry − stop)).
  - It is capped so the position cost is at most 100% of equity (no margin). Many single setups will be limited by this.
- **The simulated account is notional.** The portfolio run starts at **$25,000** (designer's call). That is large enough that one-lot granularity and share counts rarely distort a 5% sizing.
  - All results are reported as **% return and R-multiples**, so they are independent of the starting amount.
  - The report also shows what each passing setup would have meant at $2,000, the owner's live ceiling, including trades that size couldn't afford.
- **Proof bars (§4.5) are unchanged**, except that "inside the 25% kill switch at $500" now means at the notional account.
- **Paper bot:** when v1-chart goes live, sizing uses the same percentages on the Alpaca paper equity. Alerts show both the bot's size and a "for your account" size at a fixed owner amount (default $2,000).
- **What this costs:** the stage-1 run started on 2026-11-05 used the $500 rules. Its results are superseded and stage 1 is re-run under §8; the cached price history is reused. The held-out window has not been touched.

### 8.3 Multiple trades per ticker (owner decided, 2026-11-05)
The rule "one open trade per ticker" (`duplicate_underlying`) is replaced by these rules. The owner wants to
allow more later; start conservative.

- **Per-ticker risk cap.** The worst-case losses of all open trades on a ticker, stock and options combined,
  may total at most **10% of equity**. That is about two full-size trades. Any idea beyond that is blocked
  with `ticker_risk_cap`. Owner-tunable later.
- **No conflicting directions.** While a bullish trade on a ticker is open, a bearish idea on the same ticker
  is blocked with `conflicting_position`, and the reverse. An iron condor is neutral: it conflicts with
  nothing and nothing conflicts with it.
- **Duplicate-order safety is kept, by idea, not by ticker.**
  - The live bot refuses to send an idea whose client order id, or whose (setup, ticker, level) key, matches
    an open or pending order or position.
  - The broker/journal unreadable → treat as blocked behaviour from v0 stays.
- **Each pattern counts once.** In the backtest and the live idea log, a setup on a ticker re-fires only for
  a **new pattern instance**: a level more than 0.5 × ATR away from the last instance's level, or a signal
  after the previous trade from that instance has closed. Consecutive days that re-detect the same pattern
  at the same level are one idea. Different setups on the same ticker always count separately.
- **Unchanged:** the 30% open-risk cap, the 5% daily loss limit and the 25% kill switch still apply. Blocked
  ideas are still logged, with what-if tracking.
- This supersedes the controller ruling "one open trade per (ticker, candidate)" in the backtest runner.

### 8.4 Option mirrors of the passing stock setups (owner decided, 2026-11-06)
Stage 1 passed 17 stock candidates and no option candidates. Diagnosis on `bb_lower`: the sold put sat
at the floor, almost at the money, so the 2× money stop shook it out within about 4 days, before the bounce
the stock trade caught. The owner asked to test option versions that match the stock edge.

- They run on the **stage-1 stock passers only**: same setup, filters and detector params. This keeps the
  multiple-testing count small.
- **Two vehicles per passer:**

  | Vehicle | Structure | DTE | Strikes | Exits |
  |---|---|---|---|---|
  | `call_spread` | Call debit spread | 30 | Long at the money; short at the stock trade's target (the setup's target, else 2R above the signal-day close) | Standard debit exits: chart invalidation, target, 50% debit stop, time |
  | `put_wide` | Put credit spread | 38 | Short strike 1.0 or 1.5 ATR below the floor | **No 2× money stop**: only chart invalidation, the profit target, time and expiry |

- **Grading:** `call_spread` is graded against the debit bar (45%), `put_wide` against the credit bar (65%).
- **Recording:** mirrors are evaluated in-sample by `stage1-mirror` and recorded as stage-1 results, so the
  single held-out look (stage 2) covers them too.
