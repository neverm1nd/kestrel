"""The approval spot guard reads the spot for every index Kestrel trades, not only NIFTY and BANKNIFTY."""
import unittest
from unittest import mock

from scanner import approval


class FakeKite:
    def __init__(self, price):
        self.price, self.asked = price, []

    def quote(self, keys):
        self.asked.extend(keys)
        return {k: {"last_price": self.price} for k in keys}


class SpotNow(unittest.TestCase):
    def test_midcpnifty_spot_is_read(self):
        k = FakeKite(14250.5)
        self.assertEqual(approval._spot_now(k, "MIDCPNIFTY"), 14250.5)
        self.assertEqual(k.asked, ["NSE:NIFTY MID SELECT"])

    def test_sensex_is_read_from_bse(self):
        k = FakeKite(80000.0)
        approval._spot_now(k, "SENSEX")
        self.assertEqual(k.asked, ["BSE:SENSEX"])

    def test_nifty_still_reads(self):
        k = FakeKite(25900.0)
        self.assertEqual(approval._spot_now(k, "NIFTY"), 25900.0)
        self.assertEqual(k.asked, ["NSE:NIFTY 50"])

    def test_unknown_index_is_none(self):
        self.assertIsNone(approval._spot_now(FakeKite(1.0), "NOTANINDEX"))

    def test_stock_with_listed_options_is_read_from_nse(self):
        k = FakeKite(1837.9)
        with mock.patch.object(approval, "_has_listed_options", return_value=True):
            self.assertEqual(approval._spot_now(k, "ADANIPORTS"), 1837.9)
        self.assertEqual(k.asked, ["NSE:ADANIPORTS"])

    def test_stock_without_options_is_none(self):
        with mock.patch.object(approval, "_has_listed_options", return_value=False):
            self.assertIsNone(approval._spot_now(FakeKite(1.0), "NOTLISTED"))


if __name__ == "__main__":
    unittest.main()
