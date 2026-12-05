"""
Backtest of the level scanner's labels, from cached candles (run run_level_scan.py first).

    python scripts\\run_level_backtest.py                 walk-forward on everything except the holdout
    python scripts\\run_level_backtest.py --grid          also compare a second zone-width rule set
    python scripts\\run_level_backtest.py --holdout       the final check on the last 24 months; run once

Writes data\\backtest\\levels_<timestamp>\\ with report.md, summary.csv, by_year.csv, by_regime.csv,
walkforward.csv, events.csv and baselines.csv. It measures whether labels were followed by
different price behaviour than matched days without them. It does not simulate trades.
"""
from __future__ import annotations

import argparse
import math
import os
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from levels import data as ld  # noqa: E402
from levels import stats  # noqa: E402
from levels.backtest import run_backtest  # noqa: E402
from levels.core import Params  # noqa: E402
from levels.universe import load_items, membership_coverage, membership_mask, universe_symbols  # noqa: E402

HOLDOUT_DAYS = 730
EMBARGO_DAYS = 90
MARKER = ROOT / "data" / "backtest" / "HOLDOUT_USED.txt"
RULE_SETS = {
    "base": Params(),
    "pad35": Params(zone_pad_atr=0.35, cluster_span_atr=0.3),  # same 1-ATR maximum width, wider padding
}


def _membership_filter(df: pd.DataFrame, members: pd.DataFrame | None) -> pd.DataFrame:
    return df[membership_mask(df, members)] if len(df) else df


def _md_table(df: pd.DataFrame, cols: list, nd: int = 3) -> str:
    if df.empty:
        return "_No rows._\n"
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df[cols].iterrows():
        cells = []
        for c in cols:
            v = r[c]
            cells.append(f"{v:.{nd}f}" if isinstance(v, float) and math.isfinite(v) else ("" if isinstance(v, float) else str(v)))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Level scanner backtest")
    ap.add_argument("--start", default="2016-01-01")
    ap.add_argument("--jobs", type=int, default=max(1, min(6, (os.cpu_count() or 2) - 1)))
    ap.add_argument("--grid", action="store_true", help="also test the alternative zone-width rule set")
    ap.add_argument("--holdout", action="store_true", help="final run on the last 24 months")
    ap.add_argument("--force", action="store_true", help="allow a second holdout run")
    ap.add_argument("--bootstrap", type=int, default=1000)
    ap.add_argument("--baselines-per-event", type=int, default=3)
    ap.add_argument("--cost-pct", type=float, default=0.2, help="round-trip cost for the reality check, in %%")
    args = ap.parse_args()

    items, info, skipped = load_items(include_past=True)
    _, past = universe_symbols(include_past=True)
    nifty, vix = ld.index_daily("NIFTY"), ld.vix_daily()
    if nifty is None or not items:
        print("No cached candles. Run scripts\\run_level_scan.py first.")
        return 1
    last = nifty.index[-1]
    holdout_start = last - pd.Timedelta(days=HOLDOUT_DAYS)
    if args.holdout:
        if MARKER.exists() and not args.force:
            print(f"The holdout was already used ({MARKER.read_text().strip()}). Re-running it turns it into "
                  "training data. Use --force only if you accept that.")
            return 1
        start, end, mode = holdout_start, None, "HOLDOUT (final check)"
    else:
        start, end, mode = pd.Timestamp(args.start), holdout_start - pd.Timedelta(days=EMBARGO_DAYS), "development"
    members = ld.load_membership()
    sets = {k: v for k, v in RULE_SETS.items() if args.grid or k == "base"}
    print(f"{mode}: {len(items)} instruments, events {start.date()} to {(end or last).date()}, "
          f"rule sets: {', '.join(sets)}, jobs: {args.jobs}")

    results, errors = {}, {}
    for name, params in sets.items():
        print(f"Running rule set '{name}'...")
        ev, bs, err = run_backtest(items, params, start, end, nifty, vix, args.baselines_per_event, args.jobs)
        errors.update(err)
        results[name] = (_membership_filter(ev, members), _membership_filter(bs, members))

    ev, bs = results["base"]
    if ev.empty:
        print("No events produced.")
        return 1
    summary = stats.summarize(ev, bs, B=args.bootstrap, cost_pct=args.cost_pct)
    yearly, regime = stats.by_year(ev, bs), stats.by_regime(ev, bs)
    wf = stats.walk_forward(results, embargo_days=EMBARGO_DAYS) if not args.holdout else pd.DataFrame()

    out = ROOT / "data" / "backtest" / f"levels_{datetime.now():%Y%m%d_%H%M}"
    out.mkdir(parents=True, exist_ok=True)
    ev.to_csv(out / "events.csv", index=False)
    bs.to_csv(out / "baselines.csv", index=False)
    summary.to_csv(out / "summary.csv", index=False)
    yearly.to_csv(out / "by_year.csv", index=False)
    regime.to_csv(out / "by_regime.csv", index=False)
    if not wf.empty:
        wf.to_csv(out / "walkforward.csv", index=False)

    h20 = summary[summary["horizon"] == 20].sort_values("q")
    suspects = {s: v["corp_suspects"] for s, v in info.items() if v.get("corp_suspects")}
    past_missing = sum(1 for s in past if s in skipped)
    cov = membership_coverage(members)
    partial = cov is not None and cov > start
    if partial:
        print(f"Note: F&O membership data only starts {cov.date()}; dates before that are not filtered. "
              "Run scripts\\fetch_nse_fo.py without --start for the full history.")
    surv = (f"Point-in-time F&O membership applied: {len(past) - past_missing} stocks that left F&O since 2016 are "
            f"included; {past_missing} could not be (renamed or delisted, no Kite history), so a little "
            "survivorship bias remains."
            + (f" WARNING: membership data only starts {cov.date()}, so earlier dates are unfiltered and still "
               "carry survivorship bias." if partial else "") if members is not None else
            "WARNING: survivorship bias. Today's F&O list was used for the whole period, so results are an "
            "optimistic upper bound. Add data\\fno_membership.csv (symbol,from,to) to fix this.")
    lines = [
        f"# Level scanner backtest ({mode})", "",
        f"- Run: {datetime.now():%Y-%m-%d %H:%M}",
        f"- Events from {start.date()} to {(end or last).date()}; data ends {last.date()}",
        f"- Holdout: last {HOLDOUT_DAYS} days from {holdout_start.date()}"
        + (" (this run)" if args.holdout else f", excluded with a {EMBARGO_DAYS}-day embargo"),
        f"- Instruments: {len(items)} ({len(skipped)} skipped); events: {len(ev)}; baseline days: {len(bs)}",
        f"- {surv}",
        f"- Stocks with unexplained jumps (history before the jump dropped): {len(suspects)}",
        f"- Errors: {len(errors)}" + (" — " + "; ".join(f"{k}: {v}" for k, v in list(errors.items())[:10]) if errors else ""),
        "", "## How to read this", "",
        "- `mean_event` and `mean_baseline`: average 20-day move in ATRs, relative to NIFTY for stocks, signed so "
        "that positive means the direction the label's hypothesis expects (up for support and breaks up, down for "
        "resistance and breaks down; size of move for high relative volume).",
        "- `diff`: event minus baseline, with a date-block bootstrap 95% interval (`ci_lo`, `ci_hi`).",
        "- `q`: p-value corrected for all the label, timeframe and horizon combinations tested. Treat q above 0.1 as noise.",
        "- `hit`: share reaching +1 ATR before -1 ATR in the expected direction within 20 days (baseline about 0.5).",
        "- `hold`: share where price did not close back through the zone within 10 days.",
        "- `exceeds_cost`: whether the average raw move beats the assumed round-trip cost "
        f"({args.cost_pct}%). A small effect below costs has no practical use.",
        "- A label is only interesting if it beats its baseline with low q, holds up in most years (by_year.csv) "
        "and in the walk-forward test years (walkforward.csv), and beats the 52-week high/low labels.",
        "", "## 20-day results, sorted by q", "",
        _md_table(h20, ["label", "tf", "n_events", "mean_event", "mean_baseline", "diff", "ci_lo", "ci_hi", "q",
                        "hit_event", "hit_baseline", "hold_event", "hold_baseline"]),
        "## Rule settings", "", "```", *[f"{k}: {v}" for k, v in asdict(sets['base']).items()], "```",
    ]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    if args.holdout:
        MARKER.parent.mkdir(parents=True, exist_ok=True)
        MARKER.write_text(f"holdout run on {datetime.now():%Y-%m-%d %H:%M}, results in {out}")
    print(f"Done. Report: {out / 'report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
