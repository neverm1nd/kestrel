"""Trial registry: every play, filter and research variant ever tested, so promotion hurdles can rise with
the number of tries (the more variants tried, the more likely one looks good by luck).

Families:
  plays      live paper plays (LEVELS·Breakout, CHARTDESK, ...): registered automatically when first seen
  backtest   option-backtest variants (family x strategy x setup x tenor x symbol x exit rule), counted from
             data/backtest/*/trades.csv
  research   signals tested in research scripts (global cues, day type, rotation, FII)
  filters    context filters that could gate trades (day type, gap, rotation, discipline rules)
data/trials.json keeps one row per trial: name, family, added, note.
"""
from __future__ import annotations

import csv
import json
import threading
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "data" / "trials.json"
_lock = threading.Lock()

# Signals tested in the research scripts (2026-12-06). Each line is one tested variant.
RESEARCH = (
    [f"global_cues:{s}->{o}:{i}" for i in ("NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX")
     for s, o in (("us", "oc"), ("ndq", "oc"), ("nk_gap", "oc"), ("hs_gap", "oc"), ("asia", "oc"), ("gap", "oc"),
                  ("gap_resid", "oc"))]
    + [f"global_cues:follow_{s}>{t}:{i}" for i in ("NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX")
       for s in ("us", "asia", "gap") for t in ("0.5", "1.0")]
    + [f"day_type:{t}:{i}" for i in ("NIFTY", "BANKNIFTY", "SENSEX") for t in ("swing", "trend")]
    + [f"rotation:{t}" for t in ("persist_rel20_5d", "persist_rel20_20d", "persist_rel60_20d", "revert_rel20",
                                 "revert_rel60", "nasdaq5_5d", "nasdaq20_20d", "regime_fade_us")]
    + [f"fii:{x}->{y}" for x in ("net", "chg1", "chg5") for y in ("next_gap", "next_oc", "fwd5", "fwd20")]
)
FILTERS = ["filter:day_type", "filter:big_gap", "filter:rotation", "filter:cooldown", "filter:drawdown_pause",
           "filter:event_stand_aside", "filter:direction_cap"]


def _load() -> dict:
    try:
        return json.loads(FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(d: dict) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(FILE)


def register(names, family: str, note: str = "") -> int:
    """Add trials (idempotent). Returns how many were new."""
    names = [names] if isinstance(names, str) else list(names)
    with _lock:
        d = _load()
        new = 0
        for n in names:
            key = f"{family}|{n}"
            if key not in d:
                d[key] = {"name": n, "family": family, "added": date.today().isoformat(), "note": note}
                new += 1
        if new:
            _save(d)
    return new


def backtest_variants(root: Path | None = None) -> list[str]:
    """Distinct variants in every option-backtest trades file."""
    out = set()
    for f in sorted((root or ROOT / "data" / "backtest").glob("*/trades.csv")):
        with open(f, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                out.add("|".join(str(r.get(k, "")) for k in ("family", "strategy", "setup", "tenor", "symbol", "rule")))
    return sorted(out)


def seed() -> dict:
    """Register everything already tested. Safe to run repeatedly."""
    return {"backtest": register(backtest_variants(), "backtest", "option backtest"),
            "research": register(RESEARCH, "research", "research scripts"),
            "filters": register(FILTERS, "filters", "context and discipline filters")}


def count(family: str | None = None) -> int:
    d = _load()
    return sum(1 for v in d.values() if family is None or v["family"] == family)


def summary() -> dict[str, int]:
    out: dict[str, int] = {}
    for v in _load().values():
        out[v["family"]] = out.get(v["family"], 0) + 1
    return out
