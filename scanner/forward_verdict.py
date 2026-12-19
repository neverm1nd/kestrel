"""Connects the walk-forward verdict (core/walk_forward.py) to the forward log (data/forward.db).

Reads settled, first-seen ideas, turns each into a Trade with net P&L after costs (the same maths as
forward_log.stats), and returns the pass / kill / wait verdict. Read-only: never writes, never orders.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from core import walk_forward as wf
from scanner import forward_log as fl


def trades(db: Path | None = None, strategy: str | None = None, which: str = "kestrel") -> list[wf.Trade]:
    path = db or fl.DB_FILE
    if not Path(path).exists():  # read-only: never create the database from here
        return []
    q = "SELECT * FROM ideas WHERE first_seen=1 AND status='settled' AND settled_day IS NOT NULL"
    args: tuple = ()
    if strategy:
        q += " AND strategy=?"
        args = (strategy,)
    with fl._lock, fl._db(db) as con:
        rows = [dict(r) for r in con.execute(q, args).fetchall()]
    out = []
    for r in rows:
        if r.get(f"pnl_{which}") is None or not r.get("max_loss"):
            continue
        lot = r["lot"] or 1
        pnl = r[f"pnl_{which}"] * lot - (r.get(f"cost_{which}") or 0.0)
        out.append(wf.Trade(day=date.fromisoformat(r["day"]), pnl=pnl, max_loss=r["max_loss"] * lot))
    return out


def verdict(size_cap: float, db: Path | None = None, strategy: str | None = None) -> dict:
    """size_cap: the per-structure loss cap in rupees (0.5% of capital, from config/trading_plan.yaml)."""
    ts = trades(db, strategy)
    v = wf.verdict(ts, size_cap=size_cap)
    v["strategy"] = strategy or "all"
    v["settled_ideas"] = len(ts)
    return v
