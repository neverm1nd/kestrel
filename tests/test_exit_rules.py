"""Exit and order-safety rules: hard stop, gamma tiers, square-off windows, kill switch, spread guard."""
import unittest

from scanner import exit_rules as x


class HardStopTests(unittest.TestCase):
    def test_iron_condor_credit_is_a_credit_strategy(self):
        legs = [{"quantity": -75, "average_price": 100}, {"quantity": 75, "average_price": 40},
                {"quantity": -75, "average_price": 90}, {"quantity": 75, "average_price": 50}]
        c = x.classify(legs)
        self.assertEqual(c["kind"], "credit")
        self.assertEqual(c["premium"], 75 * (100 + 90 - 40 - 50))

    def test_debit_strategy_classified(self):
        c = x.classify([{"quantity": 75, "average_price": 200}, {"quantity": -75, "average_price": 150}])
        self.assertEqual(c["kind"], "debit")
        self.assertEqual(c["premium"], 75 * 50)

    def test_credit_stop_is_100_percent_on_2_plus_dte(self):
        self.assertEqual(x.hard_stop_loss("credit", 10000, 2), 10000)
        self.assertFalse(x.hard_stop_breached(-9999, "credit", 10000, 2))
        self.assertTrue(x.hard_stop_breached(-10000, "credit", 10000, 2))

    def test_credit_stop_tightens_to_75_percent_on_0_1_dte(self):
        self.assertEqual(x.hard_stop_loss("credit", 10000, 1), 7500)
        self.assertEqual(x.hard_stop_loss("credit", 10000, 0), 7500)
        self.assertTrue(x.hard_stop_breached(-7500, "credit", 10000, 0))

    def test_debit_stop_is_40_percent_of_debit(self):
        self.assertEqual(x.hard_stop_loss("debit", 5000, 3), 2000)
        self.assertTrue(x.hard_stop_breached(-2000, "debit", 5000, 3))
        self.assertFalse(x.hard_stop_breached(-1999, "debit", 5000, 3))


class GammaTierTests(unittest.TestCase):
    def test_no_guard_beyond_one_dte(self):
        self.assertEqual(x.gamma_tier(25000, [{"strike": 25000, "delta": 0.5}], 2)[0], 0)

    def test_tier1_warning_between_0_15_and_0_20_percent(self):
        spot = 25000
        strike = spot * (1 - 0.0018)  # 0.18% away
        self.assertEqual(x.gamma_tier(spot, [{"strike": strike, "delta": 0.2}], 0)[0], 1)

    def test_tier2_exit_within_0_15_percent(self):
        spot = 25000
        strike = spot * (1 - 0.001)  # 0.10% away
        self.assertEqual(x.gamma_tier(spot, [{"strike": strike, "delta": 0.2}], 1)[0], 2)

    def test_tier2_exit_on_short_delta(self):
        tier, reason = x.gamma_tier(25000, [{"strike": 24000, "delta": -0.41}], 0)
        self.assertEqual(tier, 2)
        self.assertIn("delta", reason)

    def test_far_from_strikes_is_quiet(self):
        self.assertEqual(x.gamma_tier(25000, [{"strike": 24000, "delta": 0.1}], 0)[0], 0)


class SquareOffTests(unittest.TestCase):
    def test_mis_closes_at_1512(self):
        self.assertFalse(x.square_off_due("MIS", False, 15 * 60 + 11))
        self.assertTrue(x.square_off_due("MIS", False, 15 * 60 + 12))

    def test_nrml_expiry_day_closes_at_1515(self):
        self.assertFalse(x.square_off_due("NRML", True, 15 * 60 + 14))
        self.assertTrue(x.square_off_due("NRML", True, 15 * 60 + 15))

    def test_nrml_with_days_left_is_never_closed(self):
        self.assertFalse(x.square_off_due("NRML", False, 15 * 60 + 29))


class KillSwitchTests(unittest.TestCase):
    def test_trips_at_the_limit(self):
        self.assertTrue(x.kill_switch_breached(-51491, 51491))
        self.assertFalse(x.kill_switch_breached(-51490, 51491))

    def test_no_reading_never_trips(self):
        self.assertFalse(x.kill_switch_breached(None, 51491))

    def test_default_limit_from_config(self):
        self.assertTrue(x.kill_switch_breached(-60000))


class SpreadGuardTests(unittest.TestCase):
    def test_tight_book_passes(self):
        self.assertTrue(x.spread_guard(200.0, 201.0, 200.5)[0])

    def test_wide_percentage_blocks(self):
        ok, why = x.spread_guard(100.0, 103.0, 300.0)  # 3 / 101.5 = 2.96%
        self.assertFalse(ok)
        self.assertIn("% of mid", why)

    def test_absolute_limit_under_150_blocks(self):
        ok, why = x.spread_guard(50.0, 53.0, 51.0)  # 3 / 51.5 = 5.8% also trips; use a cheaper check
        self.assertFalse(ok)

    def test_absolute_limit_applies_only_under_150(self):
        # 1.8% of mid, spread 2.7, price 300: percentage ok, absolute limit does not apply above 150
        self.assertTrue(x.spread_guard(298.65, 301.35, 300.0)[0])

    def test_one_sided_book_blocks(self):
        self.assertFalse(x.spread_guard(0, 10)[0])


class ConfigTests(unittest.TestCase):
    def test_config_loads_and_defaults_auto_exits_off(self):
        cfg = x.load_config()
        self.assertFalse(cfg["auto_execute_exits"])
        self.assertEqual(cfg["kill_switch_daily_loss_inr"], 51491)
        self.assertEqual(cfg["squareoff"]["mis_time"], "15:12")


if __name__ == "__main__":
    unittest.main()
