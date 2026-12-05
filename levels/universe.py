"""
Loads the scanner universe from the cache: indices (spot price, futures volume) and F&O stocks.

For backtests (include_past=True) the universe also takes every stock that was in F&O at any point
since 2016 (data/fno_membership.csv), and results are kept only for dates when each stock was in F&O.
That removes most survivorship bias. Stocks renamed or delisted since have no Kite history and are
reported as missing, so a little bias remains.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from levels import data as ld
from levels.corporate import load_actions, prepare

MIN_DAYS = 300


def universe_symbols(include_past: bool = False) -> tuple[list, set]:
    """(symbols, past-only symbols)."""
    current = ld.load_universe()
    if not include_past:
        return current, set()
    m = ld.load_membership()
    if m is None:
        return current, set()
    past = set(m["symbol"]) - set(current)
    return sorted(set(current) | past), past


def load_items(log=print, include_past: bool = False):
    """Returns (items, info, skipped). items: (symbol, kind, daily). info: corporate-action notes per stock."""
    nifty = ld.index_daily("NIFTY")
    bench_close = nifty["close"] if nifty is not None else None
    actions = load_actions()
    items, info, skipped = [], {}, {}
    for name in ld.INDICES:
        d = ld.index_daily(name)
        if d is None or len(d) < MIN_DAYS:
            skipped[name] = "no cached data" if d is None else f"only {len(d)} days"
            continue
        items.append((name, "index", d))
    symbols, past = universe_symbols(include_past)
    for s in symbols:
        d = ld.stock_daily(s)
        if d is None:
            skipped[s] = "no cached data" + (" (past F&O stock: renamed, delisted or not fetched)" if s in past else "")
            continue
        d, notes = prepare(d, s, bench_close, actions)
        info[s] = notes
        if len(d) < MIN_DAYS:
            skipped[s] = f"only {len(d)} usable days" + (f" (history from {notes['history_from']})" if notes["history_from"] else "")
            continue
        items.append((s, "stock", d))
    return items, info, skipped


def membership_coverage(members: pd.DataFrame | None):
    """First day the membership list knows about (the start of the downloaded F&O data), or None."""
    return None if members is None or members.empty else pd.Timestamp(members["from"].min())


def membership_mask(df: pd.DataFrame, members: pd.DataFrame | None, date_col: str = "date") -> np.ndarray:
    """
    True where the row's stock was in F&O on that date. Symbols not in the list (indices) are kept, and so
    are dates before the list's coverage starts: those are unknown, not "not in F&O".
    """
    keep = np.ones(len(df), dtype=bool)
    if members is None or df.empty:
        return keep
    dates = pd.to_datetime(df[date_col]).to_numpy()
    before = dates < np.datetime64(membership_coverage(members), "ns")
    groups = df.groupby("symbol").indices
    for sym, g in members.groupby("symbol"):
        idx = groups.get(sym)
        if idx is None:
            continue
        d, ok = dates[idx], np.zeros(len(idx), dtype=bool)
        for f, t in zip(g["from"].to_numpy(), g["to"].to_numpy()):
            ok |= (d >= f) & (d <= t)
        keep[idx] = ok | before[idx]
    return keep
