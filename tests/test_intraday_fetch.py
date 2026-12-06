"""Minute-candle download: chunking, stopping at the archive start, resuming, IST timestamps."""
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from levels import intraday

IST = timezone(timedelta(hours=5, minutes=30))


class FakeKite:
    def __init__(self, first_day):
        self.first, self.calls = first_day, []

    def historical_data(self, token, a, b, interval):
        assert interval == "minute" and (b - a).days <= 60
        self.calls.append((a.date(), b.date()))
        out, d = [], max(a.date(), self.first)
        while d <= b.date():
            if d.weekday() < 5:
                for m in (0, 1):
                    out.append({"date": datetime(d.year, d.month, d.day, 9, 15 + m, tzinfo=IST),
                                "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 0})
            d += timedelta(days=1)
        return out


class Fetch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(intraday, "DIR", Path(self.dir.name))
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.dir.cleanup()

    def test_backfill_stops_at_archive_start_then_resumes(self):
        k = FakeKite(date(2026, 6, 1))
        msg = intraday.update(k, "NIFTY", 1, date(2016, 1, 1), today=date(2026, 12, 4), sleep=lambda s: None, log=lambda m: None)
        self.assertTrue(msg.startswith("ok"))
        df = intraday.load("NIFTY")
        self.assertEqual(df.index[0], datetime(2026, 6, 1, 9, 15))          # IST, naive
        self.assertEqual(df.index[-1].date(), date(2026, 12, 4))
        self.assertLess(len(k.calls), 8)                                    # stopped after 3 empty chunks
        k2 = FakeKite(date(2026, 6, 1))
        intraday.update(k2, "NIFTY", 1, date(2016, 1, 1), today=date(2026, 12, 8), sleep=lambda s: None, log=lambda m: None)
        self.assertEqual(len(k2.calls), 1)                                  # only the new days
        self.assertEqual(intraday.load("NIFTY").index[-1].date(), date(2026, 12, 8))
        self.assertFalse(intraday.load("NIFTY").index.duplicated().any())


if __name__ == "__main__":
    unittest.main()
