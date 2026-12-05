"""
Strike-crossing probabilities for NIFTY and SENSEX weekly options.

    python scripts\\run_prob_model.py             walk-forward test (everything except the last 24 months)
    python scripts\\run_prob_model.py --holdout   final check on the last 24 months; run once

Needs: index and India VIX candles (run_level_scan.py), NSE option files (fetch_nse_fo.py, for NIFTY
expiry dates) and market context (fetch_macro.py). Writes data\\prob_model\\run_<timestamp>\\ and
data\\prob_model\\latest.json, which Kestrel shows. Probabilities describe past behaviour, not certainties.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from levels import data as ld  # noqa: E402
from levels import macro, nse_fo  # noqa: E402
from levels import prob_model as pm  # noqa: E402

HOLDOUT_DAYS = 730
OUT = ROOT / "data" / "prob_model"
MARKER = OUT / "HOLDOUT_USED.txt"
ENTRY_TEXT = {"open": "expiry-day morning (enter at the open, outcome by that day's close)",
              "close": "day before expiry (enter at the close, outcome by the next day's close)"}


def nifty_expiries() -> set:
    out = set()
    for f in sorted(nse_fo.FO_DIR.glob("opt_*.csv.gz")):
        df = pd.read_csv(f, usecols=["symbol", "expiry"], compression="gzip")
        out |= set(pd.to_datetime(df.loc[df["symbol"] == "NIFTY", "expiry"]).unique())
    return out


def _f(x, nd=3):
    return "" if x is None or (isinstance(x, float) and not math.isfinite(x)) else f"{x:.{nd}f}"


def main() -> int:
    ap = argparse.ArgumentParser(description="Strike probability model")
    ap.add_argument("--holdout", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    vix = ld.vix_daily()
    glob = {n: macro.load_global(n) for n in macro.GLOBAL}
    fii = macro.load_participant("FII")
    expiries = nifty_expiries()
    missing = [n for n, g in glob.items() if g is None] + (["FII positions"] if fii is None else []) + \
              (["NIFTY expiry dates"] if not expiries else [])
    if vix is None:
        print("India VIX history missing. Run scripts\\run_level_scan.py first.")
        return 1
    if args.holdout and MARKER.exists() and not args.force:
        print(f"The holdout was already used ({MARKER.read_text().strip()}). Use --force only if you accept that.")
        return 1

    run = OUT / f"run_{datetime.now():%Y%m%d_%H%M}"
    run.mkdir(parents=True, exist_ok=True)
    latest = {"generated": datetime.now().isoformat(timespec="minutes"), "mode": "holdout" if args.holdout else "development",
              "missing_inputs": missing, "symbols": {}}
    lines = [f"# Strike probability model ({latest['mode']})", "", f"- Run: {latest['generated']}",
             f"- Missing inputs: {', '.join(missing) if missing else 'none'}", "",
             "## How to read this", "",
             "- Brier score: average squared error of the probabilities (lower is better).",
             "- Skill vs none: how much better than knowing nothing about the day (0% = no better).",
             "- Full vs VIX: whether global markets, FII positions, relative strength and the expiry calendar add "
             "anything beyond volatility and the gap. A positive improvement with p below 0.05 means they help.",
             "- Calibration: when the model says X%, how often it happened. Good calibration keeps the two close.", ""]

    for symbol in ("NIFTY", "SENSEX"):
        spot = ld.read_cache(f"IDX_{symbol}")
        if spot is None:
            lines.append(f"## {symbol}\n\nNo price history; skipped.\n")
            continue
        latest["symbols"][symbol] = {}
        last = spot.index[-1]
        hold_start = last - pd.Timedelta(days=HOLDOUT_DAYS)
        for entry in ("open", "close"):
            df = pm.build_dataset(spot, vix, glob, fii, expiries if symbol == "NIFTY" else None, entry)
            specs = pm.model_specs(symbol, entry, df)
            if args.holdout:
                train = df[df["date"] < hold_start - pd.Timedelta(days=10)]
                test = df[df["date"] >= hold_start]
                rows = []
                for name, (feats, norm) in specs.items():
                    m = pm.Model(feats, norm).fit(train)
                    for k in pm.K_GRID:
                        p, y = m.prob(test, k), pm.outcomes(test, k)
                        for ev in pm.EVENTS:
                            rows.append(pd.DataFrame({"date": test["date"].to_numpy(), "is_expiry": test["is_expiry"].to_numpy(),
                                                      "model": name, "event": ev, "k": k, "p": p[ev], "y": y[ev]}))
                pred = pd.concat(rows, ignore_index=True)
            else:
                pred = pm.walk_forward(df[df["date"] < hold_start - pd.Timedelta(days=10)], specs)
            sk, cal = pm.skill(pred), pm.calibration(pred, "full")
            tag = f"{symbol}_{entry}"
            sk.to_csv(run / f"skill_{tag}.csv", index=False)
            cal.to_csv(run / f"calibration_{tag}.csv", index=False)

            # Use the full model only if it beat the VIX-only model out of sample (p < 0.05); otherwise VIX-only.
            allrow = sk[sk["subset"] == "all days"].to_dict("records")
            imp = allrow[0].get("full_minus_vix_improvement", math.nan) if allrow else math.nan
            pval = allrow[0].get("p", math.nan) if allrow else math.nan
            chosen = "full" if (math.isfinite(imp) and imp > 0 and math.isfinite(pval) and pval < 0.05) else "vix"
            full_feats, _ = specs[chosen]
            live_model = pm.Model(full_feats, True).fit(df)
            next_day = pd.bdate_range(last + pd.Timedelta(days=1), periods=1)[0]
            row = pm.next_decision_row(spot, vix, glob, fii, expiries if symbol == "NIFTY" else None, entry, next_day)
            table = pm.live_table(live_model, row, symbol) if len(row) and np.isfinite(row["sigma"].iloc[0]) else pd.DataFrame()
            table.to_csv(run / f"live_{tag}.csv", index=False)

            latest["symbols"][symbol][entry] = {
                "entry_text": ENTRY_TEXT[entry], "as_of": last.date().isoformat(), "for_date": next_day.date().isoformat(),
                "entry_price": float(row["entry"].iloc[0]) if len(row) else None,
                "assumes_no_gap": entry == "open", "features": full_feats, "model_used": chosen,
                "extra_tested": [f for f in specs["full"][0] if f not in specs["vix"][0]],
                "skill": sk.to_dict("records"), "calibration": cal.to_dict("records"), "table": table.to_dict("records")}

            lines += [f"## {symbol}: {ENTRY_TEXT[entry]}", "",
                      f"Test days: {sk['days'].iloc[0] if len(sk) else 0}. Inputs in the full model: "
                      f"{', '.join(specs['full'][0])}. Model used for today's table: {chosen} "
                      f"({'it beat VIX-only out of sample' if chosen == 'full' else 'the extra inputs did not beat VIX-only'}).", ""]
            for r in sk.to_dict("records"):
                lines.append(f"- {r['subset']}: Brier none {_f(r.get('brier_none'), 4)}, vix {_f(r.get('brier_vix'), 4)}, "
                             f"full {_f(r.get('brier_full'), 4)}; skill vs none: vix {_f(100 * r.get('skill_vix_vs_none', math.nan), 1)}%, "
                             f"full {_f(100 * r.get('skill_full_vs_none', math.nan), 1)}%; full vs vix improvement "
                             f"{_f(r.get('full_minus_vix_improvement'), 5)} [{_f(r.get('ci_lo'), 5)}, {_f(r.get('ci_hi'), 5)}], p {_f(r.get('p'), 3)}")
            lines += ["", "| predicted | observed | count |", "|---|---|---|"]
            lines += [f"| {_f(r['predicted'])} | {_f(r['observed'])} | {r['count']} |" for r in cal.to_dict("records")]
            lines.append("")
    (run / "report.md").write_text("\n".join(lines), encoding="utf-8")
    (OUT / "latest.json").write_text(json.dumps(latest, default=str, indent=1), encoding="utf-8")
    if args.holdout:
        MARKER.write_text(f"holdout run on {datetime.now():%Y-%m-%d %H:%M}, results in {run}")
    print(f"Done. Report: {run / 'report.md'}")
    if missing:
        print(f"Missing inputs ({', '.join(missing)}): run scripts\\fetch_macro.py and fetch_nse_fo.py for the full model.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
