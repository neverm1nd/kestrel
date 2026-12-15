"""Section 3 of the algorithm overhaul: day type, opening gap and VIX velocity as hard entry gates."""
import unittest

import numpy as np

from scanner import trade_quality as tq

CREDIT = "Bull put spread"
DEBIT = "Bull call spread"


def idea(strategy, band=None, gap=None, roc=None, symbol="NIFTY"):
    return {"strategy": strategy, "symbol": symbol, "day_band": band, "gap_pct": gap, "vix_roc_5d": roc}


class CreditGates(unittest.TestCase):
    def test_wide_day_blocks_credit(self):
        self.assertIn("WIDE", tq.day_gate(idea(CREDIT, band="wide")))

    def test_big_gap_blocks_credit_either_way(self):
        self.assertIsNotNone(tq.day_gate(idea(CREDIT, gap=1.2)))
        self.assertIsNotNone(tq.day_gate(idea(CREDIT, gap=-1.0)))

    def test_small_gap_does_not_block(self):
        self.assertIsNone(tq.day_gate(idea(CREDIT, gap=0.9)))

    def test_severe_vix_rise_blocks_credit(self):
        self.assertIsNotNone(tq.day_gate(idea(CREDIT, roc=26.0)))

    def test_moderate_vix_rise_does_not_block(self):
        self.assertIsNone(tq.day_gate(idea(CREDIT, roc=20.0)))

    def test_iron_condor_is_credit(self):
        self.assertIsNotNone(tq.day_gate(idea("Iron condor", band="wide")))


class DebitGates(unittest.TestCase):
    def test_quiet_day_blocks_debit(self):
        self.assertIn("QUIET", tq.day_gate(idea(DEBIT, band="quiet")))

    def test_normal_and_wide_days_allow_debit(self):
        self.assertIsNone(tq.day_gate(idea(DEBIT, band="normal")))
        self.assertIsNone(tq.day_gate(idea(DEBIT, band="wide")))

    def test_debit_ignores_gap_and_vix_rules(self):
        self.assertIsNone(tq.day_gate(idea(DEBIT, gap=3.0, roc=40.0)))


class Unknown(unittest.TestCase):
    def test_missing_fields_never_block(self):
        self.assertIsNone(tq.day_gate({"strategy": CREDIT}))
        self.assertIsNone(tq.day_gate({"strategy": "Something else", "day_band": "wide"}))


class VixVelocity(unittest.TestCase):
    def test_five_day_change_in_percent(self):
        closes = np.array([10.0, 10, 10, 10, 10, 12.5])
        self.assertAlmostEqual(tq.vix_roc_5d(closes), 25.0)

    def test_flat_vix(self):
        self.assertEqual(tq.vix_roc_5d(np.full(8, 14.0)), 0.0)

    def test_not_enough_history(self):
        self.assertIsNone(tq.vix_roc_5d(np.array([14.0, 15.0])))
        self.assertIsNone(tq.vix_roc_5d(None))


if __name__ == "__main__":
    unittest.main()
