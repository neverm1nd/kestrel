"""Approval window, spot guard, limit-chase prices, leg order and partial-fill decisions."""
import unittest

from scanner import order_rules as r


class TtlTests(unittest.TestCase):
    def test_windows(self):
        self.assertEqual(r.ttl_minutes(5), 10)
        self.assertEqual(r.ttl_minutes(3), 10)
        self.assertEqual(r.ttl_minutes(2), 5)
        self.assertEqual(r.ttl_minutes(1), 5)
        self.assertEqual(r.ttl_minutes(0), 2)
        self.assertEqual(r.ttl_minutes(None), 5)


class SpotGuardTests(unittest.TestCase):
    def test_limits_by_dte(self):
        self.assertEqual(r.spot_limit_pct(3), 0.25)
        self.assertEqual(r.spot_limit_pct(0), 0.15)

    def test_blocks_only_beyond_limit(self):
        self.assertFalse(r.spot_blocked(24000, 24050, 3))   # +0.21%
        self.assertTrue(r.spot_blocked(24000, 24070, 3))    # +0.29%
        self.assertFalse(r.spot_blocked(24000, 24030, 0))   # +0.125% on 0 DTE
        self.assertTrue(r.spot_blocked(24000, 24045, 0))    # +0.19% on 0 DTE

    def test_unknown_spot_blocks(self):
        self.assertTrue(r.spot_blocked(24000, None, 3))
        self.assertTrue(r.spot_blocked(0, 24000, 3))


class ChaseTests(unittest.TestCase):
    def test_buy_steps_up_from_mid(self):
        # bid 100.00, ask 101.00: mid 100.50, spread 1.00, step 0.25
        p = r.chase_prices(100.0, 101.0, "BUY")
        self.assertEqual(p[0], 100.5)
        self.assertEqual(p[1], 100.75)
        self.assertEqual(p[2], 101.0)

    def test_sell_steps_down_from_mid(self):
        p = r.chase_prices(100.0, 101.0, "SELL")
        self.assertEqual(p[0], 100.5)
        self.assertEqual(p[1], 100.25)

    def test_minimum_step(self):
        # spread 0.20: 25% is 0.05, so the 0.10 minimum applies
        p = r.chase_prices(100.0, 100.2, "BUY")
        self.assertAlmostEqual(p[1] - p[0], 0.10, places=6)

    def test_final_retry_capped_at_slippage_limit(self):
        # spread 10: 75% of spread would be 7.5, but 1.5% of mid 100 is 1.5
        p = r.chase_prices(95.0, 105.0, "BUY")
        self.assertLessEqual(p[3] - 100.0, 1.5 + 0.05)

    def test_prices_on_tick(self):
        for price in r.chase_prices(100.13, 100.41, "SELL"):
            self.assertAlmostEqual(price / 0.05, round(price / 0.05))

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            r.chase_prices(0, 10, "BUY")
        with self.assertRaises(ValueError):
            r.chase_prices(10, 9, "BUY")
        with self.assertRaises(ValueError):
            r.chase_prices(9, 10, "HOLD")


class LegOrderTests(unittest.TestCase):
    def test_buys_before_sells(self):
        legs = [{"transaction_type": "SELL", "tradingsymbol": "S"},
                {"transaction_type": "BUY", "tradingsymbol": "H"}]
        self.assertEqual([l["tradingsymbol"] for l in r.leg_order(legs)], ["H", "S"])


class PartialTests(unittest.TestCase):
    def test_hedge_only_needs_decision(self):
        self.assertEqual(r.partial_action(True, False), "alert_force_or_square_hedge")

    def test_no_action_otherwise(self):
        self.assertIsNone(r.partial_action(True, True))
        self.assertIsNone(r.partial_action(False, False))
        self.assertIsNone(r.partial_action(False, True))


if __name__ == "__main__":
    unittest.main()
