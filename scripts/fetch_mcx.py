"""
Download daily candles for MCX commodity futures from Kite into data/ohlc/MCX_<NAME>.csv:

    python scripts\\fetch_mcx.py                 GOLDM, SILVERM, CRUDEOILM
    python scripts\\fetch_mcx.py --names GOLDM   just one

MCX commodities have no spot series on Kite, so the price history is the continuous front-month
future (Kite's continuous=True), the same way the index futures volume is fetched. Expect small gaps
at each contract roll. Read-only: it downloads candles and never places orders.

Needs a Kite login for the day (log in from the dashboard first). Stays out of the level scanner:
levels/universe.py only reads the NSE and index files, so these files do not change scanner output.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from levels import data as ld  # noqa: E402

DEFAULT_NAMES = ["GOLDM", "SILVERM", "CRUDEOILM"]
EXCHANGE = "MCX"


def front_future(kh: ld.KiteHistory, name: str):
    """Front-month MCX future for a commodity. Matches on the instrument name, then on the tradingsymbol."""
    from datetime import date
    today = date.today()
    rows = [r for r in kh._instruments(EXCHANGE)
            if r.get("instrument_type") == "FUT" and r.get("expiry") and r["expiry"] >= today
            and (r.get("name") == name or str(r.get("tradingsymbol", "")).startswith(name))]
    if not rows:
        return None
    best = min(rows, key=lambda r: r["expiry"])
    print(f"  {name}: front future {best['tradingsymbol']} expiry {best['expiry']}")
    return best["instrument_token"]


def main() -> int:
    ap = argparse.ArgumentParser(description="MCX commodity futures daily candles")
    ap.add_argument("--names", nargs="+", default=DEFAULT_NAMES)
    args = ap.parse_args()

    from kite.auth import KiteAuth
    auth = KiteAuth()
    if not auth.is_authenticated:
        print("Not logged in to Kite today. Log in from the dashboard first.")
        return 1

    kh = ld.KiteHistory(auth.get_kite())
    failed = 0
    for name in args.names:
        try:
            token = front_future(kh, name)
            if token is None:
                print(f"  {name}: no MCX future found on Kite (check the name)")
                failed += 1
                continue
            status = kh.update(f"MCX_{name}", token, continuous=True)
            print(f"  {name}: {status}")
            failed += status != "ok"
        except Exception as e:
            print(f"  {name}: failed ({type(e).__name__}: {e})")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
