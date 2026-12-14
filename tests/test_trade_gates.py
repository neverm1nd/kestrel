"""Profit gate net of fees, round-trip fees, the margin buffer, and conviction-tiered risk."""
import unittest

from core import charges, kite_funds
from scanner import risk_scaling as rs
from scanner import trade_engine as te


class ConvictionTiers(unittest.TestCase):
    def test_high_needs_strong_bias_five_factors_three_dte_and_iv_rv_two(self):
        t = rs.conviction_tier(0.60, 3, 2.5, 5, True)
        self.assertEqual((t["tier"], t["risk_pct"]), ("HIGH", 1.50))

    def test_standard_bias_two_dte_iv_rv_one_and_vwap(self):
        t = rs.conviction_tier(0.45, 2, 1.2, 4, True)
        self.assertEqual((t["tier"], t["risk_pct"]), ("STANDARD", 1.00))

    def test_borderline_bias_is_low(self):
        self.assertEqual(rs.conviction_tier(0.30, 3, 2.5, 5, True)["tier"], "LOW")

    def test_zero_or_one_dte_is_low_even_with_strong_bias(self):
        self.assertEqual(rs.conviction_tier(0.60, 1, 2.5, 5, True)["tier"], "LOW")

    def test_strong_bias_without_enough_factors_is_not_high(self):
        self.assertEqual(rs.conviction_tier(0.60, 3, 2.5, 4, True)["tier"], "LOW")

    def test_standard_without_vwap_alignment_is_low(self):
        self.assertEqual(rs.conviction_tier(0.45, 2, 1.2, 4, False)["tier"], "LOW")

    def test_missing_inputs_are_low(self):
        self.assertEqual(rs.conviction_tier(None, None, None, 0, False)["tier"], "LOW")


class Throttle(unittest.TestCase):
    class Risk:
        def __init__(self, pct, base=1.0):
            self._risk = {"capital_mode": "live_kite_margin", "base_risk_pct": base}
            self._pct = pct

        def effective_capital(self):
            return 250000.0

        def current_risk_pct(self):
            return self._pct

    def test_tiers_apply_at_full_base_risk(self):
        self.assertTrue(te._conviction_applies(self.Risk(1.0)))

    def test_drawdown_throttle_overrides_the_tiers(self):
        self.assertFalse(te._conviction_applies(self.Risk(0.5)))

    def test_config_mode_is_not_tiered(self):
        r = self.Risk(1.0)
        r._risk["capital_mode"] = "config"
        self.assertFalse(te._conviction_applies(r))


class ProfitGate(unittest.TestCase):
    def test_clears_all_three_rules(self):
        g = te.profit_gate("credit_spread", max_profit=6000, max_loss=4000, fees=500)
        self.assertIsNone(g["reason"])
        self.assertEqual(g["net_max_profit"], 5500)

    def test_gross_target_under_four_times_fees_is_refused(self):
        g = te.profit_gate("credit_spread", max_profit=1900, max_loss=500, fees=500)
        self.assertIn("4x", g["reason"])

    def test_net_profit_under_2500_is_refused(self):
        g = te.profit_gate("credit_spread", max_profit=2600, max_loss=500, fees=200)
        self.assertIn("Rs 2,500", g["reason"])

    def test_credit_net_rr_under_045_is_refused(self):
        g = te.profit_gate("credit_spread", max_profit=3000, max_loss=9000, fees=100)
        self.assertIn("0.45", g["reason"])

    def test_debit_net_rr_under_140_is_refused(self):
        g = te.profit_gate("debit_spread", max_profit=2600, max_loss=2000, fees=100)
        self.assertIn("1.40", g["reason"])

    def test_debit_net_rr_at_140_passes(self):
        # net 3,400 on net risk 2,100 = 1.62 (passes); net 2,940 on 2,100 = 1.40 exactly
        g = te.profit_gate("debit_spread", max_profit=3040, max_loss=2000, fees=100)
        self.assertIsNone(g["reason"])

    def test_directional_credit_uses_the_credit_threshold(self):
        g = te.profit_gate("directional_credit", max_profit=6000, max_loss=4000, fees=500)
        self.assertIsNone(g["reason"])


class RoundTripFees(unittest.TestCase):
    LEGS = [{"transaction_type": "SELL", "quantity": 75, "price": 100.0},
            {"transaction_type": "BUY", "quantity": 75, "price": 60.0}]

    def test_fees_are_positive_and_equal_the_breakdown_of_two_orders_per_leg(self):
        fees = charges.round_trip_fees(self.LEGS, "NFO")
        turnover = 100 * 75 + 60 * 75
        self.assertGreater(fees, 0)
        self.assertEqual(fees, charges.breakdown(turnover, turnover, 4, "NFO")["total"])

    def test_more_legs_cost_more(self):
        self.assertGreater(charges.round_trip_fees(self.LEGS * 2, "NFO"), charges.round_trip_fees(self.LEGS, "NFO"))


class MarginBuffer(unittest.TestCase):
    def test_unreadable_cash_is_refused(self):
        ok, msg = kite_funds.margin_ok(None, 5000)
        self.assertFalse(ok)
        self.assertIn("could not be read", msg)

    def test_below_115x_is_refused(self):
        ok, msg = kite_funds.margin_ok(5000, 5000)
        self.assertFalse(ok)
        self.assertIn("1.15x", msg)

    def test_exactly_115x_passes(self):
        self.assertEqual(kite_funds.margin_ok(5750, 5000), (True, ""))


if __name__ == "__main__":
    unittest.main()
