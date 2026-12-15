"""Section 1 of the algorithm overhaul: LEVELS fallback off by default, automated picks on indices only,
and a tighter leg-spread limit for stock options."""
import unittest
from datetime import date
from unittest import mock

from scanner import morning_picks as mp
from scanner import trade_quality as tq


class Config(unittest.TestCase):
    def test_defaults_in_trading_plan(self):
        auto = tq.load_plan().get("automation") or {}
        self.assertIs(auto.get("enable_levels_fallback"), False)
        self.assertIs(auto.get("indices_only"), True)


class IndicesOnly(unittest.TestCase):
    def test_stock_ideas_are_dropped_by_default(self):
        ideas = [{"symbol": "NIFTY"}, {"symbol": "RELIANCE"}, {"symbol": "SENSEX"}, {"symbol": "FINNIFTY"}]
        with mock.patch.object(mp, "_automation_flag", return_value=True):
            keep, dropped = mp._automated_only(ideas)
        self.assertEqual([i["symbol"] for i in keep], ["NIFTY", "SENSEX"])
        self.assertEqual(dropped, 2)

    def test_everything_kept_when_flag_off(self):
        ideas = [{"symbol": "RELIANCE"}]
        with mock.patch.object(mp, "_automation_flag", return_value=False):
            keep, dropped = mp._automated_only(ideas)
        self.assertEqual(keep, ideas)
        self.assertEqual(dropped, 0)


class Fallback(unittest.TestCase):
    def _run(self, flag):
        send = mock.Mock()
        rules = mock.Mock(return_value=([], "scan.csv"))
        with mock.patch.object(mp, "report_ideas", return_value=([], None)), \
             mock.patch.object(mp, "rule_ideas", rules), \
             mock.patch.object(mp, "_automation_flag",
                               side_effect=lambda k, d: flag if k == "enable_levels_fallback" else d):
            result = mp.run(kite=None, order_mgr=None, send=send, today=date(2026, 12, 16),
                             force=True, slot="09:30")
        return result, rules, send

    def test_no_levels_ideas_when_fallback_off(self):
        result, rules, _ = self._run(False)
        rules.assert_not_called()
        self.assertIn("LEVELS fallback is off", result["origin"])

    def test_levels_ideas_used_when_fallback_on(self):
        _, rules, _ = self._run(True)
        rules.assert_called_once()


class LegSpread(unittest.TestCase):
    def test_index_keeps_three_percent_limit(self):
        self.assertEqual(tq._leg_spread_limit({"symbol": "NIFTY"}), 3.0)

    def test_stock_options_use_tighter_limit(self):
        self.assertEqual(tq._leg_spread_limit({"symbol": "RELIANCE"}), 1.5)


if __name__ == "__main__":
    unittest.main()
