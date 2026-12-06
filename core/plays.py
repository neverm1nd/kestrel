"""Promote or retire plays (LEVELS·Breakout, CHARTDESK, ...) on their measured same-day (MIS) results.

Evidence = every idea the model SELECTED for that play, closed at the 15:10 mark after costs, in R (share of
max loss). Selected ideas are valued whether or not they were sent, so a retired play keeps being measured
and comes back on its own if it recovers.

Statuses (calibrated by simulation, see docs/STRATEGIES.md):
  RETIRED   latest 100 ideas: average + 1.5 standard errors < 0 (from 20 ideas). Checked after every idea; a play
            with a true +0.10R edge is wrongly retired ~9% of the time within 200 ideas, a -0.20R play is caught
            ~96% of the time (median ~31 ideas). Paper picks are no longer sent.
  WATCH     average + 0.5 standard errors < 0: leaning negative, flagged.
  PROMOTED  at a checkpoint (50, 100, 200, 400 ideas): t-statistic of R after 1.5x the measured spread (and any
            measured real-fill slippage ratio) >= the hurdle, AND the bootstrap 95% lower bound > 0. Hurdle = max(2,
            one-sided z for 5% / (plays tested x 4 checkpoints)): ~5% chance that ANY zero-edge play gets
            promoted. Evidence supports real money at minimum size.
  SCALE     at a checkpoint of 100+: the same at 2x costs with hurdle max(3, z for 1% / (plays x 4)).
  TESTING   everything else.
Overrides: automation.play_overrides in config/trading_plan.yaml, e.g. {"LEVELS·Support": "retired"}.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from statistics import NormalDist

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "data" / "play_status.json"
CHECKPOINTS = (50, 100, 200, 400)
RETIRE_MIN, RETIRE_K, WATCH_K, RECENT = 20, 1.5, 0.5, 100
START_COST, SCALE_COST = 1.5, 2.0          # cost multipliers the evidence must survive
MIN_PLAYS = 5                              # hurdle assumes at least this many plays tested
BOOT = 2000


def _rules() -> dict:
    try:
        from scanner import trade_quality as tq
        auto = tq.load_plan().get("automation") or {}
    except Exception:
        auto = {}
    return {"overrides": dict(auto.get("play_overrides") or {})}


def evidence(db: Path | None = None) -> dict[str, list[tuple[float, float]]]:
    """Play -> [(R after costs, round-trip spread in R)] for its selected ideas, oldest first, each idea once."""
    from scanner import forward_log as fl
    with fl._lock, fl._db(db) as con:
        rows = [dict(r) for r in con.execute("SELECT * FROM ideas WHERE selected=1 ORDER BY day, slot").fetchall()]
    seen, out = set(), {}
    for r in rows:
        key = (r["day"], r["idea_id"])
        if key in seen:
            continue
        seen.add(key)
        x = fl._same_day_rupees(r)
        if x is not None and r.get("max_loss"):
            spread_r = 2 * float(r.get("entry_half_spread") or 0) / float(r["max_loss"])
            out.setdefault(r.get("play") or r.get("strategy") or "?", []).append((x[1], spread_r))
    return out


def _mean_se(xs: list[float]) -> tuple[float, float]:
    n = len(xs)
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) if n > 1 else 0.0
    return m, (sd / math.sqrt(n) if n > 1 else float("inf"))


def _boot_lower(xs: list[float], seed: int = 1) -> float:
    import numpy as np
    a = np.asarray(xs, float)
    rng = np.random.default_rng(seed)
    means = a[rng.integers(0, len(a), (BOOT, len(a)))].mean(1)
    return float(np.quantile(means, 0.025))


def hurdles(n_plays: int) -> tuple[float, float]:
    looks = max(n_plays, MIN_PLAYS) * len(CHECKPOINTS)
    z = NormalDist().inv_cdf
    return max(2.0, z(1 - 0.05 / looks)), max(3.0, z(1 - 0.01 / looks))


def stressed(ev: list[tuple[float, float]], mult: float) -> list[float]:
    """R if the spread paid were `mult` times the one the paper log already charged."""
    return [r - (mult - 1) * sp for r, sp in ev]


def _passes(xs: list[float], t_req: float) -> bool:
    m, se = _mean_se(xs)
    return se > 0 and m / se >= t_req and _boot_lower(xs) > 0


def judge(ev: list[tuple[float, float]], n_plays: int, slip_ratio: float = 1.0) -> dict:
    """slip_ratio: spread paid on real fills / spread the model assumed (1.0 until measured; never below 1).
    The cost stress is applied on top: 1.5x (or 2x) the slippage-corrected spread."""
    n = len(ev)
    base = [r for r, _ in ev]
    t_start, t_scale = hurdles(n_plays)
    k = max(1.0, slip_ratio)
    out = {"n": n, "avg_r": round(sum(base) / n, 3) if n else 0.0, "t_needed": round(t_start, 2),
           "t_scale": round(t_scale, 2), "cost_mult": round(START_COST * k, 2)}
    if not n:
        return {**out, "status": "testing", "lower_r": None}
    recent = base[-RECENT:]
    m, se = _mean_se(recent)
    out["lower_r"] = round(m - 2 * se, 3) if n > 1 else None
    start = stressed(ev, START_COST * k)
    out["avg_r_stressed"] = round(sum(start) / n, 3)
    out["t_stressed"] = round(_mean_se(start)[0] / _mean_se(start)[1], 2) if n > 1 and _mean_se(start)[1] > 0 else None
    if len(recent) >= RETIRE_MIN and m + RETIRE_K * se < 0:
        return {**out, "status": "retired"}
    status = "watch" if len(recent) >= RETIRE_MIN and m + WATCH_K * se < 0 else "testing"
    done = [c for c in CHECKPOINTS if c <= n]
    if status == "testing" and done and sum(start) > 0:      # still positive on everything so far
        if any(c >= 100 and _passes(stressed(ev[:c], SCALE_COST * k), t_scale) for c in done):
            status = "scale"
        elif any(_passes(stressed(ev[:c], START_COST * k), t_start) for c in done):
            status = "promoted"
    out["next_check"] = next((c for c in CHECKPOINTS if c > n), None)
    return {**out, "status": status}


def statuses(db: Path | None = None) -> dict[str, dict]:
    from core import trials
    from scanner import forward_log as fl
    ev = evidence(db)
    if ev:
        trials.register(list(ev), "plays", "paper play")
    n_plays = max(trials.count("plays"), len(ev))
    ratio = fl.slippage_summary(db).get("ratio") or 1.0
    out = {p: judge(e, n_plays, ratio) for p, e in ev.items()}
    for p, st in _rules()["overrides"].items():
        out.setdefault(p, {"n": 0, "avg_r": 0.0, "lower_r": None})
        out[p] = {**out[p], "status": str(st).lower(), "override": True}
    return out


def status_of(play: str, table: dict | None = None) -> dict:
    t = statuses() if table is None else table
    return t.get(play) or {"status": "testing", "n": 0, "avg_r": 0.0, "lower_r": None}


def label(st: dict) -> str:
    s = st["status"].upper()
    you = " · set by you" if st.get("override") else ""
    if not st.get("n"):
        return f"{s} (no results yet){you}"
    extra = ""
    if st["status"] in ("testing", "watch") and st.get("next_check"):
        extra = (f"; next check at {st['next_check']} ideas, needs t ≥ {st['t_needed']} after "
                 f"{st.get('cost_mult', START_COST)}x spread" +
                 (f", now t {st['t_stressed']:+.1f}" if st.get("t_stressed") is not None else ""))
    return f"{s} ({st['n']} ideas, {st['avg_r']:+.2f}R same-day{extra}){you}"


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
