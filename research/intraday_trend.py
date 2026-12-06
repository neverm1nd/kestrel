"""Can "trend so far today" (measured during the session) predict the REST of the day?
Used to decide whether pyramid adds should also require a trending day.

For each day and checkpoint (11:00, 12:00, 13:00), from 9:15 to the checkpoint:
  dir        sign of the move since the open (the side a pyramid would be adding to)
  er         efficiency: |net move| / sum of |minute moves|  (1 = straight line, 0 = back and forth)
  orb        opening range 9:15-9:45: price at the checkpoint beyond it on the move's side ("held"),
             back inside, or beyond on the other side
  twap_side  share of minutes since 9:45 on the move's side of the running average price (index bars have
             no volume, so time-weighted instead of VWAP)
Target: rest-of-day return from the checkpoint to 15:15 in the move's direction (positive = the move went on).
Thresholds come from 2016-2021 only (terciles); results are judged on 2022 onwards.
Also tested: first-30-minute direction vs the last 30 minutes (Gao, Han, Li, Zhou 2018, US ETFs).

  python research/intraday_trend.py [--keys NIFTY BANKNIFTY SENSEX]
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from levels import intraday  # noqa: E402

CHECKPOINTS = ("11:00", "12:00", "13:00")
SPLIT = "2022-01-01"
OUT = ROOT / "data" / "backtest" / "intraday_trend.csv"


def day_rows(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for d, g in df.groupby(df.index.date):
        g = g.between_time("09:15", "15:29")
        if len(g) < 300:
            continue                                   # half days, gaps
        c = g["close"]
        o = float(g["open"].iloc[0])
        orh, orl = g.between_time("09:15", "09:44")["high"].max(), g.between_time("09:15", "09:44")["low"].min()
        try:
            c945, c1500, c1515, c1529 = (float(c.asof(pd.Timestamp(f"{d} {t}"))) for t in ("09:44", "15:00", "15:15", "15:29"))
        except Exception:
            continue
        base = {"day": pd.Timestamp(d), "first30": c945 / o - 1, "last30": c1529 / c1500 - 1}
        for cp in CHECKPOINTS:
            seg = c[:pd.Timestamp(f"{d} {cp}")]
            if len(seg) < 60:
                continue
            x = float(seg.iloc[-1])
            move = x / o - 1
            sgn = 1 if move > 0 else -1
            path = float(np.abs(np.diff(np.r_[o, seg.to_numpy()])).sum())
            er = abs(x - o) / path if path else 0.0
            if sgn > 0:
                orb = "held" if x > orh else ("other side" if x < orl else "inside")
            else:
                orb = "held" if x < orl else ("other side" if x > orh else "inside")
            after = seg.between_time("09:45", "23:59")
            run = after.expanding().mean()
            tw = float(((after - run) * sgn > 0).mean()) if len(after) else 0.5
            rows.append({**base, "cp": cp, "move": move, "dir": sgn, "er": er, "orb": orb, "twap_side": tw,
                         "fwd": (c1515 / x - 1) * sgn})
    return pd.DataFrame(rows)


def stat(x: pd.Series) -> dict:
    x = x.dropna()
    n = len(x)
    if n < 2:
        return {"n": n, "mean_bp": None, "t": None, "went_on_pct": None}
    m, sd = x.mean(), x.std(ddof=1)
    return {"n": n, "mean_bp": round(m * 1e4, 2), "t": round(m / (sd / math.sqrt(n)), 2) if sd else None,
            "went_on_pct": round(100 * (x > 0).mean(), 1)}


def analyse(key: str) -> list[dict]:
    df = intraday.load(key)
    if df is None or df.empty:
        print(f"{key}: no minute data")
        return []
    d = day_rows(df)
    out = []
    for cp, g in d.groupby("cp"):
        ins, hold = g[g["day"] < SPLIT], g[g["day"] >= SPLIT]
        rows = [("all days (momentum baseline)", ins["fwd"], hold["fwd"])]
        for feat in ("er", "twap_side", "move"):
            v = ins[feat].abs() if feat == "move" else ins[feat]
            lo, hi = v.quantile([1 / 3, 2 / 3])
            f = (lambda s, feat=feat: s[feat].abs()) if feat == "move" else (lambda s, feat=feat: s[feat])
            rows.append((f"{feat} top third (>{hi:.3g})", ins["fwd"][f(ins) > hi], hold["fwd"][f(hold) > hi]))
            rows.append((f"{feat} bottom third (<{lo:.3g})", ins["fwd"][f(ins) < lo], hold["fwd"][f(hold) < lo]))
        for state in ("held", "inside", "other side"):
            rows.append((f"opening range {state}", ins["fwd"][ins["orb"] == state], hold["fwd"][hold["orb"] == state]))
        for name, a, b in rows:
            out.append({"index": key, "checkpoint": cp, "condition": name,
                        **{f"in_{k}": v for k, v in stat(a).items()}, **{f"hold_{k}": v for k, v in stat(b).items()}})
    first = d.drop_duplicates("day")
    f = first["last30"] * np.sign(first["first30"])
    for name, sel in (("2016-2021", first["day"] < SPLIT), ("2022+", first["day"] >= SPLIT)):
        s = stat(f[sel])
        out.append({"index": key, "checkpoint": "15:00", "condition": f"last 30 min in the first 30 min's direction ({name})",
                    **{f"hold_{k}": v for k, v in s.items()}})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keys", nargs="+", default=["NIFTY", "BANKNIFTY", "SENSEX"])
    a = ap.parse_args()
    res = [r for k in a.keys for r in analyse(k)]
    if not res:
        return 1
    t = pd.DataFrame(res)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    t.to_csv(OUT, index=False)
    pd.set_option("display.width", 220, "display.max_rows", 300, "display.max_colwidth", 60)
    print(t.to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
