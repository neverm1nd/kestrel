"""Directional credit: strike choice (further of 1-SD and 15% touch), touch lookup, and the tag routing."""
import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from scanner import directional_credit as dc
from scanner import playbook

IST = ZoneInfo("Asia/Kolkata")


def row(d, pc, pp):
    return {"distance_pct": d, "call_strike": 0, "put_strike": 0, "p_touch_up": pc, "p_touch_down": pp}


class Plan(unittest.TestCase):
    def test_bear_takes_the_further_call_level(self):
        # spot 25000, 1-SD 150 -> 25150; touch 25300 further out: short call at 25300
        p = dc.plan(25000, 150, 25300, "bear", 50)
        self.assertEqual(p["short_strike"], 25300)
        self.assertEqual(p["basis"], "15% touch strike")

    def test_bear_sd_further_than_touch(self):
        p = dc.plan(25000, 300, 25100, "bear", 50)   # 1-SD 25300 beyond touch 25100
        self.assertEqual(p["short_strike"], 25300)
        self.assertEqual(p["basis"], "1-SD expected move")

    def test_bull_takes_the_further_put_level(self):
        p = dc.plan(25000, 150, 24700, "bull", 50)   # put touch 24700 further below than 1-SD 24850
        self.assertEqual(p["short_strike"], 24700)
        self.assertEqual(p["basis"], "15% touch strike")

    def test_rounds_away_from_spot_to_a_listed_strike(self):
        self.assertEqual(dc.plan(25000, 120, None, "bear", 50)["short_strike"], 25150)   # 25120 up to 25150
        self.assertEqual(dc.plan(25000, 120, None, "bull", 50)["short_strike"], 24850)   # 24880 down to 24850

    def test_touch_unavailable_falls_back_to_1sd(self):
        p = dc.plan(25000, 150, None, "bear", 50)
        self.assertEqual(p["basis"], "1-SD expected move")

    def test_nothing_available_is_an_error(self):
        self.assertIn("error", dc.plan(25000, None, None, "bear", 50))


class Touch(unittest.TestCase):
    def test_first_distance_at_or_below_15_percent(self):
        recs = [row(0.5, 0.40, 0.4), row(1.0, 0.22, 0.2), row(1.5, 0.15, 0.1), row(2.0, 0.05, 0.02)]
        for r, (c, p) in zip(recs, [(25125, 24875), (25250, 24750), (25375, 24625), (25500, 24500)]):
            r["call_strike"], r["put_strike"] = c, p
        self.assertEqual(dc.touch_strike(recs, "bear"), 25375)   # 1.5% is the first at 15% or less
        self.assertEqual(dc.touch_strike(recs, "bull"), 24625)   # put side: 0.2 at 1.0%, 0.1 at 1.5%

    def test_none_when_never_low_enough(self):
        self.assertIsNone(dc.touch_strike([row(1.0, 0.5, 0.5)], "bear"))


class ExpectedMove(unittest.TestCase):
    def test_one_sd_scales_with_time(self):
        now = datetime(2026, 12, 15, 10, 0, tzinfo=IST)
        one_day = dc.expected_move(25000, 15.0, date(2026, 12, 16), now)
        two_days = dc.expected_move(25000, 15.0, date(2026, 12, 17), now)
        self.assertGreater(two_days, one_day)
        self.assertGreater(one_day, 0)

    def test_none_without_iv(self):
        self.assertIsNone(dc.expected_move(25000, None, date(2026, 12, 16), datetime(2026, 12, 15, tzinfo=IST)))


class TagRouting(unittest.TestCase):
    def test_zero_to_one_dte_bias_routes_to_directional_credit(self):
        self.assertEqual(playbook.strategy_tag(-0.3, -1.0, 0), playbook.DIRECTIONAL_CREDIT)
        self.assertEqual(playbook.strategy_tag(0.4, -1.0, 1), playbook.DIRECTIONAL_CREDIT)

    def test_debit_never_on_zero_one_dte(self):
        self.assertNotEqual(playbook.strategy_tag(0.9, -1.0, 1), playbook.DEBIT)


if __name__ == "__main__":
    unittest.main()
