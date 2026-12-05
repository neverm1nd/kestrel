# OI buildup backtest

Tests the usual reading of futures open interest, with and without exceptional futures volume.
Code: `levels/nse_fo.py`, `levels/oi_backtest.py`, `scripts/fetch_nse_fo.py`, `scripts/run_oi_backtest.py`.

## Patterns (thresholds fixed before any results)
| Pattern | Price move | OI change | Expected by the usual reading |
|---|---|---|---|
| Long buildup | at least +0.5 ATR | at least +5% | up |
| Short buildup | at most -0.5 ATR | at least +5% | down |
| Short covering | at least +0.5 ATR | at most -5% | up |
| Long unwinding | at most -0.5 ATR | at most -5% | down |

- OI is summed across all expiries, which removes most of the rollover effect.
- `_bigvol`: futures turnover at least 2x the median of the previous 20 days. `_ordvol`: everything else.
  Turnover in rupees is used because it has the same units in both NSE file formats.
- Skipped: days within 3 calendar days of the near-month expiry, the first day after a roll, and OI changes
  above 80% (splits, lot-size changes).
- 10-day cooldown per pattern per stock.

## Measurement
Same as the level backtest: outcomes from the next day's open over 5, 20 and 60 days, in ATRs and relative to
NIFTY; matched baseline days; date-block bootstrap; Benjamini-Hochberg q-values; by year and regime;
walk-forward; last 24 months held out. The extra table compares each pattern's big-volume version with its
ordinary-volume version: the direct test of whether exceptional volume adds anything.

## Caveats
- Rising OI shows new positions, not which side was the aggressive one.
- Cash-futures arbitrage and hedging add OI and volume with no directional view.
- Stocks renamed or delisted since 2016 have no Kite price history, so a little survivorship bias remains;
  the report gives the count.
