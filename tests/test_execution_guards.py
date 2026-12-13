"""Execution window, VIX spike guard and freeze-quantity slicing."""
import unittest

from scanner import order_rules as r


class WindowTests(unittest.TestCase):
    def test_bounds(self):
        self.assertFalse(r.in_execution_window(9 * 60 + 24))
        self.assertTrue(r.in_execution_window(9 * 60 + 25))
        self.assertTrue(r.in_execution_window(15 * 60 + 15))
        self.assertFalse(r.in_execution_window(15 * 60 + 16))


class VixTests(unittest.TestCase):
    def test_change(self):
        self.assertAlmostEqual(r.vix_change_pct(16.2, 15.0), 8.0)
        self.assertIsNone(r.vix_change_pct(None, 15.0))
        self.assertIsNone(r.vix_change_pct(16.0, 0))

    def test_short_premium_blocked_at_8_percent(self):
        self.assertTrue(r.short_premium_blocked("credit_spread", 8.0))
        self.assertTrue(r.short_premium_blocked("iron_condor", 9.5))
        self.assertFalse(r.short_premium_blocked("credit_spread", 7.9))

    def test_unknown_vix_blocks_short_premium_only(self):
        self.assertTrue(r.short_premium_blocked("credit_spread", None))
        self.assertFalse(r.short_premium_blocked("debit_spread", 20.0))


class FreezeTests(unittest.TestCase):
    def test_limits(self):
        self.assertEqual(r.freeze_qty("NIFTY"), 1800)
        self.assertEqual(r.freeze_qty("banknifty"), 600)
        self.assertIsNone(r.freeze_qty("SENSEX"))

    def test_slices(self):
        self.assertEqual(r.slice_batches(1800, 1800), [1800])
        self.assertEqual(r.slice_batches(3900, 1800), [1800, 1800, 300])
        self.assertEqual(r.slice_batches(1200, None), [1200])
        self.assertEqual(r.slice_batches(0, 1800), [])
        self.assertEqual(sum(r.slice_batches(3900, 1800)), 3900)


if __name__ == "__main__":
    unittest.main()
