"""One switch for automation. "manual": no automatic entries and no automatic exits; picks stay paper. "automated":
live picks (each still needs your Approve tap) and the exits set in config/trading_plan.yaml. The kill switch and the
end-of-day square-off always run, in both modes. Change it with /mode auto or /mode manual on Telegram."""
from __future__ import annotations

import os
from pathlib import Path

from core import feedback

MODE_FILE = feedback.DATA_DIR / "automation_mode.txt"
MODES = ("manual", "automated")
DEFAULT = "manual"


def get_mode(path: Path | None = None) -> str:
    p = path or MODE_FILE
    try:
        v = p.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return DEFAULT
    return v if v in MODES else DEFAULT


ALIASES = {"auto": "automated", "on": "automated", "off": "manual"}


def set_mode(mode: str, path: Path | None = None) -> str:
    mode = (mode or "").strip().lower()
    mode = ALIASES.get(mode, mode)
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    p = path or MODE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(mode + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o664)
    except OSError:
        pass
    return mode


def automated(path: Path | None = None) -> bool:
    return get_mode(path) == "automated"


def status_text(path: Path | None = None) -> str:
    if automated(path):
        return ("Automation: AUTOMATED. Live picks come with an Approve button, and exits follow the plan's settings. "
                "Kill switch and end-of-day square-off always run. Switch off with /mode manual.")
    return ("Automation: MANUAL. No automatic entries or exits. Picks are paper only. Kill switch and end-of-day "
            "square-off still run. Switch on with /mode auto.")
