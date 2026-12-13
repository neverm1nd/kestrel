"""Profit lock, gamma guard, drawdown scaling, streak pause, and index selection."""
import unittest
from datetime import datetime

from scanner import index_select as ix
from scanner import profit_lock as pl
from scanner import risk_scaling as rs


class ProfitLockTests(unittest.TestCase):
    def test_breakeven_at_35_percent(self):
        self.assertIsNone(pl.locked_profit(3400, 10000))
        self.assertEqual(pl.locked_profit(3500, 10000), 0.0)

    def test_trail_at_50_percent_locks_25(self):
        self.assertEqual(pl.locked_profit(5000, 10000), 2500)

    def test_stop_never_moves_back(self):
        lock = pl.next_lock(None, 6000, 10000)       # 2500 locked
        self.assertEqual(lock, 2500)
        self.assertEqual(pl.next_lock(lock, 3600, 10000), 2500)   # pnl fell back: lock kept

    def test_no_max_profit_no_lock(self):
        self.assertIsNone(pl.locked_profit(5000, 0))


class GammaTests(unittest.TestCase):
    def test_fires_after_1300_within_0_20_percent(self):
        self.assertTrue(pl.gamma_exit(25000, [25040], 0, 13 * 60 + 5))     # 0.16% away
        self.assertFalse(pl.gamma_exit(25000, [25100], 0, 13 * 60 + 5))    # 0.4% away

    def test_not_before_1300_or_beyond_1_dte(self):
        self.assertFalse(pl.gamma_exit(25000, [25040], 0, 12 * 60 + 59))
        self.assertFalse(pl.gamma_exit(25000, [25040], 2, 14 * 60))

    def test_uses_nearest_short_strike(self):
        self.assertTrue(pl.gamma_exit(25000, [24000, 25030], 1, 14 * 60))


class RiskScalingTests(unittest.TestCase):
    def test_risk_halves_above_2_percent_monthly_drawdown(self):
        self.assertEqual(rs.risk_pct(1.5), 1.0)
        self.assertEqual(rs.risk_pct(2.5), 0.5)

    def test_monthly_drawdown(self):
        self.assertAlmostEqual(rs.monthly_drawdown_pct(-150000, 59.7e5), 2.51, places=2)
        self.assertEqual(rs.monthly_drawdown_pct(20000, 59.7e5), 0.0)

    def test_three_losses_pause_24h(self):
        t = datetime(2026, 12, 14, 10, 0)
        closed = [(datetime(2026, 12, 14, 9, 0), -100), (datetime(2026, 12, 14, 9, 30), -50),
                  (datetime(2026, 12, 14, 10, 0), -200)]
        self.assertEqual(rs.streak_pause_until(closed, datetime(2026, 12, 14, 11, 0)), datetime(2026, 12, 15, 10, 0))
        self.assertIsNone(rs.streak_pause_until(closed, datetime(2026, 12, 15, 10, 0)))

    def test_a_win_breaks_the_streak(self):
        closed = [(datetime(2026, 12, 14, 9, 0), -100), (datetime(2026, 12, 14, 9, 30), 50),
                  (datetime(2026, 12, 14, 10, 0), -200)]
        self.assertIsNone(rs.streak_pause_until(closed, datetime(2026, 12, 14, 11, 0)))


class IndexSelectTests(unittest.TestCase):
    rows = [{"name": "NIFTY", "intraday_pct": 0.8, "iv_rv": 2.0},
            {"name": "BANKNIFTY", "intraday_pct": 1.4, "iv_rv": None},
            {"name": "SENSEX", "intraday_pct": -0.3, "iv_rv": 3.5}]

    def test_bullish_strongest_bearish_weakest(self):
        self.assertEqual(ix.pick_index(self.rows, "bullish"), "BANKNIFTY")
        self.assertEqual(ix.pick_index(self.rows, "bearish"), "SENSEX")

    def test_neutral_highest_iv_rv_skipping_missing(self):
        self.assertEqual(ix.pick_index(self.rows, "neutral"), "SENSEX")

    def test_nothing_usable(self):
        self.assertIsNone(ix.pick_index([{"name": "X", "intraday_pct": None, "iv_rv": None}], "bullish"))


if __name__ == "__main__":
    unittest.main()
