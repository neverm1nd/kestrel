"""
Score shared trade ideas after 1, 5 and 20 sessions (run by the evening update, after the level scan has
refreshed the candles). On the first run of a new month it also sends last month's scorecard to Telegram.

    python scripts/score_ideas.py
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scanner import ideas  # noqa: E402

MARK = ideas.DIR / "last_monthly.txt"


def main() -> int:
    n = ideas.score_all()
    print(f"Ideas scored: {n} updated.")
    month = date.today().strftime("%Y-%m")
    saved = ideas.load()
    if saved and (not MARK.exists() or MARK.read_text().strip() != month):
        if MARK.exists():                        # not on the very first run
            from scripts.daily_update import telegram
            telegram("Monthly idea scorecard\n" + ideas.stats_text(saved) + "\n\n" + ideas.cost_text(date.today()))
        MARK.parent.mkdir(parents=True, exist_ok=True)
        MARK.write_text(month)
    return 0


if __name__ == "__main__":
    sys.exit(main())
