"""Option chain IV and OI, FII/DII wording and coverage, and news dates."""
import unittest
from datetime import datetime, timezone
from unittest import mock

from scanner import options_chain as oc
from scanner import fii_dii as fd
from scanner import market_feed as mf


class IvTests(unittest.TestCase):
    def test_deep_itm_has_no_iv(self):
        # 19000 call, spot 25900: the price is essentially intrinsic value, so IV can't be solved.
        self.assertIsNone(oc.implied_vol(6900.5, 25900, 19000, 0.05, True))

    def test_normal_atm_iv_is_solved(self):
        price = oc.bs_price(25900, 25900, 0.05, 0.065, 0.15, True)
        iv = oc.implied_vol(price, 25900, 25900, 0.05, True)
        self.assertIsNotNone(iv)
        self.assertAlmostEqual(iv, 15.0, delta=0.1)


class TickTests(unittest.TestCase):
    def test_quote_mode_tick_without_oi_does_not_send_null(self):
        from scanner.live_stream import LiveStream
        s = LiveStream.__new__(LiveStream)
        import threading
        s._lock = threading.Lock()
        s.ticks = {}
        s._on_ticks(None, [{"instrument_token": 1, "last_price": 10.5, "volume_traded": 5}])
        self.assertNotIn("oi", s.ticks[1])
        self.assertEqual(s.ticks[1]["ltp"], 10.5)


class FiiWordingTests(unittest.TestCase):
    def rec(self, fii, dii):
        return [{"date": f"2026-12-{i+1:02d}", "fii_net": f, "dii_net": d} for i, (f, d) in enumerate(zip(fii, dii))]

    def test_streak_is_worded_as_last_session(self):
        a = fd.analyse(self.rec([-500, -400, -300, -200, 50], [300, 250, 200, 150, -80]))
        self.assertEqual(fd._streak_phrase("FII", a["streak"]["fii"]), "FII bought for the last 1 session")
        self.assertEqual(a["streak"]["fii"]["direction"], "buying")

    def test_small_outflow_gives_no_coverage_percentage(self):
        a = fd.analyse(self.rec([-10, -10, -10, -10, -10], [60, 60, 60, 60, 60]))
        self.assertIsNone(a["absorption_pct"])

    def test_large_coverage_is_worded_not_999(self):
        a = fd.analyse(self.rec([-300, -300, -300, -300, -300], [1000, 1000, 1000, 1000, 1000]))
        self.assertGreater(a["absorption_pct"], 300)
        self.assertNotIn("999", a["absorption_text"])
        self.assertIn("far larger", a["absorption_text"])

    def test_partial_coverage_percentage(self):
        a = fd.analyse(self.rec([-400, -400, -400, -400, -400], [100, 100, 100, 100, 100]))
        self.assertEqual(a["absorption_text"], "covering about 25% of the outflow")


class NewsDateTests(unittest.TestCase):
    def test_pubdate_is_seconds_and_published_at_is_ist(self):
        ts = mf._parse_pubdate("Mon, 14 Dec 2026 07:14:00 GMT")
        self.assertGreater(ts, 1.7e9)  # seconds, not milliseconds
        self.assertEqual(datetime.fromtimestamp(ts, mf.IST_TZ).isoformat(timespec="minutes"),
                         "2026-12-14T12:44+05:30")

    def test_unreadable_date_is_zero(self):
        self.assertEqual(mf._parse_pubdate("not a date"), 0.0)


if __name__ == "__main__":
    unittest.main()
