"""Strategy tag selects the checklist; DTE is tiered; the 0 DTE cutoff is 13:30."""
import unittest

from scanner import playbook
from scanner import trade_engine as te

BASE = {"iv_percentile": 70, "event_risk": False, "days_to_expiry": 5, "risk_ok": True, "risk_reason": "ok",
        "expiry_mode": False, "minutes_now": 600, "spot": 24000, "call_wall": 24300, "put_wall": 23500,
        "max_pain": 23900, "pcr": 0.8, "fii_fut_5d": -5000, "us_change_pct": 0.2}


def names(checks):
    return [c["name"] for c in checks]


class TagTests(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(playbook.strategy_tag(0.1, 2.0), playbook.SELL)
        self.assertEqual(playbook.strategy_tag(0.3, 0.5), playbook.CREDIT)
        self.assertEqual(playbook.strategy_tag(-0.6, -1.0, dte=3), playbook.DEBIT)
        self.assertEqual(playbook.strategy_tag(0.1, -1.0), playbook.CHOP)
        # 0.25 to 0.35 with IV - RV at or below 0 used to fall in a gap. Now it is DEBIT.
        self.assertIsNone(playbook.strategy_tag(0.3, -1.0, dte=3))   # mild bias at 2+ DTE: no debit
        self.assertEqual(playbook.strategy_tag(-0.27, 0.0, dte=0), playbook.DIRECTIONAL_CREDIT)
        self.assertEqual(playbook.strategy_tag(0.3, 0.5), playbook.CREDIT)
        self.assertIsNone(playbook.strategy_tag(None, 1.0))
        self.assertEqual(playbook.strategy_tag(0.6, -1.0, dte=3), playbook.DEBIT)
        self.assertEqual(playbook.strategy_tag(0.6, -1.0, dte=1), playbook.DIRECTIONAL_CREDIT)
        self.assertIsNone(playbook.strategy_tag(0.6, -1.0, dte=None))


class ChecklistTests(unittest.TestCase):
    def test_debit_checks_bias_and_ivp_not_max_pain(self):
        checks = te._side_checks({**BASE, "tag": playbook.DEBIT, "bias": -0.4, "iv_percentile": 40}, "bear")
        n = names(checks)
        self.assertTrue(any(x.startswith("Bias aligned: bearish") for x in n))
        self.assertTrue(any(x.startswith("IV percentile below 60") for x in n))
        self.assertFalse(any(x.startswith("Spot at or above max pain") for x in n))

    def test_credit_checks_ivp_45_and_walls(self):
        checks = te._side_checks({**BASE, "tag": playbook.CREDIT, "bias": 0.1, "iv_percentile": 46}, "bear")
        n = names(checks)
        self.assertTrue(any(x.startswith("IV percentile at or above 45") for x in n))
        self.assertTrue(any(x.startswith("Spot safely inside call and put OI walls") for x in n))

    def test_no_tag_keeps_default_checklist(self):
        n = names(te._side_checks(BASE, "bear"))
        self.assertTrue(any(x.startswith("Spot at or above max pain") for x in n))
        self.assertTrue(any(x.startswith("IV percentile at or above 50") for x in n))


class DteTests(unittest.TestCase):
    def test_two_dte_allowed_and_flagged_as_half_size(self):
        checks = te._side_checks({**BASE, "days_to_expiry": 2}, "bear")
        dte = [c for c in checks if "days to expiry" in c["name"]]
        self.assertEqual(len(dte), 1)
        self.assertTrue(dte[0]["passed"])
        self.assertFalse(dte[0]["hard"])

    def test_one_dte_passes_hard_gate_not_blocked(self):
        checks = te._side_checks({**BASE, "days_to_expiry": 1}, "bear")
        self.assertTrue(all(c["passed"] is not False for c in checks if c["hard"]))

    def test_expiry_cutoff_is_1330(self):
        self.assertEqual(te.EXPIRY_CUTOFF_MINUTES, 13 * 60 + 30)


if __name__ == "__main__":
    unittest.main()
