"""Promote or retire plays (LEVELS·Breakout, CHARTDESK, ...) on their measured same-day (MIS) results.

Evidence = every idea the model SELECTED for that play, closed at the 15:10 mark after costs, in R (share of
max loss). Selected ideas are valued whether or not they were sent, so a retired play keeps being measured
and comes back on its own if it recovers. Uses the latest WINDOW selected ideas.

  RETIRED   30+ ideas and average -0.10R or worse: paper picks of this play are no longer sent
  PROMOTED  50+ ideas, average +0.05R or better and its lower bound (average - 2 standard errors) above 0:
            the evidence supports real money (still your decision)
  TESTING   everything else
Overrides: automation.play_overrides in config/trading_plan.yaml, e.g. {"LEVELS·Support": "retired"}.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "data" / "play_status.json"
WINDOW = 100
RETIRE_MIN, RETIRE_BELOW = 30, -0.10
PROMOTE_MIN, PROMOTE_AT = 50, 0.05


def _rules() -> dict:
    try:
        from scanner import trade_quality as tq
        auto = tq.load_plan().get("automation") or {}
    except Exception:
        auto = {}
    return {"overrides": dict(auto.get("play_overrides") or {})}


def evidence(db: Path | None = None) -> dict[str, list[float]]:
    """Play -> same-day R of its selected ideas (oldest first; each idea once, at its first pick run)."""
    from scanner import forward_log as fl
    with fl._lock, fl._db(db) as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM ideas WHERE selected=1 ORDER BY day, slot").fetchall()]
    seen, out = set(), {}
    for r in rows:
        key = (r["day"], r["idea_id"])
        if key in seen:
            continue
        seen.add(key)
        x = fl._same_day_rupees(r)
        if x is not None:
            out.setdefault(r.get("play") or r.get("strategy") or "?", []).append(x[1])
    return out


def judge(rs: list[float]) -> dict:
    rs = rs[-WINDOW:]
    n = len(rs)
    mean = sum(rs) / n if n else 0.0
    sd = math.sqrt(sum((x - mean) ** 2 for x in rs) / (n - 1)) if n > 1 else 0.0
    lb = mean - 2 * sd / math.sqrt(n) if n > 1 else float("-inf")
    if n >= RETIRE_MIN and mean <= RETIRE_BELOW:
        status = "retired"
    elif n >= PROMOTE_MIN and mean >= PROMOTE_AT and lb > 0:
        status = "promoted"
    else:
        status = "testing"
    return {"status": status, "n": n, "avg_r": round(mean, 3), "lower_r": round(lb, 3) if n > 1 else None}


def statuses(db: Path | None = None) -> dict[str, dict]:
    ov = _rules()["overrides"]
    out = {p: judge(rs) for p, rs in evidence(db).items()}
    for p, st in ov.items():
        out.setdefault(p, {"n": 0, "avg_r": 0.0, "lower_r": None})
        out[p] = {**out[p], "status": str(st).lower(), "override": True}
    return out


def status_of(play: str, table: dict | None = None) -> dict:
    t = statuses() if table is None else table
    return t.get(play) or {"status": "testing", "n": 0, "avg_r": 0.0, "lower_r": None}


def label(st: dict) -> str:
    s = st["status"].upper()
    if not st.get("n"):
        return f"{s} (no results yet)" + (" · set by you" if st.get("override") else "")
    return (f"{s} ({st['n']} ideas, {st['avg_r']:+.2f}R same-day)" + (" · set by you" if st.get("override") else ""))


def changes(table: dict) -> list[str]:
    """Status changes since the last saved snapshot; saves the new one."""
    try:
        old = json.loads(SNAPSHOT.read_text())
    except Exception:
        old = {}
    out = [f"{p}: {old.get(p, {}).get('status', 'new').upper()} → {st['status'].upper()}"
           for p, st in sorted(table.items()) if old.get(p, {}).get("status") != st["status"] and
           (p in old or st["status"] != "testing")]
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(table, indent=1))
    return out
