"""Day classifier research: what can be known by 09:15 about how the Indian session will behave?

Outcomes for each session (index, daily bars):
  swing   (high - low) / open, divided by the move India VIX implied (VIX / sqrt(252)). 1.0 = as implied.
  trend   |close - open| / (high - low). Near 1: a trend day (closes at an extreme). Near 0: chop.
Inputs (all known by 09:15): VIX level and its 1-year percentile, VIX 5-day change, realised vol vs VIX,
10-day efficiency ratio, distance from the 20-day average, yesterday's swing, NR7 (yesterday the narrowest
of 7 days), the opening gap, events (config/events.yaml) and expiry days.
Fit on 2016-2023, judged on 2024-2026 only.
Run: python -m research.day_type
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from core import events as ev

SPLIT = pd.Timestamp("2024-01-01")
IDX = ["NIFTY", "BANKNIFTY", "SENSEX"]
FEATS = ["vix_pct", "vix_chg5", "rv_vix", "er10", "ma20_z", "prev_swing", "nr7", "abs_gap_z", "event", "expiry"]


def load(name):
    df = pd.read_csv(f"data/ohlc/IDX_{name}.csv", parse_dates=["date"]).set_index("date").sort_index()
    return df[(df["open"] > 0) & (df["high"] >= df["low"])]


def expiry_days(symbol: str) -> set:
    from levels import nse_fo
    out = set()
    sym = {"SENSEX": None}.get(symbol, symbol)
    if sym is None:
        return out
    for f in sorted(nse_fo.FO_DIR.glob("opt_*.csv.gz")):
        df = pd.read_csv(f, usecols=["symbol", "expiry"], compression="gzip")
        out |= set(pd.to_datetime(df.loc[df["symbol"] == sym, "expiry"]).unique())
    return out


def features(spot: pd.DataFrame, vix: pd.Series, expiries: set, impact: dict) -> pd.DataFrame:
    from core.day_type import features as base
    df = base(spot, vix, impact)
    df["oc"] = (spot["close"] / spot["open"] - 1) * 100
    df["expiry"] = df.index.isin(list(expiries)).astype(float)
    return df.dropna(subset=["swing", "trend"] + FEATS)


def ols(X, y):
    X1 = np.c_[np.ones(len(X)), X]
    return np.linalg.lstsq(X1, y, rcond=None)[0]


def pred(b, X):
    return np.c_[np.ones(len(X)), X] @ b


def r2(y, p):
    return 1 - np.mean((y - p) ** 2) / np.var(y)


def main():
    vix = load("INDIAVIX")["close"]
    for name in IDX:
        spot = load(name)
        sessions = [d.date() for d in spot.index]
        impact = ev.impact_days(sessions)
        df = features(spot, vix, expiry_days(name), impact)
        ins, out = df[df.index < SPLIT], df[df.index >= SPLIT]
        print(f"\n=== {name}: {len(ins)} days fit (2016-23), {len(out)} days judged (2024-26) ===")
        print(f"Average swing vs VIX-implied: {ins['swing'].mean():.2f} / {out['swing'].mean():.2f}; "
              f"average trend score {ins['trend'].mean():.2f} / {out['trend'].mean():.2f}")
        for tgt, ylog in (("swing", True), ("trend", False)):
            y_in = np.log(ins[tgt]) if ylog else ins[tgt]
            y_out = np.log(out[tgt]) if ylog else out[tgt]
            b = ols(ins[FEATS].values, y_in.values)
            p_out = pred(b, out[FEATS].values)
            print(f"  {tgt}: holdout R2 {r2(y_out.values, p_out):+.3f}, correlation "
                  f"{np.corrcoef(y_out.values, p_out)[0, 1]:+.3f}")
            coefs = ", ".join(f"{f} {c:+.3f}" for f, c in zip(FEATS, b[1:]))
            print(f"    weights: {coefs}")
            o = out.assign(p=p_out)
            o["band"] = pd.qcut(o["p"], 3, labels=["low", "mid", "high"])
            g = o.groupby("band", observed=True)[tgt].agg(["mean", "count"]).round(2)
            print(f"    holdout by predicted third: {g['mean'].to_dict()}")
        print("  Event and expiry days (swing vs VIX-implied, trend score), 2016-23 | 2024-26:")
        for label, mask in (("no event, not expiry", lambda d: (d["event"] == 0) & (d["expiry"] == 0)),
                            ("RBI", lambda d: d["event_kinds"].str.contains("rbi")),
                            ("US Fed (next session)", lambda d: d["event_kinds"].str.contains("fomc")),
                            ("US CPI (next session)", lambda d: d["event_kinds"].str.contains("us_cpi")),
                            ("Budget", lambda d: d["event_kinds"].str.contains("budget")),
                            ("Election results", lambda d: d["event_kinds"].str.contains("election")),
                            ("Expiry day", lambda d: d["expiry"] == 1),
                            ("Gap over 1%", lambda d: d["gap"].abs() >= 1),
                            ("NR7 yesterday", lambda d: d["nr7"] == 1)):
            parts = []
            for d in (ins, out):
                m = d[mask(d)]
                parts.append(f"{len(m):4d} days swing {m['swing'].mean():.2f} trend {m['trend'].mean():.2f}"
                             if len(m) else "   0 days")
            print(f"    {label:22} {parts[0]} | {parts[1]}")


if __name__ == "__main__":
    main()
