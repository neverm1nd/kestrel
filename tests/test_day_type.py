"""Event calendar timing and the day classifier."""
import math
import tempfile
import unittest
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from core import day_type as dt
from core import events as ev

CAL = """
rbi: [2026-12-04]
budget: [2026-02-01]
fomc: [2026-12-09, 2026-12-11]
us_cpi: [2026-12-10]
"""


class Events(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = str(Path(self.dir.name) / "e.yaml")
        Path(self.path).write_text(CAL)
        ev.load.cache_clear()

    def tearDown(self):
        ev.load.cache_clear()
        self.dir.cleanup()

    def test_us_events_hit_the_next_indian_session(self):
        weekday = lambda d: d.weekday() < 5
        f = lambda d: ev.events_for(d, weekday, self.path)
        self.assertEqual(f(date(2026, 12, 4)), ["rbi"])               # India: same day
        self.assertEqual(f(date(2026, 12, 9)), [])                    # Fed decides after the Indian close
        self.assertEqual(f(date(2026, 12, 10)), ["fomc"])
        self.assertEqual(f(date(2026, 12, 11)), ["us_cpi"])
        self.assertEqual(f(date(2026, 12, 14)), ["fomc"])             # Friday's Fed -> Monday
        self.assertEqual(f(date(2026, 2, 1)), ["budget"])             # Sunday budget session

    def test_history_uses_known_sessions(self):
        imp = ev.impact_days([date(2026, 12, 9), date(2026, 12, 11)], path=self.path)  # 10th a holiday
        self.assertEqual(sorted(imp[date(2026, 12, 11)]), ["fomc", "us_cpi"])

    def test_real_calendar_loads(self):
        ev.load.cache_clear()
        cal = ev.load()
        self.assertGreater(len(cal["rbi"]), 60)
        self.assertIn(date(2020, 3, 27), cal["rbi"])
        self.assertTrue(all(isinstance(d, date) for ds in cal.values() for d in ds))


def synthetic(n=700, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2023-01-02", periods=n)
    vix = pd.Series(14 + 3 * np.sin(np.arange(n) / 40) + rng.normal(0, 0.3, n), index=idx)
    sig = vix.values / math.sqrt(252) / 100
    c = 20000 * np.exp(np.cumsum(rng.normal(0, sig)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, sig / 3))
    width = sig * rng.uniform(0.6, 1.6, n) * c
    hi = np.maximum(o, c) + width / 2
    lo = np.minimum(o, c) - width / 2
    return pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c}, index=idx), vix


class Classifier(unittest.TestCase):
    def test_classify_shapes_and_events(self):
        spot, vix = synthetic()
        today = (spot.index[-1] + pd.offsets.BDay(1)).date()
        c = dt.classify(spot, vix, today)
        self.assertIn(c["band"], ("quiet", "normal", "wide"))
        self.assertGreater(c["expected_range_pct"], 0)
        self.assertIsNone(c["gap_pct"])
        self.assertFalse(c["stand_aside"])
        b = dt.classify(spot, vix, today, kinds=["budget"])
        self.assertTrue(b["stand_aside"])
        self.assertIn("stand aside", dt.text(b))
        self.assertIn("Union Budget", dt.note(b))

    def test_big_gap_raises_the_expected_swing(self):
        spot, vix = synthetic()
        today = (spot.index[-1] + pd.offsets.BDay(1)).date()
        last = spot["close"].iloc[-1]
        flat = dt.classify(spot, vix, today, open_price=last)
        gap = dt.classify(spot, vix, today, open_price=last * 1.02)
        self.assertEqual(gap["gap_pct"], 2.0)
        self.assertGreaterEqual(gap["swing_mult"], flat["swing_mult"])

    def test_no_future_data_used(self):
        spot, vix = synthetic()
        today = spot.index[-50].date()
        a = dt.classify(spot, vix, today)
        b = dt.classify(spot[spot.index < pd.Timestamp(today)], vix[vix.index < pd.Timestamp(today)], today)
        self.assertEqual(a, b)

    def test_short_history_refused(self):
        spot, vix = synthetic(200)
        with self.assertRaises(ValueError):
            dt.classify(spot, vix, (spot.index[-1] + pd.offsets.BDay(1)).date())

    def test_note_quiet_on_ordinary_days(self):
        self.assertEqual(dt.note(None), "")
        self.assertEqual(dt.note({"band": "normal", "events": [], "stand_aside": False}), "")


if __name__ == "__main__":
    unittest.main()
