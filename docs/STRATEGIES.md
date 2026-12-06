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
| LOSS GUARD | daily loss limit (1% of the account, see DAY/WEEK/MONTH LIMITS): alerts at 50% and 80%, entries locked and all options flattened at 100% |
| SQUARE-OFF | all NSE/BSE options closed at 15:15, MCX options 15 minutes before the MCX close; no cancel |
| DAY/WEEK/MONTH LIMITS | whole account (manual and Kestrel trades, F&O, MCX, stocks): no new trades for the day after a loss of 1% of the account, the rest of the week after 2.5%, or the month after 5% (`risk.loss_limits_pct`; each % of the account value when the period began, so the rupee limits move with the account: about ₹58,800 / ₹1,47,000 / ₹2,94,000 on 6 Dec 2026); risk per trade halved once half the week or month limit is lost |
| ACCOUNT P&L | data/account_pnl.json: each day's whole-account P&L, recorded from Kite at the F&O close and after MCX closes (charges estimated), replaced by exact figures from Zerodha contract notes (scripts/import_contract_notes.py). Drawdown is measured against the account value from Kite, not capital_allocated |
| COOLDOWN | 2 losing trades in a row today: no new trades until tomorrow, "Place for real" included |
| DRAWDOWN | below the account's best level (`risk.drawdown_levels_pct`): 8% pauses new trades for 3 trading days (once per drawdown); from 8% risk per trade falls smoothly, to half at 12% and never below a quarter; 15% stops trading |
| POSITION GUARD | every minute in NSE and MCX hours: a Telegram alert when any underlying's open positions (manual too) can lose more than 0.5% of the account (`risk.max_position_risk_pct`), or have no defined maximum loss. Max loss = worst expiry P&L from the average prices, or the loss to a pending stop-loss trigger. Alert only, never touches orders; again the same day only if the risk grows 25%+ |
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

## SIZING AND PYRAMIDS (core/sizing.py, scanner/size_command.py, scanner/pyramid.py)
- Budget per position = risk.max_position_risk_pct (0.5%) of the account value. Full lots = budget / (entry-to-stop x rupees per point per lot).
- /size in Telegram prints the lots and a 50/25/25 plan: 50% now; at +1R move all stops to entry and add 25%; at +2R move stops to +1R and add the rest. Read-only.
- Manual positions with a stop-loss order covering them get a plan automatically. At each level Kestrel sends an alert with [Do it] [Skip] (NSE/BSE F&O; MCX gets instructions only). Nothing is sent to Kite without the tap. On a tap it re-checks (next step, position open, price not more than 0.25R back below the level, risk rules), moves the stops first (if any move fails, it adds nothing), buys with a limit at most 3% above the level, then places a stop for what filled. It also warns when you add to a losing position.
- Kestrel's picks are sized from the same 0.5% of the account, but trade 1 lot until their play is promoted.
- Trend filter for adds: research/intraday_trend.py (minute data, thresholds from 2016-2021, judged on 2022+). No measure passed on NIFTY, BANKNIFTY or SENSEX (best held-out t about 1.9; BANKNIFTY momentum turned slightly negative after 2022), so adds are price-based only. Re-run yearly.

## IDEA READER (scanner/ideas.py)
- Share an X post (link, screenshot, or both) to the Telegram bot with your view in the caption or the next message ("skip" for none). /idea SYMBOL VIEW checks a view with no post.
- Claude Sonnet 5.5 reads the post and chart (symbol, direction, levels, time frame). Kestrel's checks are computed from its own data, not by Claude: level zones, trend, strength vs NIFTY, futures OI buildup, stock-option OI, delivery %, MWPL/ban, events and expiry, NIFTY, your open positions. Each is for, against or a note; Claude writes a short overall line. Advice only, never traded.
- Every idea is scored after 1, 5 and 20 sessions (scripts/score_ideas.py in the evening update): /ideas stats gives scorecards by account, for your views, and for Kestrel's for/against count; a monthly summary goes to Telegram. Cost about ₹1-1.5 per post (/ideas cost).
- X posts are read through X's public oEmbed endpoint (text only, no API, no scraping).

## ACCUMULATION research (research/accumulation.py) — not traded
- Slow 10-day futures OI buildup in stocks, with no news, plus basis, option, IV, delivery and MWPL rules fixed in advance. Development 2017-2023: OI rules only +0.78% vs market at 20 days (t 1.74, 6/7 years), all rules 26 signals. Holdout 2024-26 (run once, 2026-12-06): OI rules only -0.03% (109 signals), all rules +0.04% (14). No edge: used only as a context line in the idea reader.
