"""
Builds data/fno_stocks.csv: the stocks that have futures listed on NFO.

Run from the project folder:  python scripts\\build_fno_list.py
Uses today's saved Kite login. Read-only: it downloads the instrument list and places no orders.
Refresh every few weeks, because NSE changes the F&O list from time to time.
"""
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from kite.auth import KiteAuth  # noqa: E402

# Index futures share the NFO list. Leave them out so only stocks remain.
INDEX_NAMES = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTY NEXT 50", "NIFTYNXT50"}


def main() -> int:
    auth = KiteAuth()
    if not auth.is_authenticated:
        print("Not logged in to Kite today. Log in from the dashboard first.")
        return 1
    kite = auth.get_kite()
    names = set()
    for row in kite.instruments("NFO"):
        if row.get("instrument_type") == "FUT":
            name = (row.get("name") or "").strip()
            if name and name not in INDEX_NAMES and not name.startswith("NIFTY"):
                names.add(name)
    out = ROOT / "data" / "fno_stocks.csv"
    with open(out, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["symbol"])
        for name in sorted(names):
            writer.writerow([name])
    print(f"Wrote {len(names)} stocks with futures to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
