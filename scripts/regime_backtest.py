"""
Check whether the expiry regime rules pick structures whose short strikes survive more often.

Run on your machine, where your Kite login lives:
    python scripts/regime_backtest.py            (uses NIFTY 50, about 3 years of daily bars)

What it measures
  For each past day, the regime is chosen from bars up to the previous close and today's open,
  exactly as the live engine does. FII flow is not replayed, so the FII veto is not tested here.
  Survival = the short strikes were not breached intraday, using a 0.5% buffer from the open.
  Survival is a proxy. It ignores premium, fills, costs and expiry-day behaviour, and it uses
  all trading days, not just expiries. It can show whether regime selection helps, not whether
  a trade makes money.

Read the output this way
  If a regime's survival is not clearly above the all-days baseline for the same structure,
  the regime rule adds nothing on this data.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402
from kiteconnect import KiteConnect  # noqa: E402

from scanner import expiry_regime as rg  # noqa: E402

NIFTY_TOKEN = 256265
BUFFER_PCT = 0.5


def load_kite() -> KiteConnect:
    load_dotenv(ROOT / ".env")
    api_key = os.environ["KITE_API_KEY"]
    token = json.loads((ROOT / "data" / "kite_token.json").read_text())["access_token"]
    kite = KiteConnect(api_key=api_key)
    kite.set_access_token(token)
    return kite


def main() -> None:
    kite = load_kite()
    end = datetime.now()
    raw = kite.historical_data(NIFTY_TOKEN, end - timedelta(days=3 * 365), end, "day")
    bars = []
    for r in raw:
        d = r["date"]
        bars.append({"date": d.date() if isinstance(d, datetime) else d,
                     "open": r["open"], "high": r["high"], "low": r["low"], "close": r["close"]})
    print(f"Bars: {len(bars)} from {bars[0]['date']} to {bars[-1]['date']}")

    by_regime: dict[str, list[bool]] = {}
    structures = ["bear_call", "bull_put", "iron_condor"]
    all_days = {s: [] for s in structures}
    no_trade = 0

    for i in range(40, len(bars)):
        hist = [{k: b[k] for k in ("open", "high", "low", "close")} for b in bars[:i]][-40:]
        today = bars[i]
        for s in structures:
            all_days[s].append(rg.survived(s, today, today["open"], BUFFER_PCT))
        r = rg.classify(hist, today["open"], fii_5d=None)
        if r["strategy"] is None:
            no_trade += 1
            continue
        by_regime.setdefault(r["strategy"], []).append(
            rg.survived(r["strategy"], today, today["open"], BUFFER_PCT))

    print(f"\nDays evaluated: {len(bars) - 40}   no-trade (volatile/unknown): {no_trade}\n")
    print(f"{'Structure':<14}{'Days picked':>12}{'Survival in regime':>21}{'Survival, all days':>21}")
    for s in structures:
        picked = by_regime.get(s, [])
        in_regime = f"{100 * sum(picked) / len(picked):.1f}% (n={len(picked)})" if picked else "n/a"
        baseline = f"{100 * sum(all_days[s]) / len(all_days[s]):.1f}%"
        print(f"{s:<14}{len(picked):>12}{in_regime:>21}{baseline:>21}")


if __name__ == "__main__":
    main()
