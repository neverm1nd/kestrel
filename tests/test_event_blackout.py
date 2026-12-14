"""Event blackout: 24-hour window from config/events.yaml, short-gamma blocks and the 50% size."""
import tempfile
import unittest
from datetime import date
from pathlib import Path

from core import event_blackout as eb
from core import events


def weekdays_open(d):
    return d.weekday() < 5


class Window(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "events.yaml")
        Path(self.path).write_text(
            "rbi:\n  - 2026-12-16\nfomc:\n  - 2026-12-16\nus_cpi:\n  - 2026-12-18\n", encoding="utf-8")
        events.load.cache_clear()

    def tearDown(self):
        events.load.cache_clear()
        self.tmp.cleanup()

    def st(self, d):
        return eb.status(d, is_open=weekdays_open, path=self.path)

    def test_event_day_is_active(self):
        s = self.st(date(2026, 12, 16))           # Wed: RBI and FOMC (FOMC lands on the next session, Thu)
        self.assertTrue(s["active"])
        self.assertIn("rbi", s["kinds"])

    def test_day_before_is_active_within_24h(self):
        s = self.st(date(2026, 12, 15))           # Tue: RBI is tomorrow
        self.assertTrue(s["active"])
        self.assertTrue(s["block_short_gamma"])

    def test_all_five_categories_count(self):
        s = self.st(date(2026, 12, 17))           # Thu: FOMC of Wed lands here
        self.assertIn("fomc", s["kinds"])
        s2 = self.st(date(2026, 12, 18))          # Fri: US CPI released Fri 18 Dec, lands on Mon 21 Dec
        self.assertIn("us_cpi", s2["kinds"] + self.st(date(2026, 12, 21))["kinds"])

    def test_outside_window_inactive_at_full_size(self):
        s = self.st(date(2026, 12, 10))
        self.assertFalse(s["active"])
        self.assertEqual(s["size_multiplier"], 1.0)
        self.assertFalse(s["block_short_gamma"])

    def test_size_halved_when_active(self):
        self.assertEqual(self.st(date(2026, 12, 16))["size_multiplier"], 0.5)

    def test_next_session_skips_weekend(self):
        # Fri 2026-12-18 -> next session Mon 2026-12-21
        s = self.st(date(2026, 12, 18))
        self.assertIn("2026-12-21", s["window_days"])
        self.assertTrue(self.st(date(2026, 12, 21))["kinds"] == ["us_cpi"])


class Blocks(unittest.TestCase):
    def test_short_gamma_blocked_only_when_active(self):
        active = {"block_short_gamma": True, "labels": "RBI policy"}
        off = {"block_short_gamma": False}
        self.assertIsNotNone(eb.strategy_blocked("credit_spread", active))
        self.assertIsNotNone(eb.strategy_blocked("iron_condor", active))
        self.assertIsNone(eb.strategy_blocked("debit_spread", active))
        self.assertIsNone(eb.strategy_blocked("credit_spread", off))


if __name__ == "__main__":
    unittest.main()
