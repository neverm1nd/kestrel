"""
Read-only views of the level scanner's output for the dashboard. Standard library only, so the
web server does not need pandas. Nothing here runs a scan or touches Kite.
"""
from __future__ import annotations

import csv
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SCAN_RE = re.compile(r"^level_scan_(\d{4}-\d{2}-\d{2})\.csv$")
RUN_RE = re.compile(r"^(levels|oi)_\d{8}_\d{4}$")


def _value(s: str):
    if s is None or s == "":
        return None
    if s in ("True", "False"):
        return s == "True"
    try:
        f = float(s)
    except ValueError:
        return s
    if math.isnan(f) or math.isinf(f):
        return None
    return int(f) if f.is_integer() and "." not in s and "e" not in s.lower() else f


def _read_csv(path: Path) -> tuple[list, list]:
    if not path.exists():
        return [], []
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = [{k: _value(v) for k, v in r.items()} for r in reader]
        return list(reader.fieldnames or []), rows


def latest_scan(data_dir: Path = DATA) -> dict:
    files = sorted(p for p in Path(data_dir).glob("level_scan_*.csv") if SCAN_RE.match(p.name))
    if not files:
        return {"available": False, "hint": "Run: python scripts\\run_level_scan.py"}
    cols, rows = _read_csv(files[-1])
    return {"available": True, "file": files[-1].name, "asof": SCAN_RE.match(files[-1].name).group(1),
            "scans": [p.name for p in files[-10:]], "columns": cols, "rows": rows}


def _runs(data_dir: Path) -> list:
    base = Path(data_dir) / "backtest"
    if not base.exists():
        return []
    names = [p.name for p in base.iterdir() if p.is_dir() and RUN_RE.match(p.name)]
    return sorted(names, key=lambda n: (n.split("_", 1)[1], n))  # by timestamp, oldest first


def _report_meta(path: Path) -> dict:
    """Title and the bullet lines above 'How to read this' from report.md."""
    if not path.exists():
        return {"title": "", "lines": []}
    title, lines = "", []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## "):
            break
        elif line.startswith("- "):
            lines.append(line[2:].strip())
    return {"title": title, "lines": lines}


def _walkforward_summary(rows: list) -> list:
    """Per label and timeframe: test years, mean test-year difference, and how many years were positive."""
    agg: dict = {}
    for r in rows:
        d = r.get("test_diff_h20")
        if not isinstance(d, (int, float)):
            continue
        a = agg.setdefault((r["label"], r["tf"]), {"label": r["label"], "tf": r["tf"], "years": 0,
                                                    "positive": 0, "sum": 0.0, "n_test": 0})
        a["years"] += 1
        a["positive"] += 1 if d > 0 else 0
        a["sum"] += d
        a["n_test"] += r.get("n_test") or 0
    out = []
    for a in agg.values():
        out.append({"label": a["label"], "tf": a["tf"], "test_years": a["years"],
                    "years_positive": a["positive"], "mean_test_diff_h20": a["sum"] / a["years"],
                    "n_test_events": a["n_test"]})
    return sorted(out, key=lambda r: (r["label"], r["tf"]))


def insights(data_dir: Path = DATA) -> dict:
    """Plain-language findings from the latest level run and the latest OI run."""
    from levels import insights as ins
    runs = _runs(data_dir)
    out = {"available": bool(runs)}
    for kind in ("levels", "oi"):
        mine = [r for r in runs if r.startswith(kind + "_")]
        out[kind] = ins.build(backtest(mine[-1], data_dir)) if mine else {"available": False}
    return out


def backtest(run: str = "", data_dir: Path = DATA) -> dict:
    runs = _runs(data_dir)
    if not runs:
        return {"available": False, "hint": "Run: python scripts\\run_level_backtest.py"}
    if run and run not in runs:  # only names from the listing, never a path
        raise ValueError(f"Unknown backtest run: {run}")
    name = run or runs[-1]
    d = Path(data_dir) / "backtest" / name
    _, summary = _read_csv(d / "summary.csv")
    _, yearly = _read_csv(d / "by_year.csv")
    _, wf = _read_csv(d / "walkforward.csv")
    _, vol = _read_csv(d / "volume_effect.csv")
    meta = _report_meta(d / "report.md")
    return {"available": True, "run": name, "runs": runs, "title": meta["title"], "meta": meta["lines"],
            "holdout": "HOLDOUT" in meta["title"].upper(), "summary": summary, "by_year": yearly,
            "walkforward": _walkforward_summary(wf), "volume_effect": vol}
