"""The per-trade validator uses the same limit the engine sizes to: a Rs 14.5k trade passes in live mode."""
import unittest
from unittest import mock

from core.risk_manager import RiskManager


def rm(mode, monthly=0.0, live=6000000):
    r = object.__new__(RiskManager)
    r._config = {"account": {"capital_allocated": 500000}}
    r._risk = {"capital_mode": mode, "max_allocated_capital": 6000000, "base_risk_pct": 1.0,
               "scaled_risk_pct": 0.5, "drawdown_scale_at_pct": 2.0, "max_risk_per_trade_inr": 10000,
               "max_risk_per_trade_pct": 2, "max_lots_per_position": 10}
    r._capital = 500000
    r.live_capital_provider = lambda: live
    r._get_monthly_pnl = lambda: monthly
    r._get_drawdown_pct = lambda: 0.0
    r._dd_levels = lambda: (10, 5, 15)
    return r


class ValidateTests(unittest.TestCase):
    def test_live_mode_passes_14k_trade(self):
        out = rm("live_kite_margin").validate_trade("bull_put_spread", 14488, 1)
        self.assertTrue(out["valid"], out["issues"])

    def test_live_mode_blocks_above_one_percent(self):
        out = rm("live_kite_margin").validate_trade("bull_put_spread", 70000, 1)
        self.assertFalse(out["valid"])

    def test_live_mode_halves_limit_after_drawdown(self):
        out = rm("live_kite_margin", monthly=-150000).validate_trade("bull_put_spread", 40000, 1)
        self.assertFalse(out["valid"])

    def test_config_mode_unchanged(self):
        out = rm("config").validate_trade("bull_put_spread", 14488, 1)
        self.assertFalse(out["valid"])


if __name__ == "__main__":
    unittest.main()
