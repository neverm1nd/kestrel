"""
Backtest of futures OI buildup patterns, with and without exceptional futures volume.

    python scripts\\run_oi_backtest.py               development run (everything except the holdout)
    python scripts\\run_oi_backtest.py --holdout     final check on the last 24 months; run once

Needs: python scripts\\fetch_nse_fo.py (futures OI history and membership), and
       python scripts\\run_level_scan.py --with-past-members (price history, including stocks that left F&O).
Writes data\\backtest\\oi_<timestamp>\\. It measures what happened after each pattern compared with matched
days; it does not simulate trades.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from levels import data as ld  # noqa: E402
from levels import nse_fo, stats  # noqa: E402
from levels import oi_backtest as ob  # noqa: E402
from levels.core import Params  # noqa: E402
from levels.universe import load_items, membership_mask, universe_symbols  # noqa: E402

HOLDOUT_DAYS = 730
EMBARGO_DAYS = 90
MARKER = ROOT / "data" / "backtest" / "OI_HOLDOUT_USED.txt"
LABEL_TEXT = {"long_buildup": "Long buildup", "short_buildup": "Short buildup",
              "short_covering": "Short covering", "long_unwinding": "Long unwinding"}


def _md(df: pd.DataFrame, cols: list, nd: int = 3) -> str:
    if df.empty:
        return "_No rows._\n"
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df[cols].iterrows():
        out.append("| " + " | ".join(f"{r[c]:.{nd}f}" if isinstance(r[c], float) and math.isfinite(r[c])
                                     else ("" if isinstance(r[c], float) else str(r[c])) for c in cols) + " |")
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="OI buildup backtest")
    ap.add_argument("--start", default="2016-03-01")
    ap.add_argument("--jobs", type=int, default=max(1, min(6, (os.cpu_count() or 2) - 1)))
    ap.add_argument("--holdout", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--bootstrap", type=int, default=1000)
    ap.add_argument("--baselines-per-event", type=int, default=3)
    args = ap.parse_args()

    fut = nse_fo.load_futures()
    if fut is None:
        print("No futures data. Run: python scripts\\fetch_nse_fo.py")
        return 1
    items, info, skipped = load_items(include_past=True)
    _, past = universe_symbols(include_past=True)
    groups = {key: g for key, g in fut.groupby(["symbol", "kind"])}
    with_fo = []
    for sym, kind, daily in items:
        g = groups.get((sym, "STK" if kind == "stock" else "IDX"))
        if g is not None and len(g) > ob.TURN_LOOKBACK + 5:
            with_fo.append((sym, kind, daily, g))
    nifty, vix = ld.index_daily("NIFTY"), ld.vix_daily()
    if nifty is None or not with_fo:
        print("Missing price history. Run: python scripts\\run_level_scan.py --with-past-members")
        return 1
    last = min(nifty.index[-1], fut["date"].max())
    first = fut["date"].min()
    holdout_start = last - pd.Timedelta(days=HOLDOUT_DAYS)
    if args.holdout:
        if MARKER.exists() and not args.force:
            print(f"The OI holdout was already used ({MARKER.read_text().strip()}). Use --force only if you accept "
                  "that it is no longer a clean test.")
            return 1
        start, end, mode = holdout_start, None, "HOLDOUT (final check)"
    else:
        start, end, mode = pd.Timestamp(args.start), holdout_start - pd.Timedelta(days=EMBARGO_DAYS), "development"
    if first > (end or last) - pd.Timedelta(days=60):
        print(f"Futures data covers only {first.date()} to {fut['date'].max().date()}, which leaves nothing to test "
              f"before {(end or last).date()}. Run scripts\\fetch_nse_fo.py without --start for the full history.")
        return 1
    if first > start:
        print(f"Note: futures data starts {first.date()}, so the test begins there.")
    fo_syms = set(fut.loc[fut["kind"] == "STK", "symbol"])
    no_price = sorted(s for s in fo_syms if s not in {x[0] for x in with_fo})
    print(f"{mode}: {len(with_fo)} instruments with futures data, events {start.date()} to {(end or last).date()}, "
          f"jobs: {args.jobs}")

    ev, bs, errors = ob.run_oi_backtest(with_fo, Params(), start, end, nifty, vix, args.baselines_per_event, args.jobs)
    members = ld.load_membership()
    if len(bs):
        bs = bs[membership_mask(bs, members)]
    if errors:
        print(f"{len(errors)} instruments failed: " + "; ".join(f"{k}: {v}" for k, v in list(errors.items())[:10]))
    if ev.empty:
        print("No events produced.")
        return 1
    summary = stats.summarize(ev, bs, B=args.bootstrap)
    vol = ob.volume_effect(ev, B=args.bootstrap)
    yearly, regime = stats.by_year(ev, bs), stats.by_regime(ev, bs)
    wf = stats.walk_forward({"base": (ev, bs)}, embargo_days=EMBARGO_DAYS) if not args.holdout else pd.DataFrame()

    out = ROOT / "data" / "backtest" / f"oi_{datetime.now():%Y%m%d_%H%M}"
    out.mkdir(parents=True, exist_ok=True)
    for name, df in (("events", ev), ("baselines", bs), ("summary", summary), ("volume_effect", vol),
                     ("by_year", yearly), ("by_regime", regime), ("walkforward", wf)):
        if len(df):
            df.to_csv(out / f"{name}.csv", index=False)

    h20 = summary[summary["horizon"] == 20].sort_values("q")
    lines = [
        f"# OI buildup backtest ({mode})", "",
        f"- Run: {datetime.now():%Y-%m-%d %H:%M}",
        f"- Events from {start.date()} to {(end or last).date()}; data ends {last.date()}",
        f"- Holdout: last {HOLDOUT_DAYS} days from {holdout_start.date()}"
        + (" (this run)" if args.holdout else f", excluded with a {EMBARGO_DAYS}-day embargo"),
        f"- Instruments: {len(with_fo)}; events: {len(ev)}; baseline days: {len(bs)}",
        f"- Survivorship: {len([s for s in past if s in {x[0] for x in with_fo}])} stocks that later left F&O are "
        f"included. {len(no_price)} symbols in the F&O files had no price history (renamed or delisted), "
        "so a little survivorship bias remains.",
        f"- Rules: OI change at least {ob.OI_MOVE:.0%}, price move at least {ob.PRICE_ATR} ATR, big volume = futures "
        f"turnover at least {ob.TURN_HIGH}x its {ob.TURN_LOOKBACK}-day median; expiry days and rolls skipped.",
        f"- Errors: {len(errors)}" + (" — " + "; ".join(f"{k}: {v}" for k, v in list(errors.items())[:10]) if errors else ""),
        "", "## How to read this", "",
        "- Moves are in ATRs over 20 days, relative to NIFTY for stocks, signed so positive means the direction "
        "the usual reading expects (up for long buildup and short covering, down for short buildup and long unwinding).",
        "- `diff` is the pattern minus matched baseline days; `q` is corrected for every combination tested. "
        "Treat q above 0.1 as noise.",
        "- The volume table answers the main question: does exceptional futures volume make a pattern more reliable?",
        "", "## 20-day results, sorted by q", "",
        _md(h20, ["label", "n_events", "n_instruments", "mean_event", "mean_baseline", "diff", "ci_lo", "ci_hi", "q",
                  "hit_event", "hit_baseline"]),
        "## Does exceptional volume add anything? (big volume minus ordinary volume)", "",
        _md(vol, ["pattern", "horizon", "n_bigvol", "n_ordvol", "mean_bigvol", "mean_ordvol", "diff", "ci_lo", "ci_hi", "q"]),
    ]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    if args.holdout:
        MARKER.parent.mkdir(parents=True, exist_ok=True)
        MARKER.write_text(f"holdout run on {datetime.now():%Y-%m-%d %H:%M}, results in {out}")
    print(f"Done. Report: {out / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
