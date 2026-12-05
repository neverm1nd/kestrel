"""
Daily level scan. Run after market close, logged in to Kite from the dashboard:

    python scripts\\run_level_scan.py              fetch new candles, then scan
    python scripts\\run_level_scan.py --offline    scan from the cache only (no Kite login)

Writes data\\level_scan_YYYY-MM-DD.csv: one row per instrument with zones, distances, touches,
breaks, retests and volume context. Descriptive only: no buy or sell labels.
Rules: docs\\levels_rules.md. Read-only: it never places orders.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from levels import data as ld  # noqa: E402
from levels.core import Instrument, Params, scan_at  # noqa: E402
from levels.universe import load_items  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Descriptive support/resistance scan")
    ap.add_argument("--offline", action="store_true", help="use cached candles only")
    ap.add_argument("--refresh", action="store_true", help="re-download full history")
    ap.add_argument("--years", type=int, default=10)
    ap.add_argument("--asof", help="scan as of this date (YYYY-MM-DD) instead of the latest day")
    ap.add_argument("--with-past-members", action="store_true",
                    help="also fetch history for stocks that left F&O since 2016 (for the backtests)")
    args = ap.parse_args()

    fetch_problems = {}
    if not args.offline:
        from kite.auth import KiteAuth
        auth = KiteAuth()
        if not auth.is_authenticated:
            print("Not logged in to Kite today. Log in from the dashboard, or run with --offline.")
            return 1
        from levels.universe import universe_symbols
        symbols, past = universe_symbols(include_past=args.with_past_members)
        if args.with_past_members:
            print(f"Including {len(past)} stocks that were in F&O at some point since 2016.")
        print(f"Updating candles for {len(symbols)} stocks, {len(ld.INDICES)} indices and India VIX...")
        status = ld.KiteHistory(auth.get_kite(), years=args.years).update_all(symbols, refresh=args.refresh)
        fetch_problems = {k: v for k, v in status.items() if v != "ok"}

    items, info, skipped = load_items()
    params, rows = Params(), []
    for symbol, kind, daily in items:
        try:
            row = scan_at(Instrument(symbol, daily, params, kind, asof=args.asof), args.asof)
            row.update(info.get(symbol, {"corp_suspects": "", "history_from": ""}))
            rows.append(row)
        except Exception as e:
            skipped[symbol] = f"scan failed: {type(e).__name__}: {e}"
    if not rows:
        print("Nothing scanned. Run without --offline first to fetch candles.")
        return 1
    df = pd.DataFrame(rows)
    asof = df["asof"].dropna().max()
    out = ROOT / "data" / f"level_scan_{asof}.csv"
    df.to_csv(out, index=False)

    print(f"Scanned {len(df)} instruments as of {asof}. Saved {out}")
    for tf in ("D", "W", "M"):
        print(f"  {tf}: near support {int(df[f'{tf}_near_support'].sum())}, "
              f"near resistance {int(df[f'{tf}_near_resistance'].sum())}")
    suspects = df[df.get("corp_suspects", "").astype(str).str.len() > 0] if "corp_suspects" in df else df.iloc[0:0]
    if len(suspects):
        print(f"  {len(suspects)} stocks have unexplained jumps (possible splits or bonuses); "
              "history before the jump was dropped. Check them and record them in data\\corporate_actions.csv:")
        print("   " + ", ".join(f"{r.symbol} ({r.corp_suspects})" for r in suspects.itertuples()))
    if skipped:
        print(f"  Skipped {len(skipped)}: " + "; ".join(f"{k}: {v}" for k, v in list(skipped.items())[:15]))
    if fetch_problems:
        print(f"  Fetch problems for {len(fetch_problems)}: " +
              "; ".join(f"{k}: {v}" for k, v in list(fetch_problems.items())[:15]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
