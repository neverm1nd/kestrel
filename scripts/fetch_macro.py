"""
Download market context for the probability model:

    python scripts\\fetch_macro.py

- global index history (S&P 500, Nasdaq, Nikkei, Hang Seng): a few seconds, refreshed in full each time
- NSE participant-wise OI (FII/DII/Pro/Client positions) daily since 2016: the first run takes 20-40
  minutes; later runs fetch only new days. Stop and re-run any time.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from levels import macro  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Global indices and NSE participant OI")
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--skip-global", action="store_true")
    ap.add_argument("--skip-participant", action="store_true")
    args = ap.parse_args()
    if not args.skip_global:
        print("Global indices:")
        macro.fetch_global()
    if not args.skip_participant:
        c = macro.fetch_participant(date.fromisoformat(args.start), date.today())
        print(f"Participant OI: {c.get('ok', 0)} days fetched, {c.get('holiday', 0)} holidays, {c.get('error', 0)} errors.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
