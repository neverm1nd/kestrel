# Intraday trading framework (draft for the owner's review)

Status: **draft, nothing is live.** Every number marked *proposed* is a starting point to be set by the owner, not a
tested result. This document sets out the framework. It does not claim an edge. The framework is judged by forward
results, not by backtests alone.

Written for: the owner, and the feedback agent when it changes trading rules (keep it current).

## 1. Scope
- **Instruments (phase 1):** NIFTY and BANKNIFTY index options only. Both are liquid, and the trading plan already
  treats them as primary.
- **Later, optional:** one MCX commodity (gold or silver mini) once the NIFTY process is stable. Commodities trade
  until about 23:30 to 23:55 IST, so they need their own session rules and are not part of phase 1.
- **Holding period:** intraday only. Everything is closed before the square-off time (15:15 IST, see
  `config/trading_plan.yaml`). Overnight or positional holds are out of scope unless the owner writes a separate rule
  with a stated reason.

## 2. Daily context (read once before the session, then at each decision)
Answers three questions. If any answer is unclear, no new trade is taken.
1. **Overall trend** (daily chart): is the index above or below its 20-day moving average, and is that average rising
   or falling? *Proposed:* only trade the side that agrees with the daily trend.
2. **Today's character** (`core/day_type.py`): does today's expected move, from India VIX, look wide enough to make a
   trend worth riding? *Proposed:* skip days where the expected move is below the planned stop distance.
3. **Market regime** (`scanner/regime_detector.py`): trending or range-bound. *Proposed:* the trend setup runs only in a
   trending regime. In a range, no trend trades.

## 3. Setup (one only, in phase 1)
A **trend continuation after the opening range**, on the index:
- **Opening range:** high and low of 09:15 to 09:30 IST.
- **Long setup:** the index closes above the opening-range high and above VWAP (`scanner/vwap.py`), and daily trend is
  up.
- **Short setup:** mirror image: close below the range low and below VWAP, and daily trend is down.
- **Volume confirmation:** the breakout bar's volume is above the recent average. *Proposed:* 1.5 times the 20-bar
  average. Community tests suggest volume filters help, but this is unproven for NIFTY options.
- **Entry window:** 09:45 to 13:00 IST. *Proposed.* No breakouts after 13:00, when momentum fades.
- **Skip** the first 15 minutes after a scheduled event (existing `core/event_blackout.py` applies).

## 4. Liquidity and slippage gate (must pass before any order)
- Bid-ask spread on the chosen strike at most *proposed* 1% of the premium.
- Open interest on the strike above a *proposed* minimum, set per index.
- Expected slippage, from the order book, at most *proposed* 20% of the planned target distance. If the gate fails,
  the idea is dropped and the reason is logged. The trade is not forced to fit.
- For two-leg structures: both legs must pass the gate. Entry and exit must be placed so one leg cannot fill alone.
  *Open point:* confirm how Kite handles basket orders and market protection before relying on it (see section 9).

## 5. Entry
- Limit order at or near the mid price. Chase only a *proposed* two ticks, then cancel and log the miss.
- Entry is sent to Telegram for Approve first (existing proposal flow). Nothing is placed before the owner's Approve.
- One entry per setup. Averaging down is not allowed.

## 6. Stop loss (set at entry, never moved wider)
- **Structural stop:** the opposite side of the opening range for a range breakout, or a close back below VWAP.
- **Size check:** the position is sized so the loss at the stop is within the trading plan's per-trade risk
  (`max_position_risk_pct`, currently 0.5%). If the structural stop needs more size than that allows, the trade is
  skipped. The stop is never widened to fit a bigger position.
- Stops are placed as orders in the market, not only in the software, so they work if Kestrel is down.

## 7. Exit
- **Target 1:** *proposed* 1R (the stop distance), exit half the position. Move the stop on the rest to entry.
- **Trail:** the rest trails below VWAP for longs (above for shorts), or uses the existing trailing ladder
  (`core/exit_rules.py`). Trailing moves only in the trade's favour.
- **Time stop:** flat by *proposed* 14:45 if the trade has not moved, to avoid end-of-day noise.
- **Hard exits:** the square-off time, the daily loss limit, and the kill switch (`kill_switch_daily_loss_inr`).

## 8. Discipline (rules that matter more than the setup)
- At most 3 trades a day (trading plan limit). After 2 losing trades in a row, no more trades that day.
- Each trade is journaled with its setup name, the gate values, the entry, stop, exit reason and slippage. Ideas that
  were not taken are logged too, so the forward test can be judged honestly.
- Weekly review: count trades, expectancy after costs, largest loss, and rule breaches. Rule breaches are reported
  even when they made money.

## 9. Validation (how the framework earns trust)
1. **Sanity backtest only:** a quick check on past option premium data to rule out ideas that clearly lose after costs.
   It does not prove an edge. Regimes change, and short-term option results vary a lot from period to period.
2. **Forward test:** paper trades, or the smallest allowed size, for a *proposed* 8 to 12 weeks across changing market
   conditions. The rules are frozen for the whole test. Parameters are not tuned during it.
3. **Pass criteria (proposed):** positive expectancy after brokerage, STT, exchange charges, GST and measured slippage;
   no single loss larger than the planned risk; rule breaches below an agreed count.
4. **Kill criteria (proposed):** if the forward test fails its pass criteria, stop the setup and write down why. Do not
   tweak it into a pass.

## 10. Open questions for the owner
- Which exact daily trend test: moving average slope, higher highs and lows, or both?
- Is 1.5 times average volume the right confirmation, or do you prefer no volume filter in phase 1?
- Maximum acceptable slippage as a share of the target. The 20% above is a guess.
- Whether to use paper trades or the smallest live size for the forward test.
- Whether commodities are phase 2, and which one.

## 11. Unverified items (do not rely on these until checked)
- How Kite basket orders and market protection behave for two-leg option orders. Check the Kite API docs and test with
  the smallest size.
- Whether the existing liquidity gate checks slippage against the planned exit, or only spread and open interest.
- The volume and VWAP filters are common in published scripts, but I found no reliable test of them on NIFTY options.
