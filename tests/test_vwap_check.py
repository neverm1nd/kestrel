"""Futures VWAP as the 4th directional check: 3 of 4 when the reading is there, 2 of 3 when it is not."""
import unittest

from scanner import playbook, trade_engine as te


def base(**kw):
    d = {"spot": 25000, "call_wall": 25500, "put_wall": 24500, "max_pain": 25000, "pcr": 0.8,
         "fii_fut_5d": -500, "iv_percentile": 30, "bias": -0.6, "tag": playbook.DEBIT,
         "wall_buffer": 0.005, "event_risk": False, "us_change_pct": -0.2, "days_to_expiry": 3,
         "expiry_mode": False, "minutes_now": 600, "risk_ok": True, "risk_reason": "",
         "vwap_side": None, "vwap_pct": None}
    d.update(kw)
    return d


def filler():
    """Three passing non-directional checks, so the overall minimum of 5 is met."""
    return [{"name": f"f{i}", "passed": True, "hard": False, "directional": False} for i in range(3)]


def directional(checks):
    return [c for c in checks if c.get("directional")]


class VwapCheck(unittest.TestCase):
    def test_added_as_fourth_check_when_available(self):
        checks = te._side_checks(base(vwap_side="below VWAP", vwap_pct=-0.3), "bear")
        names = [c["name"] for c in directional(checks)]
        self.assertEqual(len(names), 4)
        self.assertTrue(any("VWAP" in n for n in names))

    def test_bearish_passes_when_below_vwap(self):
        checks = te._side_checks(base(vwap_side="below VWAP", vwap_pct=-0.3), "bear")
        v = [c for c in checks if "VWAP" in c["name"]][0]
        self.assertTrue(v["passed"])

    def test_bullish_fails_when_below_vwap(self):
        checks = te._side_checks(base(vwap_side="below VWAP", vwap_pct=-0.3), "bull")
        v = [c for c in checks if "VWAP" in c["name"]][0]
        self.assertFalse(v["passed"])

    def test_absent_when_no_reading(self):
        checks = te._side_checks(base(vwap_side=None), "bear")
        self.assertFalse(any("VWAP" in c["name"] for c in checks))

    def test_three_of_four_required_with_vwap(self):
        checks = filler() + [{"name": "a", "passed": True, "hard": False, "directional": True},
                             {"name": "b", "passed": True, "hard": False, "directional": True},
                             {"name": "c", "passed": False, "hard": False, "directional": True},
                             {"name": "v", "passed": False, "hard": False, "directional": True}]
        self.assertIn("need 3", te._score(checks)["reason"])
        self.assertEqual(te._score(checks)["verdict"], "NO_TRADE")
        checks[-1]["passed"] = True          # three of four: passes the directional rule
        self.assertEqual(te._score(checks)["verdict"], "SUGGEST")   # 2 of 3 directional is enough without VWAP
        self.assertEqual(te._score(checks)["directional_passed"], 3)

    def test_two_of_three_still_enough_without_vwap(self):
        checks = filler() + [{"name": "a", "passed": True, "hard": False, "directional": True},
                             {"name": "b", "passed": True, "hard": False, "directional": True},
                             {"name": "c", "passed": False, "hard": False, "directional": True}]
        self.assertEqual(te._score(checks)["verdict"], "SUGGEST")


if __name__ == "__main__":
    unittest.main()
