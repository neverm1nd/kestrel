"""Capital mode, the Rs 60L cap, drawdown-scaled risk, and the monthly drawdown basis."""
import unittest
from unittest import mock

from core.risk_manager import RiskManager


def rm(capital_cfg=500000, mode="live_kite_margin", cap=6000000, monthly=0.0, live=None):
    r = object.__new__(RiskManager)
    r._config = {"account": {"capital_allocated": capital_cfg}}
    r._risk = {"capital_mode": mode, "max_allocated_capital": cap, "base_risk_pct": 1.0,
               "scaled_risk_pct": 0.5, "drawdown_scale_at_pct": 2.0, "max_risk_per_trade_inr": 10000}
    r.live_capital_provider = (lambda: live) if live is not None else None
    r._get_monthly_pnl = lambda: monthly
    return r


class CapitalTests(unittest.TestCase):
    def test_live_margin_capped_at_60_lakh(self):
        self.assertEqual(rm(live=8000000).effective_capital(), 6000000)

    def test_live_margin_below_cap_used_as_is(self):
        self.assertEqual(rm(live=4500000).effective_capital(), 4500000)

    def test_falls_back_to_configured_capital_without_kite(self):
        self.assertEqual(rm(live=None).effective_capital(), 500000)

    def test_config_mode_ignores_live_value(self):
        self.assertEqual(rm(mode="config", live=4500000).effective_capital(), 500000)

    def test_risk_one_percent_of_capital(self):
        self.assertAlmostEqual(rm(live=6000000).max_risk_per_trade_inr(), 60000)

    def test_risk_halves_when_month_down_over_2_percent(self):
        r = rm(live=6000000, monthly=-150000)        # 2.5% of 60L
        self.assertAlmostEqual(r.max_risk_per_trade_inr(), 30000)

    def test_config_mode_uses_fixed_inr_cap(self):
        self.assertEqual(rm(mode="config").max_risk_per_trade_inr(), 10000)


if __name__ == "__main__":
    unittest.main()
