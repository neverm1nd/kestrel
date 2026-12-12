"""
Generic setup test: a stock closes at a fresh 52-week high. What happens next, across all F&O stocks?
Research only; nothing is traded from it.

Rules, fixed before the run:
- Event: close above the highest high of the previous 252 sessions, and the previous close was not
  (first day of the breakout). Needs 252 sessions of history.
- Outcome from the event close: 5 and 10 session returns, and the lowest close in the next 5 sessions.
  Breakdown = that lowest close is more than 2% below the breakout close. Held = it is not.
- Excess return = the stock's return minus the average of all F&O stocks on the same day, so market days
  do not look like breakouts.
- Market condition (your idea): NIFTY's open on the NEXT session against the event close.
  Gap up = at least +0.3%. Flat or down = otherwise.
- Split: development before 1 Jan 2025; holdout from 2025 on. Never used for this setup before.
- Significance: t-statistic across days (each day's events averaged), so one day counts once.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from levels import data as ld  # noqa: E402

HOLDOUT = pd.Timestamp("2025-01-01")
GAP_UP = 0.003
LOOKBACK = 252


def stock_frame(sym: str) -> pd.DataFrame | None:
    px = ld.stock_daily(sym)
    if px is None or len(px) < LOOKBACK + 15:
        return None
    px = px[~px.index.duplicated(keep="last")].sort_index()
    c, h = px["close"].astype(float), px["high"].astype(float)
    c, h = c.where(c > 0), h.where(h > 0)                 # zero or negative prices are bad rows
    prior_high = h.shift(1).rolling(LOOKBACK, min_periods=LOOKBACK).max()
    brk = (c > prior_high) & (c.shift(1) <= prior_high.shift(1))
    f = pd.DataFrame({"symbol": sym, "date": px.index, "close": c.to_numpy()})
    f["fwd5"] = (c.shift(-5) / c - 1).replace([np.inf, -np.inf], np.nan).to_numpy()
    f["fwd10"] = (c.shift(-10) / c - 1).replace([np.inf, -np.inf], np.nan).to_numpy()
    f["fmin5"] = (c[::-1].rolling(5, min_periods=5).min()[::-1].shift(-1) / c).to_numpy()
    f["brk"] = brk.to_numpy()
    f["next_open"] = px["open"].astype(float).shift(-1).to_numpy()
    f["next_date"] = pd.Series(px.index).shift(-1).to_numpy()
    f["_o"] = px["open"].astype(float).to_numpy()
    f["_h"] = h.to_numpy()
    f["_l"] = px["low"].astype(float).where(px["low"] > 0).to_numpy()
    f["_c"] = c.to_numpy()
    return f


COST = 0.002        # round trip for a delivery trade: STT both ways and charges (assumption; check against costs.py)
STOP, TARGET, DAYS = 0.02, 0.04, 10


def trade(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, i: int) -> float | None:
    """
    Buy at the next session's open after a breakout on day i. Stop 2% below entry, target 4% above,
    exit at the close of day 10 otherwise. If stop and target are both inside one day's range, the stop
    is taken first (the daily bar cannot show the order). Returns the return after costs.
    """
    if i + 1 + DAYS >= len(c) or not np.isfinite(o[i + 1]) or o[i + 1] <= 0:
        return None
    entry = o[i + 1]
    stop, target = entry * (1 - STOP), entry * (1 + TARGET)
    for k in range(i + 1, i + 1 + DAYS):
        if o[k] <= stop:
            return o[k] / entry - 1 - COST
        if l[k] <= stop:
            return stop / entry - 1 - COST
        if o[k] >= target:
            return o[k] / entry - 1 - COST
        if h[k] >= target:
            return target / entry - 1 - COST
    return c[i + DAYS] / entry - 1 - COST


def tstat_by_day(values: pd.Series, days: pd.Series) -> float:
    per_day = pd.Series(values.to_numpy()).groupby(days.to_numpy()).mean()
    if len(per_day) < 3 or per_day.std(ddof=1) == 0:
        return float("nan")
    return float(per_day.mean() / (per_day.std(ddof=1) / np.sqrt(len(per_day))))


def summarise(ev: pd.DataFrame, label: str) -> dict:
    if ev.empty:
        return {"group": label, "n": 0}
    return {"group": label, "n": len(ev), "days": int(ev["date"].nunique()),
            "fwd10%": round(100 * ev["fwd10"].mean(), 2), "excess5%": round(100 * ev["xs5"].mean(), 2),
            "t_xs5": round(tstat_by_day(ev["xs5"], ev["date"]), 2),
            "excess10%": round(100 * ev["xs10"].mean(), 2), "t_xs10": round(tstat_by_day(ev["xs10"], ev["date"]), 2),
            "up10%": round(100 * (ev["fwd10"] > 0).mean(), 1),
            "breakdown5%": round(100 * (ev["fmin5"] < 0.98).mean(), 1)}


def main() -> int:
    pd.set_option("display.width", 220)
    pd.set_option("display.max_columns", 30)
    syms = pd.read_csv(ROOT / "data" / "fno_stocks.csv")["symbol"].str.upper().tolist()
    frames = [f for f in (stock_frame(s) for s in syms) if f is not None]
    allf = pd.concat(frames, ignore_index=True)
    allf["date"] = pd.to_datetime(allf["date"])
    # same-day universe average, for excess returns
    day_avg5 = allf.groupby("date")["fwd5"].mean()
    day_avg10 = allf.groupby("date")["fwd10"].mean()
    allf["xs5"] = allf["fwd5"] - allf["date"].map(day_avg5)
    allf["xs10"] = allf["fwd10"] - allf["date"].map(day_avg10)
    # NIFTY open on the next session, against the event close
    nifty = ld.index_daily("NIFTY")
    nifty = nifty[~nifty.index.duplicated(keep="last")].sort_index()
    nxt_open = nifty["open"].astype(float).shift(-1)
    nifty_gap = pd.Series((nxt_open / nifty["close"].astype(float) - 1).to_numpy(), index=nifty.index)
    rets = []
    for sym, g in allf.groupby("symbol", sort=False):
        o, h, l, c = g["_o"].to_numpy(), g["_h"].to_numpy(), g["_l"].to_numpy(), g["_c"].to_numpy()
        for i in np.flatnonzero(g["brk"].to_numpy()):
            rets.append((g.index[i], trade(o, h, l, c, i)))
    tr = pd.DataFrame(rets, columns=["idx", "trade_ret"]).dropna().set_index("idx")
    allf["trade_ret"] = tr["trade_ret"].reindex(allf.index)
    ev = allf[allf["brk"] & allf["xs10"].notna() & allf["fmin5"].notna()].copy()
    ev["next_day"] = pd.to_datetime(ev["next_date"])
    ev["nifty_gap"] = ev["date"].map(nifty_gap)
    print(f"Stocks: {len(frames)}; stock-days: {len(allf):,}; breakout events: {int(allf['brk'].sum()):,}")
    for name in ("development", "holdout"):
        e = ev[ev["date"] < HOLDOUT] if name == "development" else ev[ev["date"] >= HOLDOUT]
        rows = [summarise(e, "all breakouts"),
                summarise(e[e["nifty_gap"] >= GAP_UP], "NIFTY gaps up next day (>= +0.3%)"),
                summarise(e[e["nifty_gap"] < GAP_UP], "NIFTY flat or down next day")]
        print(f"\n{name.upper()}")
        print(pd.DataFrame(rows).to_string(index=False))
        print(f"  Trade rule (buy next open, stop 2%, target 4%, 10-day exit, 0.2% costs):")
        for label, sub in (("all breakouts", e), ("NIFTY gaps up", e[e["nifty_gap"] >= GAP_UP])):
            t = sub.dropna(subset=["trade_ret"])
            if t.empty:
                continue
            print(f"    {label:<16} trades {len(t):>5}  avg {100*t['trade_ret'].mean():+.2f}%  "
                  f"win {100*(t['trade_ret']>0).mean():.1f}%  t(by day) {tstat_by_day(t['trade_ret'], t['date']):+.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
