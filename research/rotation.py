"""US -> India rotation: is NIFTY's out- or under-performance vs the Nasdaq a usable signal?

rel_n   NIFTY n-day return minus the Nasdaq's over the same days (Nasdaq up to its last close before the
        Indian session), as of yesterday's close: known before the open.
Tests (2016-23 fit / 2024-26 judged, Newey-West t-stats for overlapping windows):
  persist  does rel_n predict NIFTY's next h-day return?
  revert   does rel_n predict the NEXT h-day relative return (does the gap close)?
  nasdaq   after a Nasdaq fall, what does NIFTY do next?
Plus the rolling 60-day correlation of NIFTY with the previous Nasdaq session, now vs history.
Run: python -m research.rotation
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from levels import macro
from research.global_cues import before, load_idx, nw_t

SPLIT = "2024-01-01"


def frame():
    n = load_idx("NIFTY")["close"]
    q = macro.load_global("NASDAQ")["close"]
    q.index = pd.to_datetime(q.index)
    df = pd.DataFrame({"nifty": n})
    df["ndq"] = before(df.index, q)                      # Nasdaq's last close before each Indian session
    df = df.dropna()
    df["r_n"] = np.log(df["nifty"]).diff()
    df["r_q"] = np.log(df["ndq"]).diff()
    for k in (20, 60):
        df[f"rel{k}"] = (np.log(df["nifty"]) - np.log(df["nifty"].shift(k))) - (np.log(df["ndq"]) - np.log(df["ndq"].shift(k)))
        df[f"ndq{k}"] = np.log(df["ndq"]) - np.log(df["ndq"].shift(k))
    for h in (5, 20):
        df[f"fwd_n{h}"] = np.log(df["nifty"].shift(-h)) - np.log(df["nifty"])
        df[f"fwd_rel{h}"] = df[f"fwd_n{h}"] - (np.log(df["ndq"].shift(-h)) - np.log(df["ndq"]))
    df["ndq5"] = np.log(df["ndq"]) - np.log(df["ndq"].shift(5))
    df["corr60"] = df["r_n"].rolling(60).corr(df["r_q"])
    return df


def main():
    df = frame()
    periods = (("2016-23", df[df.index < SPLIT]), ("2024-26", df[df.index >= SPLIT]))
    print(f"NIFTY vs Nasdaq, {df.index[0].date()} to {df.index[-1].date()}")
    print(f"{'test':34} {'period':8} {'slope':>7} {'t':>6} {'corr':>6} {'days':>5}")
    tests = [("persist: rel20 -> NIFTY next 5d", "rel20", "fwd_n5", 5),
             ("persist: rel20 -> NIFTY next 20d", "rel20", "fwd_n20", 20),
             ("persist: rel60 -> NIFTY next 20d", "rel60", "fwd_n20", 20),
             ("revert: rel20 -> relative next 20d", "rel20", "fwd_rel20", 20),
             ("revert: rel60 -> relative next 20d", "rel60", "fwd_rel20", 20),
             ("nasdaq: ndq5 -> NIFTY next 5d", "ndq5", "fwd_n5", 5),
             ("nasdaq: ndq20 -> NIFTY next 20d", "ndq20", "fwd_n20", 20)]
    for name, x, y, lag in tests:
        for per, sub in periods:
            b, t, c, n = nw_t(sub[x].values, sub[y].values, lags=lag)
            print(f"{name:34} {per:8} {b:7.3f} {t:6.2f} {c:6.3f} {n:5d}")
    print("\nWhen NIFTY beat the Nasdaq by 5%+ over 60 days, what came next (20 days)?")
    for per, sub in periods:
        for lab, m in (("NIFTY ahead 5%+", sub["rel60"] > 0.05), ("NIFTY behind 5%+", sub["rel60"] < -0.05),
                       ("in between", sub["rel60"].abs() <= 0.05)):
            s = sub[m].dropna(subset=["fwd_n20", "fwd_rel20"])
            if len(s):
                print(f"  {per} {lab:17} {len(s):4d} days: NIFTY next 20d {100 * s['fwd_n20'].mean():+.2f}%, "
                      f"vs Nasdaq {100 * s['fwd_rel20'].mean():+.2f}%")
    c = df["corr60"].dropna()
    last = df.dropna(subset=["rel60"]).iloc[-1]
    print(f"\nNow ({df.index[-1].date()}): NIFTY vs Nasdaq over 20 days {100 * last['rel20']:+.1f}%, over 60 days "
          f"{100 * last['rel60']:+.1f}%; 60-day correlation {c.iloc[-1]:+.2f} "
          f"(history: median {c.median():+.2f}, 10th pct {c.quantile(0.1):+.2f}, 90th {c.quantile(0.9):+.2f}); "
          f"rel60 percentile {100 * (df['rel60'].dropna() < last['rel60']).mean():.0f}%")


if __name__ == "__main__":
    main()
