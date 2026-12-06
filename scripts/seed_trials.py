"""Register every tested variant (option backtests, research signals, filters) in data/trials.json.
Run by the evening update; safe to repeat."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import trials  # noqa: E402

if __name__ == "__main__":
    new = trials.seed()
    print(f"new trials: {new}; totals: {trials.summary()}")
