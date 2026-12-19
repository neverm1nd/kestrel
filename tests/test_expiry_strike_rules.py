import math
import unittest

from scanner import expiry_strike_rules as r


class ExpectedMove(unittest.TestCase):
    def test_one_sigma_matches_formula(self):
        # 22000 spot, VIX 15, 1 day (1440 minutes) left
        expected = 22000 * 0.15 * math.sqrt(1440 / (365 * 24 * 60))
        self.assertAlmostEqual(r.expected_move(22000, 15, 1440), expected)

    def test_missing_inputs_return_none(self):
        self.assertIsNone(r.expected_move(22000, None, 1440))
        self.assertIsNone(r.expected_move(22000, 15, 0))
        self.assertIsNone(r.expected_move(0, 15, 1440))


class Bands(unittest.TestCase):
    def test_delta_band_edges(self):
        self.assertTrue(r.in_delta_band(0.12))
        self.assertTrue(r.in_delta_band(0.15))
        self.assertFalse(r.in_delta_band(0.119))
        self.assertFalse(r.in_delta_band(0.16))
        self.assertFalse(r.in_delta_band(None))

    def test_move_band_is_one_to_one_and_a_half_sigma_on_correct_side(self):
        sigma = 100.0
        self.assertTrue(r.in_move_band(22100, 22000, sigma, is_call=True))   # 1.0 sigma above
        self.assertTrue(r.in_move_band(21850, 22000, sigma, is_call=False))  # 1.5 sigma below
        self.assertFalse(r.in_move_band(22090, 22000, sigma, is_call=True))  # 0.9 sigma
        self.assertFalse(r.in_move_band(22160, 22000, sigma, is_call=True))  # 1.6 sigma
        self.assertFalse(r.in_move_band(21900, 22000, sigma, is_call=True))  # wrong side for a call


class Select(unittest.TestCase):
    def setUp(self):
        # sigma for spot 22000, VIX 15, 1440 min is roughly 0.15*22000*sqrt(1/365) ~ 172
        self.rows = [
            {"strike": 22100, "abs_delta": 0.30},   # too close in delta
            {"strike": 22200, "abs_delta": 0.14},   # ~1.16 sigma: passes both
            {"strike": 22300, "abs_delta": 0.13},   # ~1.74 sigma: outside move band
            {"strike": 22180, "abs_delta": 0.145},  # ~1.05 sigma: passes both, higher delta
        ]

    def test_picks_highest_delta_that_passes_both(self):
        pick = r.select_short(self.rows, 22000, 15, 1440, is_call=True)
        self.assertEqual(pick["strike"], 22180)

    def test_returns_none_when_nothing_passes(self):
        self.assertIsNone(r.select_short(self.rows[:1], 22000, 15, 1440, is_call=True))

    def test_rejection_reason_names_the_failing_rule(self):
        only_far = [{"strike": 22300, "abs_delta": 0.13}]
        self.assertIn("sigma", r.explain_rejection(only_far, 22000, 15, 1440, is_call=True))
        no_delta = [{"strike": 22200, "abs_delta": 0.30}]
        self.assertIn("delta", r.explain_rejection(no_delta, 22000, 15, 1440, is_call=True))


if __name__ == "__main__":
    unittest.main()


class Shadow(unittest.TestCase):
    def test_reports_each_short_leg_without_blocking(self):
        legs = [{"strike": 22200, "is_call": True, "iv": 15.0}]
        rep = r.shadow_report(legs, 22000, 15, 1440)
        self.assertEqual(len(rep["legs"]), 1)
        self.assertIn("would_pass", rep)
        self.assertIsNotNone(rep["legs"][0]["abs_delta"])

    def test_missing_iv_is_reported_as_not_passing(self):
        rep = r.shadow_report([{"strike": 22200, "is_call": True, "iv": None}], 22000, 15, 1440)
        self.assertFalse(rep["would_pass"])
        self.assertIsNone(rep["legs"][0]["abs_delta"])

    def test_empty_legs_do_not_pass(self):
        self.assertFalse(r.shadow_report([], 22000, 15, 1440)["would_pass"])
