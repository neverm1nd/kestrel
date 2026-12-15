"""Section 4 of the algorithm overhaul: the initial stop needs longer confirmation, a wide quote is not a
reliable price, and two 15-minute closes beyond the wrong-if level exit the spread during the session."""
import unittest
from datetime import datetime

from scanner import trail_stop as ts


class IntradayInvalidation(unittest.TestCase):
    def test_two_closes_below_the_level_exit(self):
        rec = {"invalid_below": 100.0}
        self.assertIn("below", ts.two_closes_beyond([{"close": 101}, {"close": 99}, {"close": 98}], rec))

    def test_one_close_is_not_enough(self):
        rec = {"invalid_below": 100.0}
        self.assertIsNone(ts.two_closes_beyond([{"close": 101}, {"close": 101}, {"close": 99}], rec))

    def test_two_closes_above_the_level_exit(self):
        rec = {"invalid_above": 200.0}
        self.assertIn("above", ts.two_closes_beyond([{"close": 190}, {"close": 201}, {"close": 202}], rec))

    def test_no_level_or_no_candles(self):
        self.assertIsNone(ts.two_closes_beyond([{"close": 1}, {"close": 1}], {}))
        self.assertIsNone(ts.two_closes_beyond([{"close": 1}], {"invalid_below": 100}))


class WideQuote(unittest.TestCase):
    def test_wide_leg_is_flagged(self):
        self.assertTrue(ts.wide_quote({"A": {"bid": 100.0, "ask": 110.0}}))      # 10 on mid 105 = 9.5%

    def test_tight_book_is_fine(self):
        self.assertFalse(ts.wide_quote({"A": {"bid": 100.0, "ask": 101.0}}))     # about 1%

    def test_missing_side_is_not_judged(self):
        self.assertFalse(ts.wide_quote({"A": {"bid": None, "ask": 110.0}}))


class Confirmation(unittest.TestCase):
    def test_initial_stop_needs_five_minutes_and_five_checks(self):
        self.assertEqual(ts.INITIAL_CONFIRM_SEC, 300)
        self.assertEqual(ts.INITIAL_CONFIRMATIONS, 5)

    def test_ladder_stops_keep_the_old_confirmation(self):
        self.assertEqual(ts.CONFIRMATIONS, 2)
        self.assertEqual(ts.CONFIRM_GAP_SEC, 60)


class Candles(unittest.TestCase):
    class Kite:
        def ltp(self, keys):
            return {keys[0]: {"instrument_token": 256265}}

        def historical_data(self, token, start, end, interval):
            return [{"date": datetime(2026, 12, 16, 9, 15), "close": 1.0},
                    {"date": datetime(2026, 12, 16, 9, 30), "close": 2.0},
                    {"date": datetime(2026, 12, 16, 9, 45), "close": 3.0}]

    def test_only_closed_candles_are_used(self):
        now = datetime(2026, 12, 16, 9, 50)            # 9:45 candle is still forming
        got = ts._candles15(self.Kite(), "NSE:NIFTY 50", now)
        self.assertEqual([c["close"] for c in got], [1.0, 2.0])

    def test_no_key_means_no_candles(self):
        self.assertEqual(ts._candles15(self.Kite(), None, datetime(2026, 12, 16, 10, 0)), [])


if __name__ == "__main__":
    unittest.main()
