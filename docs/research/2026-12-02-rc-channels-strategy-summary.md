# RC channels — strategy summary (Aug 1 – Dec 2, 2026)

Sources read, all from the same trader/group ("RC", YouTube "Right Choice Advisor"):

| Source | Volume |
|---|---|
| **RC - Options Premium** (Telegram `-1001431432035`) | 5,519 messages, 3,848 images |
| **2K Challenge Alerts** (Telegram `-1001668759613`) | 3,376 messages, 2,531 images |
| YouTube training + live-session videos linked in those channels | 30 of 32 (2 private), ~320k words of captions |

- 2K Challenge is mostly a copy of RC: 87% of its messages appear in RC word for word. Across both there
  are about **1,050 distinct entry calls**.
- Every image was viewed (contact sheets, plus a recheck pass for ones missed at slice boundaries) and every
  image was also OCR'd on-device. One photo failed to download.
- Everything below is what the group teaches and posts. Nothing here is verified against market data, and
  all win rates are the group's own.

## 1. The one core trade: 0DTE/1DTE index credit spreads, faded at an "extreme"

About 80% of all entries are the same structure:

- **Bear call spread** ("Bear Calls") sold above price when it is stretched up.
- **Bull put spread** ("Bull Puts") sold below price when it is stretched down.
- Instruments: mostly **SPX/SPXW**; also SPY, QQQ, IWM, RUT, DIA, NDX, GLD/SLV/USO, and single stocks
  (TSLA, NVDA, AMD, META, MU, SNDK…). SPY/QQQ/IWM are used as "10 contracts = 1 SPX" for small accounts.
- Alert format: `Sell SPX 7765P n Buy 7755P and collect $600 to $610 for today`, plus a broker fill ticket.
- **Widths and credits** (SPX):

  | Period | Width | Typical credit |
  |---|---|---|
  | Aug – Oct | 10 wide (some 5) | $2.60 – $6 |
  | From ~Nov 12 | 15 – 20 wide | $6 – $10 |

  ETFs run 1 – 3 wide for $0.30 – $1.30.
- **Expiry:** same day, or next day when entered overnight / late afternoon. Weekly/swing versions exist
  (Friday expiry, earnings dates).
- **Entry windows (ET):** overnight Robinhood session (~8–10 pm), premarket, **first 60–90 min after the
  open**, and ~4 pm for next-day expiry. Taught: skip the first 10–15 min after the open; practiced: often
  trades it.
- **Entries flip both ways the same day**: take profit on bull puts, then sell bear calls minutes later.
- **The caption credits are honest about the poster's own fills.** 484 of 498 checkable tickets (97%)
  filled within ~3% of the posted credit. Strike mismatches (16) are mostly typos.

### What makes it an "extreme" — the named signals

All of these are **closed-source TradingView indicators sold by the group**. None has a published
formula, which is the main obstacle to replicating anything.

| Name | What it is | How it's used |
|---|---|---|
| **R1–R8 / S1–S8 levels** ("R8/S8 strategy") | Daily levels per ticker, posted ~7–7:30 am ET, said to come from open interest/gamma. R8/S8 are the outermost. | **Price above R8 + a sell signal → bear calls above the day high. Below S8 + buy signal → bull puts below the day low.** The headline "low risk, daily income" rule; claimed 40/41 in one month. Weekly WR8/WS8 for swings. |
| **RLM 1.1 / 1.2** (FLM = futures-only, SLM = stocks-only) | Main signal indicator: buy/sell signals graded **A+ / A / B / D / F** with a % score and volume multiple (e.g. `A+ SSELL (-69.2%) 3.49x vol`), premium/discount zones, "bank buy/sell zones", magnetic/base level, multi-timeframe table and net score (−100…+100). | **A+ SBUY/SSELL** at R8/S8 = the 2K-challenge entry. "Super strong" = 5-min signal plus ≥3 of 4 higher timeframes agree and score beyond ±60. 1.2 adds the **Box** (Asia chop box). |
| **T5** | Multi-timeframe overbought/oversold oscillator (−100…+100) with a purple "fair value" baseline. | All timeframes beyond ±70–80 → fade; enter when the 5-min turns; hold while price stays on the right side of the baseline. **Chop release** (double/triple failed breaks at a level) at a top/bottom = A+ grade. **"MTF net score extreme"** and **"ALL-TF reversal"** alerts (Nov). |
| **RLM+T5 Confluence** | 1–4 star alert when both agree. | Used as the entry trigger; "4-star" trades sized up. |
| **Magic buy/sell** (SMagic/EMagic) | Signal flags on RLM/T5. | Confirmation, graded A. |
| **T6** (from late Nov) | Red/blue reversal triangles. | More signals, lower quality; best when it agrees with T5. |
| **Premarket Bull Trap / Bear Trap scanner** (MTFS stocks, MTFF futures) | Labels each ticker's expected first 60–90 min; read ~9:15 ET. | Bull trap → only shorts/bear calls that morning; bear trap → only longs/bull puts. "Gap", "inside range", "spans both" → skip. |
| **2 PM Afternoon Drift** | Conviction score (e.g. 7/8 bullish). | Picks the side for late-day trades and pin trades. |
| **Price Pulse** | Order-block volume levels. | "Sell block" above → bear calls beyond it. |
| **Box strategy** (RLM 1.2) | Asia-session range box. | Above box = bullish, below = bearish; edge becomes next day's S/R. Mostly futures; a "2KC with Box Strategy" restarted 11/9. |
| **Prism bot** | Paid NinjaTrader auto-trader on these signals (futures only, $349/mo). | Owner admits it loses in chop. |

### How positions are managed

- **Profit-taking:** the house style is **"trim 80%, hold 20% as a runner"** or **"let expire for 100%"**
  on far strikes. First takes at 20–50% of credit, 70–90% on trend days. Gain calls are posted as
  "X% up — take gains".
- **Stops:** for most of the period, **none on spreads**. Losers are held, rolled, hedged with an opposite
  spread, or covered by new trades. Written rules show up in two places only:
  - "**Plan B**" funded-account poster: R8 sell / S8 buy, **take profit at 50% of credit, stop at 2× credit**,
    never add to a loser, US hours only.
  - The R8/S8 training: "close if the loss reaches 2× credit". One explicit stop is called
    (SPX 7675/7685 bear call) and one "close if net debit hits $1,100".
- **Re-entry:** "wait for pullback, enter again" on the same strikes after taking gains; "enter one more
  time if it breaks".
- **Small-account rule:** close the open bull put when entering a new bear call, and vice versa.
- **Sizing:**
  - Risk **1/20 of the account per trade**; 5% max.
  - 2K challenge ladder: 1 SPX contract under $4K, 2 at $4K, 3 at $6K (or "every $2K = 1 SPX or 10 SPY").
  - "Don't miss" / "double size" calls go 2×.
  - The poster's own tickets are much larger: 5–25 SPX, 50–150 SPY/QQQ.

## 2. Secondary strategies

| Name | Behaviour | Track record seen |
|---|---|---|
| **Short iron fly / iron condor** | Last 30–90 min, centred on the predicted close; SPX wings 5–25 wide, ~$4–17 credit; "high risk, small size, not for the 2K challenge". | **Source of most named losses** (Aug 7, 14, 19, 28; Sep 2, 8, 9, 14, 28, 30; Nov 6). Claimed "wins 8 of 10". |
| **Long butterfly ("pin trade")** | At the predicted close, 1–2 contracts. | Occasional 100%+ wins. |
| **Earnings spreads** | Credit spread 1–5 days before the print, direction from the swing scanner (score >60 / <−60), often with a lotto. | Mixed: CSCO, HOOD, ACN, APP losses. |
| **Lottos / naked long options** | Small naked calls/puts; "MK" is a separate analyst's naked-call alerts with stops. | MK Aug: 4 stops; MK Nov: 17 alerts, 15 targets, 2 stops (self-reported). |
| **Debit spreads** | Occasional. | — |
| **Asia-session futures** (NQ, ES, GC, SI, CL, NG; micros) | 8–10 pm ET. Scanner picks the strongest ticker; trade with trend near the T5 baseline; "strength >25 → move to a higher timeframe"; copied across 5–20 prop accounts. | Only winners shown. |
| **Kalshi** | S&P range-bin and perpetuals using the same levels. | From 9/13; few posts. |

## 3. Account "challenges" and plans

- **2K-to-20K challenge** ("2KC" tag): new $2K Robinhood account, Level 3 + margin, restarted monthly.
  - Started 9/7 with overnight trades.
  - From 10/5: US hours only, no overnight.
  - Claims: "2K → 65K by 11/10, target 100K". Screenshots show $32K → $93K on the poster's Robinhood.
- **Plan A / Plan B:** A = pay for indicators/alerts; B = funded account with 25% of payouts to the group.
- **Prop firms:**
  - Options/stocks funded: Prosper/Trade Funder 250K for ~$4K.
  - Futures: Take Profit Trader, Apex, Lucid, Tradeify, FTMO, Bulenox.
- **Upsells and referrals:** heavy sales throughout — indicator plans at $349–399/mo, prop-firm referral
  links, 10–25% referral tiers. The owner also advises opening prop accounts in relatives' names.

## 4. Evidence vs claims

**Win rates the channels publish:**

- **Sep 1–15 trade blotter:** 236 trades, 213 profits, 20 losses, 3 open → 90% by count.
- **2K challenge stats:** 61 trades, **50 wins averaging +$260, 8 losses averaging −$520**, 3 open.
  - An average loss is 2× an average win, so the break-even win rate is 67%; at 86% wins the challenge is
    positive (≈ +$150/trade) **if the log is complete**.
  - One single overnight SPX 7550/7560 call spread at 25 lots lost **~$11–13K**, more than the whole
    challenge's logged profit. Credit-spread risk is fat-tailed.
- **Aug 24–28 journal:** 57 trades, 1 small loss (an iron fly).

**Where the posts and the images disagree:**

- **"% up" captions overstate:** e.g. 70% shown as ~54–57%, 50% as ~18%, 40% as ~24%, 15% as ~7%.
  Entry credits are accurate; gain percentages are not.
- **Losers recast as gains:** Monday-expiry bear calls that were $210–750 underwater on 11/9 were closed
  near breakeven and posted as gains. A RUT spread was −$1,392 intraday before recovering.
- **Big % figures are whole-account day gains** (30–60%), not per-trade.
- **Exits are often missing:** roughly 10–25% of entries have no explicit exit; they are folded into
  "take gains on all".
- **Fills followers may not get:** a 25-lot was canceled after a partial fill, a close order filled 0/50,
  ZS filled 32/50, QQQ 60/100, and Robinhood outages blocked closes on 10/20 and 11/4.
- **Admitted losing stretches:** Sep 20–21 overnight (a 2KC account −20%), Oct 5–16 (owner says the
  range approach broke when the market started trending), Oct 30 – Nov 3, Nov 16–17.

## 5. What could be tested in options-desk (no endorsement)

The only parts concrete enough to paper-trade without the group's closed indicators:

1. **Extreme-fade 0DTE SPX credit spread.**
   - Proxy for R8/S8: price ≥2–3σ from the prior close or VWAP, or beyond the prior-day high/low.
   - Sell a 10-wide spread beyond the day's extreme in the first 90 minutes.
   - Exits: take profit at 50% of credit, stop at 2× credit (their "Plan B" rule); also test the
     "trim 80% / let 20% expire" variant.
   - Size at 1/20 of the book.
   - Compare against options-desk's current v0.2 credit-spread rules, which already ladder entries and cap
     the take-profit exit.
2. **Bull-trap / bear-trap direction filter** at the open, proxied by the premarket gap direction and the
   first 15-minute reversal.
3. **Skip:** iron flies/condors into the close (where the losses concentrate), overnight holds (largest
   single loss), lottos, and anything needing the paid indicators.

Raw notes (per-slice image logs, per-video digests) are in the session scratchpad:
`notes/slice01..11_strategy.md`, `notes/slice*_images.jsonl`, `notes/videos_*.md`.
