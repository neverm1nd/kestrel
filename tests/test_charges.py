"""Estimated option charges from turnover."""
import unittest

from core import charges


class Estimate(unittest.TestCase):
    def test_zero_turnover_costs_nothing(self):
        self.assertEqual(charges.estimate(0, 0, 0)["total"], 0.0)

    def test_short_straddle_leg_pair_with_one_order_each(self):
        # Sell 75 @ 100 = 7500 sell value; buy back 75 @ 60 = 4500 buy value. Two orders.
        c = charges.estimate(buy_value=4500, sell_value=7500, n_orders=2)
        self.assertAlmostEqual(c["brokerage"], 3.6, places=2)        # 2 orders of Rs 6,000: 0.03% each = Rs 1.80
        self.assertAlmostEqual(c["stt"], 11.25, places=2)            # 0.15% of sell-side premium (from 1 Apr 2026)
        self.assertEqual(c["stamp"], 0.14)                           # 0.003% of buy-side value
        self.assertAlmostEqual(c["exchange"], 12000 * 0.0003503, places=2)
        self.assertAlmostEqual(c["gst"], round(0.18 * (c["brokerage"] + c["exchange"] + 0.01), 2), places=2)
        self.assertAlmostEqual(c["total"], round(sum(v for k, v in c.items() if k != "total"), 2), places=2)

    def test_brokerage_cap_applies_on_large_orders(self):
        # Turnover of 1,00,000 per order: 0.03% is 30, capped at 20 per order.
        self.assertEqual(charges.estimate(50000, 50000, 1)["brokerage"], 20.0)

    def test_small_order_brokerage_is_percentage(self):
        self.assertAlmostEqual(charges.estimate(1000, 1000, 1)["brokerage"], 0.6, places=2)

    def test_bse_uses_its_own_exchange_rate(self):
        self.assertAlmostEqual(charges.estimate(1000, 1000, 1, "BFO")["exchange"], 0.65, places=2)


if __name__ == "__main__":
    unittest.main()
