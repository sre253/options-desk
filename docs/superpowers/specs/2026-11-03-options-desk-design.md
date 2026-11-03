# Options Desk — design

Date: 2026-11-03. Status: draft for owner approval.

## 1. Intent

A clean rebuild of the owner's trading bot, replacing TradeWise. TradeWise lost about $31.8k on paper
(of which $28.7k came from 48 option trades), and its database repeatedly drifted from the broker. The owner
wants a small, trustworthy process that trades **options**, prefers **quality over quantity**, and favours
**low, capped risk even if returns are capped**.

The owner will spend one month (Nov 4 – Dec 4, 2026) paper trading and backtesting. After that month the
owner decides whether to go live with real money.

### Why options, and why this shape
The owner chose options because each contract controls 100 shares, so a good trade pays more per dollar.
The same leverage made TradeWise's option losses about 9× its stock losses. This design therefore treats
**every trade's maximum loss as known before entry**. It also builds on the best-documented options edge:
option prices usually imply bigger moves than actually happen, so selling that premium with a defined-risk
structure tends to win most of the time.

## 2. Goals, non-goals, anti-goals

**Goals**
- Three trade styles, each a separate strategy that must earn its place on its own evidence:
  1. **Swing** (core): credit spreads, plus directional debit spreads.
  2. **Earnings**: defined-risk premium selling around earnings, or skip the event.
  3. **Day trades**: intraday options trades. Paper only, built and tested last.
- Every position is defined-risk. Maximum loss is known and capped before the order is sent.
- Backtests and paper trading run side by side during the month.
- Success target (agreed with owner): **an average of a few percent a month, with a strict cap on losses.
  20% in a month is a stretch, not the design goal.**
- Win rate and money both matter. The owner does not care how many trades are taken.

**Non-goals**
- Stocks, futures, crypto.
- Automated live trading during the month. The owner may place alerted trades by hand on Schwab or Robinhood; automating that is a later project.
- A web UI. Reports and alerts are enough.
- Reusing TradeWise's signal engine, retrainer or database.

**Anti-goals** (the project fails if any of these happen, even if it "works")
- Any naked short option, or any order whose maximum loss is not computed and capped before submission.
- The journal disagreeing with the broker. **The broker is the source of truth.** The journal never records
  a fill, close or cancel that the broker has not confirmed.
- A strategy going live because it looked good on a handful of paper trades without backtest support.
- Fitting rules on the same data used to judge them (no in-sample-only results).
- Paper results that don't transfer to the live account because paper ran at a different size.

## 3. Constraints

- **Capital.** Live account starts at about **$500 on Robinhood** and will never exceed **$2,000**. Paper runs
  on the existing Alpaca paper account (about $66k equity, options level 3, spreads allowed) but **is sized as
  if the account holds $500**. Account size is a setting, so raising it to $1k or $2k changes nothing else.
- **Pattern day-trader rule.** Owner states the rule has been removed. Before the day-trade strategy is enabled,
  the builder confirms Alpaca does not still enforce it on the paper account.
- **Data.**
  - Alpaca has daily bars for individual option contracts, including expired ones, from about **Feb 2024**
    (verified 2026-11-03: SPY 2024-06-21 and 2025-06-20 puts return full histories). Minute bars should be checked.
  - There are **no historical bid/ask quotes**, so backtest fills must be modelled with a conservative haircut
    from bar prices.
  - Live snapshots (quotes, greeks, implied volatility) are available from Alpaca's indicative feed.
  - Earnings dates come from a free source such as yfinance or Nasdaq.
- **Machine.** Builds and backtests run on the owner's Mac, using the shared venv at
  `Personal_Projects/.venv` (Python 3.12).
- **Host** (owner allowed DigitalOcean or Vercel; designer's call: **DigitalOcean droplet**). The bot needs an
  always-on process to watch open positions, a persistent database, and evening jobs. Vercel functions are
  short-lived and have no persistent local disk. The bot runs as its own service and user, separate from
  TradeWise.
- **Start date.** The owner wants paper trading to **start tomorrow (2026-11-04)**. The first day only needs the
  core swing credit-spread strategy. Other strategies are added as their backtests pass.

## 4. Decisions so far

### Risk rules (apply to every strategy)
- Defined-risk structures only: vertical spreads (credit or debit), iron condors, and long single options when
  cheap enough. No naked short options. No undefined-risk combinations.
- **Per-trade maximum loss cap** (owner decided): **$75 while the account is $500**, falling to 5% of equity
  as the account grows. Implement it as `max(5% of equity, $75)` capped so it never exceeds 15% of equity.
  This is needed because the smallest $1-wide SPY credit spread risks about $60–80.
- **Total open risk cap**: about 30% of account equity across all open positions.
- **Daily loss limit** (owner decided): **$75**. Once realised plus open loss for the day reaches it, no new
  entries that day.
- **Drawdown kill switch** (owner decided): if equity falls **25% from its peak ($125 at $500)**, all new
  entries stop until the owner reviews and re-enables trading.
- **Idea log** (owner requirement): every candidate idea is recorded whether or not it is traded. That includes
  ideas blocked by a limit, the kill switch, the agent filter, liquidity, or the daily stop. Each record holds:
  - the strategy and rules version;
  - the exact legs and the quoted prices at the time;
  - the reason it was or wasn't taken.

  A nightly job marks every untaken idea to market until it would have exited under its rules. This answers
  "what if I had taken this trade" and feeds the backtest and reflection loop.
- **Liquidity filter**: only underlyings and contracts with tight bid/ask spreads and real open interest.
  The builder sets thresholds.
- **Risk gate**: every order passes a PASS/BLOCK check against all limits before submission, and every decision
  is logged. This idea comes from the day-trader skill pack's `trader-risk` design.
- **Entry fill guard**: limit orders only, priced from the live mid with a small concession. Never market orders
  on options.

### Strategies (initial hypotheses for the backtest, not final rules)

| Strategy | Structure | Entry idea | Exit idea |
|---|---|---|---|
| Swing credit (core) | Bull put / bear call credit spread | Liquid ETFs and large caps, roughly 30–45 DTE, short strike around 0.15–0.30 delta, in the direction of the trend | Take profit at about 50% of max credit; stop at about 2× credit; time exit around 21 DTE |
| Swing debit | Bull call / bear put debit spread | Strong trend or pullback setups | Profit target as a multiple of debit; stop at about 50% of debit; time exit |
| Earnings | Iron condor (or skip) | Enter before the report when implied move > typical realised move | Exit the session after the report |
| Day trade | Short-dated debit spread or long option | Intraday momentum or opening-range style setup | Same-day exit, flat before the close |

Parameters (DTE, delta, stops, targets, filters) are decided by the backtest, not by this document.

### Testing and go-live gates
1. **Backtest** each strategy on Alpaca option history from Feb 2024 to Oct 2026, with a modelled fill cost.
   - Choose parameters on **Feb 2024 – Dec 2025**.
   - Judge them on **Jan – Oct 2026** (held out).
   - Report the number of trades, win rate, average win and loss, expectancy after costs, maximum drawdown in a
     $500-sized account, and worst single trade.
2. **Paper month** on Alpaca, sized to $500, with every trade tagged by strategy and rules version.
3. A strategy becomes eligible to go live only if:
   - its held-out backtest has positive expectancy after costs on enough trades to mean something (about 100+);
   - its drawdown stays under about 15% of the account;
   - its paper results fall within the backtest's expected range;
   - **zero** unresolved broker/journal mismatches occurred during the month.

### Rules versions and how paper evidence counts (designer's call — owner to confirm)
- **Day one (Nov 4) is a shakedown.** It runs **rules v0**, the hypothesis values in the table above
  (30–45 DTE, 0.15–0.30 short delta, 50% take-profit, 2× credit stop, 21-DTE time exit). Its job is to prove the
  plumbing: chain selection, multi-leg limit orders, fills versus modelled fills, exits, and reconciliation.
  **v0 trades do not count toward the go-live gate.**
- Every rule set has a version string. Every trade is tagged with it, and results are always reported per version.
- When the backtest selects parameters (expected in week 1–2), the paper bot switches to **rules v1**.
  Paper evidence for going live is counted for v1 only. If v1 changes again, its evidence count restarts.
- The month's job is to **check that paper matches the backtest**, not to prove an edge from about 20 trades.
  The edge is proved by the held-out backtest.

### How the backtest reaches enough trades (designer's call — owner to confirm)
- **Edge statistics** are computed at the signal level: every qualifying entry is simulated, ignoring portfolio
  caps, across a universe of about 15–25 liquid underlyings (ETFs plus large caps with $1 strikes, liquid chains,
  and overlapping entries allowed). This is what the "about 100+ held-out trades" bar applies to.
- **Drawdown and account curve** come from a separate portfolio-level simulation that applies the real risk caps
  at $500 sizing.
- **Earnings** is pooled across the whole universe. If it still has fewer than about 60 held-out events, it is
  reported as "insufficient evidence" and stays off.

### End-of-month paper report (designer's call — owner to confirm)
- The report covers:
  - closed trades;
  - open positions marked to market;
  - per-trade **fill slippage versus the backtest's fill model**;
  - per-trade **behaviour match**: the same entries and exits the backtest would have produced on those days.
- A replay of the backtest engine over the same paper period must produce the same trades. This is the main
  transfer check.
- If v1 has fewer than about 20 closed trades by Dec 4, paper continues until it has.

### Broker sync (lessons from TradeWise)
- The broker is the source of truth. Positions and order states are read from Alpaca. The journal only records
  what Alpaca confirms.
- A reconciliation runs every evening (positions and order statuses) and alerts on any mismatch.
- Multi-leg positions are tracked as one position with legs, so a partial fill or a single leg closing on its
  own is detected and alerted.

### LLM / agent layer (TradingAgents ideas)
- Optional, never on the critical path, and never allowed to override the risk gate.
- Possible roles:
  - A review step on the short list of candidates (bull/bear debate and a risk veto, in the TradingAgents style).
  - A **reflection loop** that scores every decision, including rejected candidates, against what the market
    did afterwards.
- It must prove it adds value: log what the rules alone would have done next to what the agent filter did, and
  compare the outcomes.
- **Timing (owner accepted the designer's suggestion): added in week 2**, after the rules-only bot is running.
- Source: the laeshaai guide is setup steps only. It clones `TauricResearch/TradingAgents`, installs it with uv,
  and runs it with the Anthropic provider and the market, news and fundamentals analysts. The guide treats the
  output as research, not trading signals. This design respects that: the agent can only veto or annotate a
  rules-generated idea, never create one.
- The guide's "read the report critically" prompt (bull case, bear case, weakest assumption, what would flip it)
  becomes a short "second opinion" section attached to the alert.
- Cost control:
  - The agent runs only on ideas that already passed the risk gate.
  - The analysts are limited to market, news and fundamentals.
  - A daily API spend cap is set; when it is reached, ideas are sent without the second opinion.
  - The owner adds `ANTHROPIC_API_KEY` to the server `.env` personally.

### Alerts and manual execution (owner decided)
- **The bot trades only on Alpaca paper.** The owner receives each trade as an alert and **decides whether to
  place it by hand** on Schwab or Robinhood. Robinhood's agent API cannot place spreads, so it is not
  connected. Automated live trading is a later decision, made once there is enough data and confidence.
- **Alerts are sent by Telegram** (the owner already uses it). Every entry alert must be complete enough to type
  into a broker app without looking anything up:
  - underlying;
  - structure;
  - each leg's expiry, strike, call/put and buy/sell;
  - quantity;
  - a **limit price**, and a "don't chase past" price;
  - maximum loss and maximum gain in dollars;
  - the exit plan: take-profit price, stop price and time-exit date;
  - an idea ID.
- **Exit alerts** are sent for every exit condition the paper position meets (take-profit, stop or time exit),
  with the closing limit price. This lets the owner manage a manual position the same way the bot manages paper.
- Other alerts:
  - risk-gate blocks and kill-switch trips;
  - a daily summary (paper P&L, open risk, ideas generated and taken);
  - reconciliation mismatches.
- Designer's call (nice to have, not required on day one): the owner can reply `/took <id> <price>` or
  `/skip <id>` so manual results are logged next to paper results.

## 5. What can be carried over from TradeWise
Code and lessons may be reused, but the builder decides which pieces. The likely candidates are:
- Alpaca order-status and position helpers.
- The reconciliation approach.
- The Telegram send helper.
- The shared venv.

The signal engine, retrainer, debate scanner and database schema are **not** carried over.

## 6. Left to the builder
- Project layout, libraries, storage (SQLite is fine), scheduling.
- Exact liquidity thresholds, fill-cost model, and backtest engine design (e.g. pricing spreads from daily
  bars of each leg; implied volatility computed from bar closes where needed).
- Universe for the swing strategies (start with highly liquid ETFs: SPY, QQQ, IWM, plus a few large caps with
  $1 strikes).
- How the day-one paper bot is kept minimal while staying correct.
- Confirming Alpaca multi-leg (`mleg`) order support on the paper account before relying on it.

## 7. Open questions for the owner
Resolved:
- Q1 risk per trade: $75 at $500.
- Q3 host: DigitalOcean.
- Q4 limits: $75 daily, 25% drawdown kill switch.

- Q2 agent layer: added in week 2, veto and annotate only.
- Q5 live execution: none automated. The owner places trades by hand from the alerts.

Background for Q5, checked 2026-11-03:
- Robinhood's help page says "Robinhood Agents cannot place multi-leg options orders for you."
- A July 2026 review and an October 2026 GitHub issue report that the MCP account refuses spreads too.
- When automated live trading is revisited, Alpaca live (same code as paper) and Schwab's API both support
  spreads.

No open questions remain.
