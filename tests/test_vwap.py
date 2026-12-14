"""Intraday VWAP from 1-minute bars and the spot-vs-VWAP bias."""
import unittest

from scanner import vwap


def bar(h, l, c, v):
    return {"high": h, "low": l, "close": c, "volume": v}


class Compute(unittest.TestCase):
    def test_volume_weighted_typical_price(self):
        bars = [bar(102, 98, 100, 100), bar(104, 100, 103, 300)]
        # typical prices 100 and 102.333..., weights 100 and 300
        self.assertAlmostEqual(vwap.compute(bars), round((100 * 100 + 102.3333333 * 300) / 400, 2), places=2)

    def test_zero_volume_bars_are_ignored(self):
        self.assertEqual(vwap.compute([bar(102, 98, 100, 0), bar(104, 100, 103, 50)]), 102.33)

    def test_no_volume_gives_none(self):
        self.assertIsNone(vwap.compute([bar(102, 98, 100, 0)]))
        self.assertIsNone(vwap.compute([]))


class Bias(unittest.TestCase):
    def test_above_below_and_flat(self):
        self.assertEqual(vwap.bias(25100, 25000)["side"], "above VWAP")
        self.assertEqual(vwap.bias(24900, 25000)["side"], "below VWAP")
        self.assertEqual(vwap.bias(25010, 25000)["side"], "at VWAP")     # 0.04% is inside the 0.05% band

    def test_pct_is_relative_to_vwap(self):
        self.assertAlmostEqual(vwap.bias(25100, 25000)["pct"], 0.4, places=3)

    def test_missing_inputs(self):
        self.assertEqual(vwap.bias(None, 25000), {"pct": None, "side": None})


if __name__ == "__main__":
    unittest.main()
