"""
Who wrote or bought options on one stock, strike by strike, on a day compared with the day before.

    python scripts\\strike_oi.py MANKIND                 latest stored day against the day before it
    python scripts\\strike_oi.py MANKIND 2026-12-04      that day against the stored day before it
    python scripts\\strike_oi.py MANKIND 2026-12-04 --top 20

For each contract: the change in open interest and the change in its close. OI up with the premium up is
buying; OI up with the premium down is writing. Needs the per-strike data (fetch_nse_fo.py --what strikes).
Read it as a standard reading, not a fact: the bhavcopy has no buyer or seller flags, and spreads look alike.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from levels import nse_fo  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Strike-level option OI changes for one stock")
    ap.add_argument("symbol")
    ap.add_argument("day", nargs="?", help="YYYY-MM-DD; default: latest stored day")
    ap.add_argument("--top", type=int, default=12, help="contracts to show")
    args = ap.parse_args()
    sym = args.symbol.upper()
    df = nse_fo.load_options(sym, prefix="stkopt_")
    if df is None or df.empty:
        print(f"No per-strike data stored for {sym}. Run: python scripts\\fetch_nse_fo.py --what strikes --start YYYY-MM-DD")
        return 1
    days = sorted(df["date"].dt.date.unique())
    day = date.fromisoformat(args.day) if args.day else days[-1]
    earlier = [d for d in days if d < day]
    if day not in days or not earlier:
        print(f"{sym}: no stored day {day} with a day before it. Stored days: {days[0]} to {days[-1]}.")
        return 1
    prev = earlier[-1]
    m = nse_fo.strike_moves(sym, day, prev)
    und_now = float(m["underlying"].median())
    print(f"{sym}, {day} against {prev}. Underlying in the option file: {und_now:,.1f}")
    print("OI change is the contracts added or removed; premium is the day's close against the previous close.\n")
    show = m[m["read"] != "no change"].head(args.top)
    print(f"{'expiry':<11}{'type':<5}{'strike':>9}{'OI':>12}{'chg OI':>11}{'premium':>10}  read")
    for _, r in show.iterrows():
        print(f"{pd.Timestamp(r['expiry']):%Y-%m-%d}  {r['type']:<5}{r['strike']:>9,.0f}{r['oi']:>12,.0f}{r['chg_oi']:>+11,.0f}"
              f"{r['premium_chg_pct']:>+9.1f}%  {r['read']}")
    calls = m[m["type"] == "CE"]
    if not calls.empty:
        print(f"\nCalls, all strikes: OI change {calls['chg_oi'].sum():+,.0f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
