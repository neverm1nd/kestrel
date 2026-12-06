# Kestrel strategies: names and status

Names to use when talking about, testing or building strategies. Telegram messages, the end-of-day
report and `/forward` use the same names.

## Running (paper)

### LEVELS: option spreads on support and resistance
Ideas from the daily level scan (rules), priced by the same model, the best paper-traded at the pick
runs (09:30, 11:00, 13:00; at most 3 a day, one per index or stock). Five plays:

| Name | Setup | Trade |
|---|---|---|
| LEVELS·Breakout | daily close above resistance | bull call spread |
| LEVELS·Breakdown | daily close below support | bear put spread |
| LEVELS·Fade | the same breakdown, betting it fails | bull put spread |
| LEVELS·Support | at support, or a retest of a broken resistance from above | bull put spread |
| LEVELS·Resistance | at resistance, or a retest of a broken support from below | bear call spread |

Backtest (2016-2026, index options, after costs): no edge. Level trades earned about what the same
trades on random days earned. `LEVELS·Support` after a retest lost reliably.

### CHARTDESK: ideas from the evening chart report
The chart-trader report's own ideas (`reports/daily/<date>_ideas.json`), used instead of LEVELS when
a report from the last 4 days exists. The same plays (`CHARTDESK·Breakout`, ...), plus trades the report
suggests without a level setup, such as iron condors (shown as plain `CHARTDESK`). Not backtested.

## Researched, not running

| Name | What | Backtest result |
|---|---|---|
| EXPIRY EVE | iron condor sold at the close before expiry, short strikes 0.5 or 1 expected move away, settled at expiry | FINNIFTY positive in 2016-24 and the holdout (few holdout trades; FINNIFTY now has monthly expiries only). NIFTY, BANKNIFTY: nothing. The one lead worth more testing. |
| PREMIUM | weekly or monthly iron condors and put credit spreads, entered every week, selling overpriced options | Index options are overpriced (implied above realised vol 72-79% of the time), but these trades lose slightly after costs. The "options rich" filter did not help. |

Report: `data/backtest/options_20261206/report.md`. Rerun: `python -m research.option_backtest`.

## Other parts (not strategies)

| Name | Role |
|---|---|
| EXPIRY GUARD | manages open credit spreads on expiry day (stop-loss, 15:10 alert); opens nothing |
| ENGINE30 | older 30-minute NIFTY/BANKNIFTY proposal engine; switched off (`engine_proposals: false`) |
| OI WATCH | open-interest spike scanner; information only |
| DAY TYPE | before each pick: expected swing (QUIET / NORMAL / WIDE vs what VIX implies) and events (RBI, Budget, election, US Fed, US CPI from `config/events.yaml`). Information and paper-log tag only; it changes no trade yet. Research: `python -m research.day_type` |
| ROTATION | money moving between US tech and India: ON when NIFTY's correlation with the Nasdaq (60 days) is under 0.15 and NIFTY is 5%+ ahead or behind over 60 days; UNWIND RISK when the correlation returns, the Nasdaq catches up or FIIs sell. In the 9:00 message (alert on change), pick notes ("bets against the flow") and the paper log split. Not a buy/sell signal: it did not predict NIFTY's direction (`python -m research.rotation`) |
| BIG GAP | a pick on a day its index opened 1%+ from yesterday's close is flagged and reported separately. Research: `python -m research.global_cues` |

## Safety (applies to everything)

| Name | Does |
|---|---|
| TRAIL LADDER | stop at -50% of max loss, moved up as profit grows; level-break exit at 15:20 |
| LOSS GUARD | daily loss limit Rs 40,000: alerts at 50% and 80%, entries locked and all options flattened at 100% |
| SQUARE-OFF | all NSE/BSE options closed at 15:15, MCX options 15 minutes before the MCX close; no cancel |
| WEEK/MONTH LIMITS | no new trades for the rest of the week after -₹60,000, or the month after -₹1,00,000; risk per trade halved once half of either is lost |
| COOLDOWN | 2 losing trades in a row today: no new trades until tomorrow, "Place for real" included |
| DRAWDOWN | 10% below the equity peak: 3 trading days paused (once per drawdown); then risk per trade falls smoothly, 100% at 10% to 50% at 15% and 25% near 20%; 20%: stop |
| SIZE = WIDTH | with 1 lot, "smaller" means a narrower spread: the rupee budget is cut and wider variants of an idea get 0 lots, so the selector takes a narrower one (paper and real alike). The VIX regime multiplier works the same way |
| STAND ASIDE | Budget and election-result days: no new trades |
| DIRECTION CAP | at most 2 open trades in the same direction |

Every real order passes these checks. Paper picks are still sent on blocked days, tagged "for real this would
be blocked", so the reports show whether each rule saves money.

## Review

| Name | Does |
|---|---|
| WEEKLY REVIEW | last trading day of the week, 15:45 (or `/review`): real and paper results, by play, pick time, day type, gap, rotation and discipline tags; picked vs not-picked ideas; play status changes |
| PLAY STATUS | each play is judged on the same-day results of all its selected ideas. RETIRED: latest 100 average + 1.5 standard errors < 0 (from 20 ideas; picks not sent, still measured, comes back if it recovers). WATCH: average + 0.5 SE < 0. PROMOTED (evidence for real money at minimum size): at 50/100/200/400 ideas, t ≥ hurdle after 1.5x the spread and bootstrap 95% lower bound > 0. SCALE: from 100 ideas, t ≥ max(3, stricter hurdle) after 2x the spread. Override: `automation.play_overrides` |
| HURDLE | max(2, one-sided z for 5% / (plays tested x 4 checkpoints)): about a 5% chance that any zero-edge play is ever promoted. With 10 plays: t ≥ 3.02; 20 plays: 3.23. Simulated (sd 0.8R, 10 plays): about a 5% chance any of 10 zero-edge plays is promoted; a +0.20R play is found by 200 ideas ~70% of the time, a +0.15R play ~40% by 200 and ~75% by 400 |
| RETIRE CALIBRATION | simulated over 200 ideas (sd 1R): a true +0.10R play is wrongly retired ~9%; zero edge ~31%; -0.10R ~70%; -0.20R ~96% (median 31 ideas) |
| TRIAL REGISTRY | data/trials.json: every play, backtest variant, research signal and filter tested (scripts/seed_trials.py each evening). Plays count toward the hurdle; the rest is the honest record of how much was tried |
| SLIPPAGE | each real entry is compared with the book quoted just before placing (forward_log fills table). After 5 real spreads, the ratio paid/modelled (if above 1) multiplies the spread charged when judging paper plays |
