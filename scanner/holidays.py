"""Exchange holiday calendar (NSE/BSE and MCX). Data lives in config/holidays.json."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

HOLIDAY_FILE = Path(__file__).resolve().parent.parent / "config" / "holidays.json"


def load() -> dict:
    return json.loads(HOLIDAY_FILE.read_text(encoding="utf-8"))


def upcoming(today: date, days: int = 120) -> list[dict]:
    out = []
    for h in load()["holidays"]:
        d = date.fromisoformat(h["date"])
        delta = (d - today).days
        if 0 <= delta <= days:
            out.append({**h, "weekday": d.strftime("%a"), "days_away": delta})
    return sorted(out, key=lambda h: h["date"])
