"""Day Trend snapshots: the bias, factor votes and weights as the dashboard last computed them.

The dashboard posts a snapshot on each refresh while the Day Trend tab is open. The journal copies the
snapshot current at a trade's entry time onto the trade, so every trade keeps the day's read it was taken on.
One JSON line per snapshot, one file per day, under data/daytrend/.
"""
import json
from datetime import datetime
from pathlib import Path

from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
DIR = Path(__file__).resolve().parent.parent / "data" / "daytrend"


def _now() -> datetime:
    return datetime.now(IST)


def _file(day: str) -> Path:
    return DIR / f"{day}.jsonl"


def save(snapshot: dict) -> dict:
    """Stamp the snapshot with the server's IST time and append it to today's file."""
    now = _now()
    rec = {**snapshot, "at": now.isoformat(timespec="seconds")}
    DIR.mkdir(parents=True, exist_ok=True)
    with _file(now.strftime("%Y-%m-%d")).open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")
    return rec


def _read(day: str) -> list[dict]:
    try:
        lines = _file(day).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def latest() -> dict | None:
    """Most recent snapshot today, or None."""
    recs = _read(_now().strftime("%Y-%m-%d"))
    return recs[-1] if recs else None


VIEW_FILE = DIR / "last_view.json"


def save_view(view: dict) -> dict:
    """Keep the full Day Trend view as last computed, so the next page load can draw it at once."""
    now = _now()
    rec = {"last_updated": now.isoformat(timespec="seconds"), "view": view}
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = VIEW_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rec, default=str), encoding="utf-8")
    tmp.replace(VIEW_FILE)
    return {"ok": True, "last_updated": rec["last_updated"]}


def saved_ivp() -> dict | None:
    """The IV percentile on the last saved Day Trend view: {"ivp", "as_of"}, or None when there is none. The
    rule check uses it before the market opens, when no live chain or history reading is there yet."""
    rec = load_view() or {}
    ivp = ((rec.get("view") or {}).get("vol") or {}).get("ivp")
    if not isinstance(ivp, (int, float)):
        return None
    return {"ivp": float(ivp), "as_of": rec.get("last_updated")}


def load_view() -> dict | None:
    """The last saved view with its last_updated time, or None before the first save."""
    try:
        return json.loads(VIEW_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None


def at(ts: str | None) -> str:
    """JSON text of the last snapshot taken at or before the given ISO time (same day). Empty if none."""
    if not ts:
        return ""
    try:
        when = datetime.fromisoformat(ts)
    except ValueError:
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=IST)
    recs = _read(when.astimezone(IST).strftime("%Y-%m-%d"))
    best = None
    for r in recs:
        try:
            t = datetime.fromisoformat(r["at"])
        except (KeyError, ValueError):
            continue
        if t <= when:
            best = r
    return json.dumps(best) if best else ""


def save_eod(day: str) -> dict | None:
    """Copy the day's last Day Trend snapshot to eod_<day>.json. Returns it, or None if none was recorded."""
    recs = _read(day)
    if not recs:
        return None
    DIR.mkdir(parents=True, exist_ok=True)
    rec = {**recs[-1], "eod_saved_at": _now().isoformat(timespec="seconds")}
    (DIR / f"eod_{day}.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return rec
