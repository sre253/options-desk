# RC strategy materials (public Google Drive folder): what's inside and what holds up

Source: the RC software onboarding folder shared with subscribers, mostly 2023–2024 material. It holds:
- 10 NinjaTrader bots ("algos")
- 13 NinjaTrader indicators
- decks for the TradingView and thinkorswim (TOS) tools
- training slides
- three spreadsheets, including the bot parameters
- onboarding PDFs

I downloaded everything except a setup video and the third-party installers (ninzaRenko, Orenko,
Replikanto). Text was extracted from every deck, sheet and PDF. Nothing was installed or run.

The backtest script is `rc-drive/wealthium_backtest.py`.

## 1. The bots are closed source

Each NinjaTrader zip holds three files:
- `Info.xml`, which says the export was protected with Agile.NET, a commercial obfuscator
- a compiled DLL with the logic
- a `.cs` file that contains only NinjaTrader's auto-generated wrapper code

So the trading logic of PRISM, SPECTRUM, TITANIUM, TRILLIUM, WEALTHIUM and the others can't be read.
I didn't try to break the protection. Bots are licensed per machine ID and leased at $299–$699 a month.

The wrappers do expose which indicators the code calls, and with what inputs. Every input set matches a free
public indicator:

| RC name | Inputs exposed by the wrapper | Likely public original |
|---|---|---|
| RC Ultimatum (and the Ultimatum_V2 bot) | `RCSuperTrendIndicator(multiplier, period)` + `sma` | **SuperTrend**, the "cloud" |
| RC Alpha | `amplitude, deviation, atrLength, showChannels, showSignals` | **HalfTrend** (free TradingView script with exactly these inputs) |
| RC Beta | internal type `SupDemZones3_barTypes` | **SupDemZones** (free NinjaTrader supply/demand zones) |
| RC Channel | `regressionPeriod, multiplier`; calls `LizardIndicators.amaATR` | linear-regression channel ± k·ATR, using Lizard Indicators' free amaATR |
| RC Support Resistance | `lb, rb, vt` (left bars, right bars, volume threshold) | LuxAlgo **Support and Resistance Levels with Breaks** |
| RC High Low | `enh1, enh4, end1, enw1, enm1` | prior 1h/4h/day/week/month high and low |
| RC Inside Bar / Candle Bar / Radium | price, percent and tick offsets; colour inside, outside or reversal bars | inside bar, outside/engulfing bar, reversal-bar colouring |
| RC Events | news count, refresh interval, US-only | economic calendar overlay |

The `RCCandleBar` wrapper also has `youtube`, `telegram`, `author` and `version` inputs for the branding
overlay.

This fits what we found in `2026-12-02-r8-s8-levels.md`: the R1–R8/S1–S8 levels are the previous close ±
fixed fractions of ATR. **The toolkit is standard public indicators, renamed and sold on subscription.**

## 2. The strategies as taught

Every deck teaches the same entry pattern.

### Pattern 1: "Channel + cloud", used for every NinjaTrader bot

1. Wait for a "Channel Exit" alert, meaning price has moved outside the regression channel.
2. If the Ultimatum cloud (SuperTrend) is green and price is at the channel bottom, turn the bot on in
   Long-only mode. If the cloud is red and price is at the channel top, turn it on Short-only.
3. Set a stop worth about $300 or a fixed number of ticks, and **no profit target**.
4. Optional: run PRISM on a SIM account. When it takes a trade, turn on SPECTRUM ("high risk, high reward")
   on the real or prop accounts in the same direction.
5. Use Replikanto to copy the trades to every other account.

### Pattern 2: "GGG / RRR", used for the TradingView indicators

1. Sort the watchlist. Pick the top 3 gainers and bottom 3 losers, each moved at least 1% on the day.
2. On gainers, buy only when three things are green: the signal candle, the chart background (TOPTREND) and
   the UltiMACD dot. On losers, sell only when all three are red.
3. Exit on the opposite signal. Don't reverse.

Both patterns are trend-following pullback entries: SuperTrend direction, entered at a regression channel or
a supply/demand zone. That is a reasonable, well-known approach. The marketing claims around it are not
supported:
- "over 85% success with confluence"
- "96–97% success rate" for Wealthium
- "Don't miss it"

None of the decks shows a loss statistic, a drawdown, or out-of-sample results. The TradingView "RC ES
strategy" backtest slides are screenshots of TradingView's strategy tester run across 30+ tickers. That is a
selection of in-sample curve fits, not evidence.

The prop-firm parts of the decks are mostly affiliate funnels:
- APEX evaluation discount codes
- VPS referral links
- a broker referral
- trade copiers that run one signal across many accounts

The pitch is to "pass APEX evaluations" without personal money.

## 3. The one bot whose rules are written down: Wealthium

The parameters sheet (`AlgoTrading_Parameters.xlsx`, "Algo Parameters" tab) gives every setting for the
Wealthium bot. It is an **opening-range breakout with a tiny target and a large stop**:

| Setting | Range (ET) | Trade window | Target ticks | Stop ticks | Stop : target | Break-even win rate* |
|---|---|---|---|---|---|---|
| NQ Evening (confirm candle, 2 entries) | 20:00–20:30 | 22:00–23:30 | 20 | 100 | 5 : 1 | 84% |
| NQ Europe, long only | 02:05–02:10 | 02:10–03:00 | 10 | 120 | 12 : 1 | 93% |
| ES Europe, long only (20-sec chart) | 02:05–02:10 | 02:10–02:30 | 5 | 82 | 16 : 1 | 95% |
| NQ Early, no Tuesday, 5 entries | 09:30–09:35 | 09:35–10:30 | 15 | 240 | 16 : 1 | 94% |
| NQ Later, no Thursday | 09:45–10:45 | 10:45–16:00 | 18 | 155 | 9 : 1 | 90% |
| ES Early, no Monday | 09:30–09:35 | 09:35–11:00 | 5 | 40 | 8 : 1 | 90% |
| ES Later, long only, no Mon/Wed | 09:30–11:00 | 11:00–14:00 | 40 | 40 | 1 : 1 | 50% |
| RTY, long only, 3 entries | 09:30–09:35 | 09:35–11:00 | 5 | 50 | 10 : 1 | 93% |

\*Includes $4.50 round-trip commission per contract.

The "BE trigger" setting (move the stop to break-even after +40 or +15 ticks) almost never matters. In 7 of
the 8 rows the target is hit before the trigger.

**This is where the "96–97% win rate" comes from.** Risking 120 ticks to make 10 wins most of the time by
construction. A 92% win rate on NQ Europe still loses money. What counts is whether the win rate clears the
break-even column, and the decks never show it.

### Backtest: NQ, ES and RTY front-month futures (Yahoo), Sep 23 – Dec 2 2026

- **Method:**
  - one contract
  - entry 1 tick beyond the range high (long) or low (short), on the first break inside the trade window
  - re-entry allowed up to the max-entries setting
  - exit at the target, the stop (plus 1 tick of slippage), or the close at the end of the window
  - $4.50 commission per round trip
- **Fill order:** when one bar touches both the target and the stop, the true order can't be known from the
  bar. "Cons." assumes the stop came first, "Opt." assumes the target came first. The truth is somewhere
  between.

**5-minute bars, about 50 trading days:**

| Setting | Days traded | Trades | Win % | Needed | Avg win | Avg loss | Net (cons.) | Net (opt.) |
|---|---|---|---|---|---|---|---|---|
| NQ Evening | 36 | 71 | 77% | 84% | $81 | −$510 | −$3,700 | −$514 |
| NQ Europe long | 35 | 35 | 91% | 93% | $46 | −$610 | −$372 | −$372 |
| ES Europe long | 27 | 27 | 74% | 95% | $56 | −$278 | −$834 | −$834 |
| NQ Early | 40 | 196 | 81% | 94% | $70 | −$1,210 | −$34,822 | −$6,662 |
| NQ Later | 37 | 37 | 78% | 90% | $86 | −$784 | −$3,796 | −$2,926 |
| ES Early | 40 | 40 | 85% | 90% | $58 | −$517 | −$1,130 | −$555 |
| ES Later long | 12 | 12 | 67% | 50% | $214 | −$517 | −$354 | −$354 |
| RTY long | 36 | 94 | 79% | 93% | $20 | −$260 | −$3,673 | −$313 |

**1-minute bars, Nov 4 – Dec 2 only (about 15 trading days):**

| Setting | Trades | Win % | Needed | Net (cons.) | Net (opt.) |
|---|---|---|---|---|---|
| NQ Evening | 28 | 89% | 84% | +$459 | +$699 |
| NQ Europe long | 12 | 92% | 93% | −$109 | −$109 |
| ES Europe long | 9 | 56% | 95% | −$1,103 | −$1,103 |
| NQ Early | 75 | 89% | 94% | −$4,952 | +$1,448 |
| NQ Later | 14 | 100% | 90% | +$1,197 | +$1,197 |
| ES Early | 15 | 93% | 90% | +$295 | +$295 |
| ES Later long | 2 | 50% | 50% | −$22 | −$22 |
| RTY long | 37 | 92% | 93% | −$82 | −$82 |

**What this shows:**

- **All eight settings lose over the 60-day window, even when every ambiguous bar is counted as a win.**
- In the 15-day 1-minute sample, some settings came out ahead. NQ Later won 14 of 14, and NQ Evening and ES
  Early made small gains.
- **This is the payoff shape that produces "97% win rate" screenshots and blown accounts:**
  - most days make $20–$90
  - one bad day costs $500–$1,200 per contract, which is 10–16 good days
  - with five re-entries (NQ Early), one day can cost $2,400
- **The tick sizes are fixed and were set when NQ was about 15–18k.** At about 28k, a 240-tick (60-point)
  stop is about 0.2% of price. Single 1-minute bars after the open now span 100–300 NQ points. The stops are
  much tighter relative to today's volatility than when the settings were written.
- **Limitations:**
  - Small sample: about 50 days, and it includes the volatile November tape.
  - Yahoo continuous front-month bars; the 20-second ES chart is approximated with 1-minute bars.
  - The real bot may have rules beyond the sheet; the DLL is closed.
  - Read this as "the published settings show no edge here, and the payoff math needs a 90–95% hit rate," not
    as a full proof.

## 4. What's useful for us

- **Worth building ourselves, for free:**
  - SuperTrend
  - HalfTrend
  - a regression channel ± ATR
  - prior-period highs and lows
  - the prev-close ± k·ATR levels
  - an events (economic calendar) filter

  All are public formulas. `desk/ta/indicators.py` already has a Wilder ATR. The "trend + pullback to channel
  edge" idea is legitimate and testable, and we can test it on options with real quotes.
- **Not worth copying:**
  - small-target, huge-stop structures
  - "no target, $300 stop" left running unattended
  - copying one signal across many accounts
  - turning a second, higher-risk bot on because the first one fired
- **Rule for evaluating any claimed strategy, theirs or ours:** report average win, average loss, the
  break-even win rate, the worst day, and the worst drawdown. Never the win rate alone.
