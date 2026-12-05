"""
Corporate-action checks. Splits, bonuses and demergers in unadjusted data create false swing points
and false breaks, so each stock's history is checked before it is scanned.

1. Suspect day: a close-to-close move larger than 25% on a day NIFTY moved less than 5%.
2. data/corporate_actions.csv (columns: symbol,date,ratio,note) records what you have checked:
   ratio > 1  prices before `date` are divided by ratio and volume multiplied by it
              (2 for a 1-to-2 split or a 1:1 bonus)
   ratio = 1  a genuine price move, not a corporate action; it is no longer flagged
3. A suspect day that is still unexplained: history before it is dropped by default, so no zone
   is built across a break in the price series. The scan output lists these days for you to check.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
ACTIONS_FILE = ROOT / "data" / "corporate_actions.csv"
JUMP = 0.25
INDEX_MAX = 0.05


def load_actions(path: Path | None = None) -> pd.DataFrame:
    path = Path(path or ACTIONS_FILE)
    if not path.exists():
        return pd.DataFrame(columns=["symbol", "date", "ratio", "note"])
    df = pd.read_csv(path)
    df["symbol"] = df["symbol"].astype(str).str.strip().str.upper()
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df["ratio"] = pd.to_numeric(df["ratio"], errors="coerce").fillna(1.0)
    return df


def find_suspects(daily: pd.DataFrame, bench_close: pd.Series | None = None,
                  jump: float = JUMP, index_max: float = INDEX_MAX) -> list:
    r = daily["close"].pct_change()
    if bench_close is not None and len(bench_close):
        b = bench_close.reindex(daily.index).ffill().pct_change().fillna(0.0)
    else:
        b = pd.Series(0.0, index=daily.index)
    mask = (r.abs() > jump) & (b.abs() < index_max)
    return list(daily.index[mask.fillna(False)])


def apply_actions(daily: pd.DataFrame, actions: pd.DataFrame) -> pd.DataFrame:
    d = daily.copy()
    for _, a in actions.iterrows():
        if a["ratio"] and a["ratio"] > 1:
            before = d.index < a["date"]
            d.loc[before, ["open", "high", "low", "close"]] /= a["ratio"]
            d.loc[before, "volume"] *= a["ratio"]
    return d


def prepare(daily: pd.DataFrame, symbol: str, bench_close: pd.Series | None,
            actions: pd.DataFrame | None = None, drop_unexplained: bool = True):
    """Returns (cleaned daily, info). info lists unexplained suspect days and any history dropped."""
    acts = actions if actions is not None else load_actions()
    mine = acts[acts["symbol"] == symbol.upper()] if len(acts) else acts
    d = apply_actions(daily, mine) if len(mine) else daily
    genuine = set(mine.loc[mine["ratio"] == 1, "date"]) if len(mine) else set()
    suspects = [s for s in find_suspects(d, bench_close) if s not in genuine]
    info = {"corp_suspects": ";".join(s.date().isoformat() for s in suspects), "history_from": ""}
    if suspects and drop_unexplained:
        d = d.loc[suspects[-1]:]
        info["history_from"] = suspects[-1].date().isoformat()
    return d, info
