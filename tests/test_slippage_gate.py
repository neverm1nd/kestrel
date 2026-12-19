"""Round-trip spread cost gate: blocks when the spread takes more than cost_pct_of_profit of the planned profit."""
import unittest
from types import SimpleNamespace
from unittest import mock

from scanner import order_rules as rules


class Pure(unittest.TestCase):
    def test_within_budget_passes(self):
        self.assertTrue(rules.spread_cost_ok(1500, 10000, 20)[0])

    def test_over_budget_blocks_with_reason(self):
        ok, why = rules.spread_cost_ok(2500, 10000, 20)
        self.assertFalse(ok)
        self.assertIn("over 20%", why)

    def test_no_planned_profit_blocks(self):
        self.assertFalse(rules.spread_cost_ok(10, 0, 20)[0])


class Integration(unittest.TestCase):
    def legs(self):
        return [SimpleNamespace(exchange="NFO", tradingsymbol="BANKNIFTY26DEC63000PE", quantity=25, transaction_type="SELL"),
                SimpleNamespace(exchange="NFO", tradingsymbol="BANKNIFTY26DEC62800PE", quantity=25, transaction_type="BUY")]

    def kite(self, bid_ask):
        class K:
            def quote(self_, keys):
                out = {}
                for k in keys:
                    bid, ask = bid_ask[k]
                    out[k] = {"last_price": (bid + ask) / 2,
                              "depth": {"buy": [{"price": bid}], "sell": [{"price": ask}]}}
                return out
        return K()

    def run_block(self, bid_ask, max_profit):
        from scanner import approval
        prop = SimpleNamespace(legs=self.legs(), max_profit_inr=max_profit)
        plan = {"max_spread": {"cost_pct_of_profit": 20, "pct_of_mid": 5.0, "abs_inr": 50}}
        # the per-leg width check is stubbed so these tests reach the cost rule
        with mock.patch("scanner.trade_quality.load_plan", return_value=plan), \
                mock.patch("scanner.exit_rules.spread_guard", return_value=(True, "")):
            return approval._spread_block(self.kite(bid_ask), prop)

    def test_tight_book_passes(self):
        # spreads of Rs 1 on 25 units per leg: spread Rs 50 plus charges of about Rs 110, profit Rs 1000 -> about 16%
        quotes = {"NFO:BANKNIFTY26DEC63000PE": (100, 101), "NFO:BANKNIFTY26DEC62800PE": (80, 81)}
        self.assertIsNone(self.run_block(quotes, 1000))

    def test_wide_book_against_small_profit_blocks(self):
        # spreads of Rs 4 on 25 units per leg: spread Rs 200 plus charges, profit Rs 500 -> over 60%
        quotes = {"NFO:BANKNIFTY26DEC63000PE": (100, 104), "NFO:BANKNIFTY26DEC62800PE": (80, 84)}
        msg = self.run_block(quotes, 500)
        self.assertIsNotNone(msg)
        self.assertIn("over 20%", msg)
        self.assertIn("round-trip cost", msg)
        self.assertIn("Nothing was placed", msg)
