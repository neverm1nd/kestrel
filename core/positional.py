"""Option positions held overnight on purpose (positional trades), exempt from the 15:15 / MCX square-off.

data/positional.json: {tradingsymbol: {"until": "YYYY-MM-DD", "reason": str, "added": "YYYY-MM-DD"}}
Only NRML positions can be held (MIS is closed by the broker anyway). A hold ends at the contract's expiry:
on expiry day the normal square-off closes it (stock options are physically settled if held to expiry).
Set by an ACCUMULATION trade when it is placed, or by you with /hold SYMBOL in Telegram.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / "data" / "positional.json"


def load(path: Path | None = None) -> dict:
    try:
        return json.loads((path or FILE).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save(d: dict, path: Path | None = None) -> None:
    p = path or FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(p)


def add(symbol: str, until: date, reason: str, today: date | None = None, path: Path | None = None) -> None:
    d = load(path)
    d[symbol] = {"until": until.isoformat(), "reason": reason, "added": (today or date.today()).isoformat()}
    _save(d, path)


def remove(symbol: str, path: Path | None = None) -> bool:
    d = load(path)
    if symbol not in d:
        return False
    del d[symbol]
    _save(d, path)
    return True


def held(today: date, path: Path | None = None) -> set[str]:
    """Symbols whose hold is still on today (ends ON the expiry day)."""
    return {s for s, v in load(path).items() if v.get("until", "") > today.isoformat()}


def is_held(p: dict, today: date, path: Path | None = None) -> bool:
    return p.get("product") == "NRML" and p.get("tradingsymbol") in held(today, path)


def command(kite, text: str, today: date) -> str:
    """/hold SYMBOL, /unhold SYMBOL, /holds."""
    parts = text.split()
    cmd, sym = parts[0], (parts[1].upper() if len(parts) > 1 else "")
    if cmd == "/holds":
        d = {s: v for s, v in load().items() if v.get("until", "") > today.isoformat()}
        if not d:
            return "No positional holds: every option is closed at the square-off."
        return "Kept through the square-off until their expiry day:\n" + "\n".join(
            f"  {s} until {v['until']} ({v['reason']})" for s, v in sorted(d.items()))
    if not sym:
        return f"Usage: {cmd} TRADINGSYMBOL (e.g. {cmd} RELIANCE26DEC1400CE)"
    if cmd == "/unhold":
        return (f"{sym}: hold removed. It will be closed at the next square-off." if remove(sym)
                else f"{sym} was not held.")
    if kite is None:
        return "Kite is not logged in: the position cannot be checked."
    pos = [p for p in (kite.positions() or {}).get("net", []) or []
           if p.get("tradingsymbol") == sym and int(p.get("quantity") or 0) != 0]
    if not pos:
        return f"{sym}: no open position."
    if not any(p.get("product") == "NRML" for p in pos):
        return f"{sym}: only NRML positions can be held overnight (this one is MIS and is closed by the broker)."
    from scanner import position_guard
    inst = position_guard._instrument_map(kite).get(sym) or {}
    exp = inst.get("expiry")
    if not exp:
        return f"{sym}: expiry not found."
    if exp <= today:
        return f"{sym}: expires today, so it is closed at the square-off as usual."
    add(sym, exp, "manual", today)
    return (f"{sym}: held. The NRML position is kept through the square-off until {exp:%d %b} (expiry day, when "
            "it is closed: stock options are physically settled). /unhold to undo.")
