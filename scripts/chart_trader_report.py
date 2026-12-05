"""
Data pack and screenshots for the chart-trader daily report (.claude/skills/chart-trader-daily):

    python scripts\\chart_trader_report.py                      today's latest scan date
    python scripts\\chart_trader_report.py --date 2026-12-04    a given scan date

Writes:
    reports\\daily\\<date>_data.md          level table and turnover ranking for each symbol
    reports\\daily\\charts\\<date>\\<SYM>.png  six-month daily chart with zones and MAs

Reads only: data\\ohlc candles and data\\level_scan_<date>.csv (NSE), plus MCX candles scanned here.
Nothing is sent anywhere and no orders are placed. The written view goes in <date>.md by hand.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import matplotlib  # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

from levels import data as ld  # noqa: E402
from levels.core import Instrument, Params, scan_at  # noqa: E402

REPORTS = ROOT / "reports" / "daily"
INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "SENSEX"]
MCX_SYMBOLS = {"GOLDM": "GOLDM (INR/10g)", "SILVERM": "SILVERM (INR/kg)", "CRUDEOILM": "CRUDEOILM (INR/bbl)"}
TOP_STOCKS = 20
CHART_MONTHS = 6


def zone_bounds(text) -> tuple[float, float] | None:
    m = re.match(r"\s*([\d.]+)\s*-\s*([\d.]+)", str(text))
    return (float(m.group(1)), float(m.group(2))) if m else None


def load_candles(key: str) -> pd.DataFrame | None:
    return ld.read_cache(key)


def mcx_row(name: str, asof: str | None) -> tuple[dict, pd.DataFrame] | None:
    df = load_candles(f"MCX_{name}")
    if df is None or len(df) < 60:
        return None
    inst = Instrument(name, df, Params(), "commodity", asof=asof)
    return scan_at(inst, asof), inst.daily


def top_stocks(asof: str) -> list[str]:
    """Top stocks by rupee turnover on the scan date, from the cached candles."""
    rows = []
    for f in (ROOT / "data" / "ohlc").glob("EQ_*.csv"):
        d = ld.read_cache(f.stem)
        if d is None or len(d) == 0 or pd.Timestamp(asof) not in d.index:
            continue
        r = d.loc[pd.Timestamp(asof)]
        rows.append((f.stem[3:], float(r["close"]) * float(r["volume"])))
    rows.sort(key=lambda x: x[1], reverse=True)
    return [s for s, _ in rows[:TOP_STOCKS]]


def draw_chart(sym: str, title: str, daily: pd.DataFrame, row: dict, out: Path) -> None:
    d = daily.loc[daily.index >= daily.index[-1] - pd.DateOffset(months=CHART_MONTHS)].copy()
    d["ma20"] = d["close"].rolling(20).mean()
    d["ma50"] = d["close"].rolling(50).mean()
    fig, (ax, axv) = plt.subplots(2, 1, figsize=(11, 6.5), sharex=True,
                                  gridspec_kw={"height_ratios": [4, 1]})
    x = range(len(d))
    for i, (_, r) in enumerate(d.iterrows()):
        up = r["close"] >= r["open"]
        col = "#2e7d32" if up else "#c62828"
        ax.vlines(i, r["low"], r["high"], color=col, linewidth=0.8)
        ax.add_patch(plt.Rectangle((i - 0.35, min(r["open"], r["close"])), 0.7,
                                   max(abs(r["close"] - r["open"]), 1e-9), color=col))
    ax.plot(x, d["ma20"], color="#1565c0", linewidth=1, label="MA20")
    ax.plot(x, d["ma50"], color="#ef6c00", linewidth=1, label="MA50")
    for key, color, label in (("D_sup_zone", "#2e7d32", "support"), ("D_res_zone", "#c62828", "resistance")):
        b = zone_bounds(row.get(key))
        if b:
            ax.axhspan(b[0], b[1], color=color, alpha=0.12, label=f"{label} {b[0]:.0f}-{b[1]:.0f}")
    ax.set_xlim(-1, len(d))
    ax.set_title(f"{title}  |  daily, last {CHART_MONTHS} months  |  close {row.get('close'):.2f}  "
                 f"as of {row.get('asof')}", fontsize=10)
    ax.grid(alpha=0.25)
    ax.legend(loc="upper left", fontsize=8)
    axv.bar(x, d["volume"], color="#9e9e9e", width=0.7)
    axv.set_ylabel("volume", fontsize=8)
    ticks = list(range(0, len(d), max(1, len(d) // 8)))
    ax.set_xticks(ticks)
    axv.set_xticks(ticks)
    axv.set_xticklabels([d.index[t].strftime("%d %b %y") for t in ticks], fontsize=8)
    fig.tight_layout()
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=110)
    plt.close(fig)


def fmt(v, nd=2):
    try:
        return "" if pd.isna(v) else f"{float(v):.{nd}f}"
    except (TypeError, ValueError):
        return str(v)


def table_row(sym: str, row: dict) -> str:
    return (f"| {sym} | {fmt(row.get('close'))} | {fmt(row.get('D_sup_zone'), 0) or '-'} | "
            f"{fmt(row.get('D_sup_dist_pct'))}% | {row.get('D_res_zone') or '-'} | "
            f"{fmt(row.get('D_res_dist_pct'))}% | {fmt(row.get('W_sup_zone'), 0) or '-'} | "
            f"{row.get('W_res_zone') or '-'} | {fmt(row.get('relvol'))} | {row.get('D_last_break') or '-'} |")


def main() -> int:
    ap = argparse.ArgumentParser(description="Chart-trader data pack and screenshots")
    ap.add_argument("--date", help="scan date YYYY-MM-DD (default: latest level scan)")
    args = ap.parse_args()

    if args.date:
        scan_path = ROOT / "data" / f"level_scan_{args.date}.csv"
    else:
        scans = sorted((ROOT / "data").glob("level_scan_*.csv"))
        scan_path = scans[-1]
    scan = pd.read_csv(scan_path)
    asof = str(scan["asof"].dropna().max())
    scan = scan.set_index("symbol")
    print(f"Scan {scan_path.name}, as of {asof}")

    rows: dict[str, dict] = {}
    charts: list[tuple[str, str, pd.DataFrame, dict]] = []
    for sym in INDEX_SYMBOLS:
        if sym in scan.index:
            rows[sym] = scan.loc[sym].to_dict()
            d = ld.index_daily(sym)
            if d is not None:
                charts.append((sym, f"{sym} (index)", d, rows[sym]))
    for sym, label in MCX_SYMBOLS.items():
        got = mcx_row(sym, asof)
        if got:
            rows[sym] = got[0]
            charts.append((sym, label, got[1], got[0]))
        else:
            print(f"  {sym}: no usable MCX candles, skipped")
    stocks = top_stocks(asof)
    for sym in stocks:
        if sym in scan.index:
            rows[sym] = scan.loc[sym].to_dict()
            d = ld.stock_daily(sym)
            if d is not None:
                charts.append((sym, f"{sym} (NSE)", d, rows[sym]))

    out_dir = REPORTS
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = [f"# Chart data pack, {asof}", "",
             "Daily support and resistance zones (D), weekly support (W), distance to zone as % of close,",
             "relative volume (today vs 20-day average), and the last daily break.", "",
             "| Symbol | Close | D support | to D sup | D resistance | to D res | W support | W resistance | relvol | last D break |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    lines += [table_row(s, rows[s]) for s in rows]
    (out_dir / f"{asof}_data.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    chart_dir = out_dir / "charts" / asof
    made = 0
    for sym, title, daily, row in charts:
        try:
            draw_chart(sym, title, daily, row, chart_dir / f"{sym}.png")
            made += 1
        except Exception as e:
            print(f"  chart {sym} failed: {type(e).__name__}: {e}")
    print(f"Wrote {out_dir / (asof + '_data.md')} and {made} charts in {chart_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
