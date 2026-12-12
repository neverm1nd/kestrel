"""
Download NSE F&O bhavcopies (daily, 2016 onwards) and build the F&O membership list.

    python scripts\\fetch_nse_fo.py                 everything from 2016-01-01 to today
    python scripts\\fetch_nse_fo.py --start 2024-01-01

The first run fetches about 2,700 days and can take an hour or more. Progress is saved after each day:
stop it any time and run the same command to continue. It stores futures summaries
(data\\nse_fo\\fut_YYYY.csv) and near-the-money index options (data\\nse_fo\\opt_YYYY.csv.gz), tracked
separately: days whose futures are already stored are fetched again only for their options.
Stock options are kept per strike too (data\\nse_fo\\stkopt_YYYY.csv.gz), from the same download:
--what strikes fills only those, --what all fills futures, index options and stock options together.
At the end it writes data\\fno_membership.csv.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from levels import nse_fo  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="NSE F&O bhavcopy downloader")
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--end", default=date.today().isoformat())
    ap.add_argument("--sleep", type=float, default=0.4, help="seconds between requests")
    ap.add_argument("--membership-only", action="store_true", help="rebuild the membership list from stored data")
    ap.add_argument("--what", choices=["both", "futures", "options", "strikes", "all"], default="both",
                    help="both: futures and index options; all: also stock options per strike")
    args = ap.parse_args()
    if not args.membership_only:
        want = {"both": ("fut", "opt"), "futures": ("fut",), "options": ("opt",), "strikes": ("stk",),
                "all": ("fut", "opt", "stk")}[args.what]
        counts = nse_fo.fetch_range(date.fromisoformat(args.start), date.fromisoformat(args.end), args.sleep,
                                    want=want)
        print(f"Fetched: {counts.get('ok', 0)} trading days, {counts.get('holiday', 0)} holidays, "
              f"{counts.get('error', 0)} errors.")
        if counts.get("error"):
            print("Days with errors will be retried next time you run this command.")
    n = nse_fo.build_membership()
    print(f"Membership: {n} periods written to {nse_fo.MEMBERSHIP_FILE}" if n else
          "No futures data stored yet, so no membership list was written.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
