# Level scanner rules

Descriptive only. The scanner reports chart structure; it never says buy or sell.
All settings live in `levels/core.py` (`Params`). Fix them before testing and do not tune them per stock.

## Universe and data
- 219 NSE stocks with futures (`data/fno_stocks.csv`, rebuilt by `scripts/build_fno_list.py`), plus NIFTY,
  BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTY NEXT 50 and SENSEX.
- Daily candles from the Kite historical API, about 10 years, cached in `data/ohlc/`.
- Indices: price from the spot index, volume from the continuous front-month future.
- Weekly and monthly candles are built from daily candles.

## No look-ahead
- A weekly bar counts only once complete: on its Friday, or the next trading day if Friday was a holiday.
  A monthly bar: on the last weekday of the month, or the next trading day after it.
- The current, unfinished week or month is shown separately as `*_provisional`.
- A swing point is dated to the bar that confirms it, N bars after the high or low.
- ATR, zones, touches and volume measures use only data up to the scan date.
- `tests/test_levels.py` checks this with a replay test.

## Swing points
- Swing high at bar i: higher than each of the N bars before it, and at least as high as each of the N bars after.
  Swing low is the mirror. N = 5 daily, 3 weekly, 2 monthly.
- Lookback: 1 year of daily swings, 5 years of weekly, all monthly.

## Zones
- Swing prices are grouped from the lowest up. A group may span at most 0.5 ATR of its timeframe, so groups
  cannot chain into a wide band.
- Each zone is padded by 0.25 ATR on each side, so a zone is at most 1 ATR wide.
- A zone needs at least 2 swing points. A single swing point is not treated as a level.
- Support: the nearest zone wholly below the close. Resistance: the nearest zone wholly above.
  A zone containing the close is reported separately as `{tf}_in_zone`.
- These settings were chosen on real data so that "near" flags fire for a minority of stocks
  (about 20% daily, 12-19% weekly, 4-6% monthly on 27 Nov 2026). They were set from how often labels
  fire, not from returns, so the backtest stays fair.

## Touches
- A touch is a bar entering the zone after price has been at least 1 ATR away from it. Sideways bars inside the
  zone count once.
- `wtouches` weights touches by age with a 2-year half-life.
- `touch_relvol`: average of volume on touch bars divided by the median of the previous bars
  (50 daily, 26 weekly, 12 monthly).

## Labels
| Column | Rule |
|---|---|
| `{tf}_near_support` / `_near_resistance` | Close within 0.5 daily ATR of the zone edge, or inside it |
| `{tf}_inside_zone`, `{tf}_in_zone` | Close inside a zone, and that zone's range |
| `{tf}_last_break` | Within the last 10 daily / 6 weekly / 3 monthly completed bars: previous close at or below the zone top (zones as of the previous bar) and this close above the top by at least 0.25 ATR. Break down is the mirror |
| `{tf}_last_retest` | First bar after a break, within the same window, that comes back into the zone |
| `{tf}_provisional` | Same break test, using today's close against the unfinished week or month. It can change |
| `relvol` | Today's volume divided by the median of the previous 20 days (today excluded). `relvol_high` at 2.0 or more. Blank for indices in the last 7 and first 2 calendar days of a month (futures roll) |
| `near_52w_high` / `near_52w_low` | Close within 0.5 daily ATR of the 252-day high or low |
| `profile_poc_approx` | Price with the most volume over 252 days. Each day's volume is spread evenly across its range, so this is approximate |
| `tags` | `locked_day` (high equals low), `thin_session` (volume under 0.3 of its median), `expiry_window` |

Distances are given in percent and in daily ATRs.

## Corporate actions
- A move above 25% on a day NIFTY moved under 5% is flagged in `corp_suspects`.
- Record what you check in `data/corporate_actions.csv` with columns `symbol,date,ratio,note`.
  `ratio` 2 means a 1-to-2 split or 1:1 bonus (earlier prices divided by 2, volume multiplied).
  `ratio` 1 means a genuine move.
- History before an unexplained jump is dropped (`history_from`), so no zone spans it.

## Backtest
`scripts/run_level_backtest.py`, implemented in `levels/backtest.py` and `levels/stats.py`.
- Events fire on day t from data up to t's close. Outcomes are measured from day t+1's open.
- 10-day cooldown per label and timeframe per stock.
- Outcomes in ATRs: 5, 20 and 60-day return relative to NIFTY (indices: raw), +1 ATR before -1 ATR within
  20 days, zone hold over 10 days, and the largest favourable and adverse move within 20 days.
- Baseline: up to 3 random days per event from the same stock and year, with the same volatility tercile and
  NIFTY trend, and a placebo zone at the same relative distance and width.
- Alternatives tested as labels: near the 52-week high and low.
- Statistics: date-block bootstrap (28-day blocks), Benjamini-Hochberg q-values, results by year, by NIFTY
  trend and India VIX regime, and yearly walk-forward with a 90-day embargo.
- The last 24 months are a holdout, excluded by default. `--holdout` runs it once and records that it was used.
- Survivorship: add `data/fno_membership.csv` (`symbol,from,to`) for point-in-time F&O membership.
  Without it the report warns that results are optimistic.
