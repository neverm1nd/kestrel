"""
Download minute candles for the indices from Kite into data/intraday/ (for the intraday research):

    python scripts/fetch_minute.py                    NIFTY, BANKNIFTY, SENSEX, FINNIFTY, INDIA VIX
    python scripts/fetch_minute.py --keys NIFTY       just one
    python scripts/fetch_minute.py --start 2020-01-01

Needs today's Kite login. Read-only: downloads candles, never places orders. The first run takes a few
minutes per index (about 60 requests for 10 years); later runs fetch only new days.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from levels import data as ld, intraday  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Index minute candles from Kite")
    ap.add_argument("--keys", nargs="+", default=list(intraday.INDICES))
    ap.add_argument("--start", default="2016-01-01")
    args = ap.parse_args()
    from kite.auth import KiteAuth
    auth = KiteAuth()
    if not auth.is_authenticated:
        print("Not logged in to Kite today. Log in first (Telegram button or dashboard).")
        return 1
    kh = ld.KiteHistory(auth.get_kite())
    failed = 0
    for key in args.keys:
        exch, ts = intraday.INDICES[key]
        token = kh.index_token(exch, ts)
        if token is None:
            print(f"  {key}: no instrument token for {exch}:{ts}")
            failed += 1
            continue
        try:
            print(f"  {key}: {intraday.update(kh.kite, key, token, date.fromisoformat(args.start))}")
        except Exception as e:
            print(f"  {key}: failed: {e}")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
