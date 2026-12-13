"""The shared approval path: entry window and VIX guard apply to every approval."""
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from scanner import approval
from scanner.options_chain import IST


def at(h, m):
    return datetime(2026, 12, 14, h, m, tzinfo=IST)


def kite_with_vix(last, prev):
    k = mock.Mock()
    k.quote.return_value = {"NSE:INDIA VIX": {"last_price": last, "ohlc": {"close": prev}}}
    return k


def prop(strategy):
    return SimpleNamespace(strategy=strategy, expiry="2026-12-17", underlying="NIFTY")


class EntryBlockTests(unittest.TestCase):
    def test_before_window_blocked(self):
        msg = approval.entry_block(prop("credit_spread"), kite_with_vix(15, 15), at(9, 10))
        self.assertIn("09:25", msg)

    def test_after_window_blocked(self):
        self.assertIn("15:15", approval.entry_block(prop("credit_spread"), kite_with_vix(15, 15), at(15, 20)))

    def test_debit_allowed_in_window_even_if_vix_spikes(self):
        self.assertIsNone(approval.entry_block(prop("debit_spread"), kite_with_vix(16.5, 15), at(10, 0)))

    def test_short_premium_blocked_when_vix_up_8_percent(self):
        msg = approval.entry_block(prop("credit_spread"), kite_with_vix(16.3, 15.0), at(10, 0))
        self.assertIn("8%", msg)

    def test_short_premium_allowed_when_vix_calm(self):
        self.assertIsNone(approval.entry_block(prop("iron_condor"), kite_with_vix(15.2, 15.0), at(10, 0)))


class ApproveTests(unittest.TestCase):
    def test_approve_refuses_outside_window_and_places_nothing(self):
        om = mock.Mock()
        om.get_proposal.return_value = prop("credit_spread")
        with mock.patch("scanner.options_chain.now_ist", return_value=at(9, 15)):
            out = approval.approve(om, kite_with_vix(15, 15), "P9")
        self.assertFalse(out["ok"])
        om.execute_proposal.assert_not_called()


if __name__ == "__main__":
    unittest.main()
