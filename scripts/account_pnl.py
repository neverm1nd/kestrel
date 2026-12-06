"""Whole-account P&L ledger (core/account_pnl.py).

  account_pnl.py show [FROM [TO]]       days, sources and totals
  account_pnl.py set DAY AMOUNT [NOTE]  enter a day's net P&L yourself (after charges), e.g. set 2026-12-04 -12500
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import account_pnl  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[0] == "set":
        ok = account_pnl.put(argv[1], {"net": float(argv[2]), "source": "manual",
                                       "note": " ".join(argv[3:])})
        print("stored" if ok else "not stored: a contract note already has this day")
        return 0
    if argv and argv[0] == "show":
        lo = argv[1] if len(argv) > 1 else "0000"
        hi = argv[2] if len(argv) > 2 else "9999"
        rows = {d: r for d, r in account_pnl.load().items() if lo <= d <= hi}
        for d, r in rows.items():
            print(f"{d}  ₹{r['net']:>+12,.0f}  {r['source']}" + (f"  (charges ₹{r['charges']:,.0f})" if r.get("charges") else ""))
        print(f"total ₹{sum(r['net'] for r in rows.values()):+,.0f} over {len(rows)} day(s)")
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
