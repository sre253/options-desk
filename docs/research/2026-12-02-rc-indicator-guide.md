# "RC TOP Indicator User Guide" deck (posted 2026-06-21)

- **Source:** a 17-slide deck posted in RC Premium and 2K on 2026-06-21, ahead of a sales session ("Special
  Father's Day offers"). The two copies are identical. The archive copy is in
  `rc-archive/media-2026-h1/rc/46681_RC_Indicator_Guide.pptx`.
- **What it is:** the current (2026) TradingView product line. It replaces the 2024 NinjaTrader bots in
  `2026-12-02-rc-drive-strategies.md`.
- **Readability:** the deck is all text, and the rules are explicit enough to test.

## The seven indicators and what they actually specify

| Indicator | Rule as written | What it is underneath | Testable? |
|---|---|---|---|
| **SPX Credit Spread (9am CST)** | At 9:05 CST a label says bull put / bear call / no trade. Short strike at **0.35 delta**. Enter the same strikes for 0DTE **and** 1DTE. **Hold the 0DTE to expiry**; stop at 2× credit. Close the 1DTE at 50% or by 3:00–3:30 CST. Skip FOMC ± 1 day | morning direction call + near-the-money credit spread held to expiry | yes: SPY 0DTE on Alpaca quotes, with direction from the first 30 minutes or from his posted daily calls |
| **Tag n Turn** | Price tags the outer Bollinger Band, a reversal bar forms, and the next bar breaks the setup high/low. Target is the opposite band. "Gold" when T5 < 30 or > 70 | standard Bollinger Band mean-reversion + oscillator filter | yes, on price data alone |
| **SPX Income System** | Setup bar between 9:30 and 11:30 ET; entry when the next bar breaks its high/low. Sell a 0DTE credit spread with **short strike at the breakout level**. T1/T2 = entry ± 1.5/2.0 × ATR(14) | inside/setup-bar breakout, sold at the money | yes |
| **RLS / RLS 1.1** | Trailing-line colour flip (SuperTrend-style) graded A+/A/B/C by T5 extreme, supply/demand zone and volume. Liquidity sweep labels (BSL/SSL). Grey box = range | SuperTrend + public "liquidity sweep" / order-block concepts | partly (the grade weights are unknown) |
| **SPY/SPX Close Forecast (2pm CST)** | At 2:00 CST a 3 pm close forecast "based on gamma levels and open interest" locks in. Use it for 0DTE iron fly / condor / credit spreads; let them expire | a number we can score directly | **yes: compare against a naive forecast (the 2pm price itself)** |
| **RC Level Manager (RLM 1.1)** | Paste the day's levels: base, R1–R8, S1–S8, plus prior day high/low. Above base = bullish. SBUY/SSELL when higher timeframes agree. MTF table of RSI, trend and ADX "strength" | the levels are prev close ± k·ATR(14) (solved in `2026-12-02-r8-s8-levels.md`) | already done |
| **RC MTF Scan** | Up to 20 symbols ranked by a trend score, each shown at its R/S level, with RSI > 50 and ADX-type strength > 20 | multi-timeframe trend vote, matching the ±31 weighted score inferred earlier | yes |

## Claims that don't hold up

- **"Gamma levels, open interest, put/call ratios" as inputs (9am CS and 2pm Forecast).**
  - TradingView Pine indicators can't read option open interest or gamma.
  - The only way such values reach the indicator is by pasting them in. That is exactly how RLM works, and the
    pasted "levels" are prev close ± k·ATR.
  - So the "gamma" input is, most likely, the ATR level table.
- **"100% success in May" for the 9am indicator** (RC Premium, 2026-05-31).
  - His own **"Jun22 9am CST Challenge Tracker"** for that one week shows a **−$3,796** loss on a $25k start
    after 33 trades.
  - That's 23 wins (70%) with an average win of $441. The losses were mostly $800–$2,800 each.
  - The tracker also mixes in naked stock calls and puts, not only the SPX credit spread from the deck.
- **The 2pm tracker for the same week:** +$1,792 on 12 trades, 75% wins, average win $558, average loss
  −$1,077.
- **Built-in audit table:** "last 30 trades" plus a weekday win-rate breakdown. That's too short a window to
  mean anything, and the window is chosen by the seller.

## What carries into the roadmap

- **Two of his products are fully specified rules, so they become benchmark books** (Phase 1 / Phase 3) next
  to the replay and the proxy:
  - **9am CS rule:** 0.35-delta credit spread, held to expiry with a 2× stop.
  - **2pm forecast:** score the forecast numbers he posted against a naive baseline, then trade the iron
    fly/condor rule.
- **The challenge trackers are his own records of results.** The archive holds about 40 of them
  (Jan–Jul 2026). Phase 1 compares each tracker week against the same alerts replayed on real prices.
