"""The shared Kite funds view: used margin never negative, one MTM definition, one sign format."""
import unittest

from core import kite_funds as kf


MARGINS = {"equity": {"available": {"live_balance": 500000}, "utilised": {"debits": -27320}}}
POS = {"net": [
    {"tradingsymbol": "A", "quantity": 75, "m2m": 20000, "pnl": 25000, "realised": 0, "unrealised": 25000},
    {"tradingsymbol": "B", "quantity": 0, "m2m": None, "pnl": 7320, "realised": 7320, "unrealised": 0},
]}


class FundsTests(unittest.TestCase):
    def test_negative_used_margin_is_clamped(self):
        v = kf.build(MARGINS, POS, [])
        self.assertEqual(v["used_margin"], 0.0)
        self.assertEqual(v["used_margin_raw"], -27320)
        self.assertEqual(v["used_pct"], 0.0)

    def test_mtm_uses_m2m_and_falls_back_to_pnl(self):
        v = kf.build(MARGINS, POS, [])
        self.assertEqual(v["intraday_mtm"], 27320)  # 20000 m2m + 7320 pnl fallback

    def test_orders_sorted_newest_first_and_counted(self):
        orders = [
            {"order_timestamp": "2026-12-14 10:00:00", "status": "COMPLETE", "tradingsymbol": "X"},
            {"order_timestamp": "2026-12-14 11:00:00", "status": "REJECTED", "tradingsymbol": "Y"},
        ]
        v = kf.build(MARGINS, POS, orders)
        self.assertEqual(v["orders"][0]["tradingsymbol"], "Y")
        self.assertEqual((v["orders_complete"], v["orders_rejected"]), (1, 1))

    def test_signed_format(self):
        self.assertEqual(kf.inr_signed(27320), "+₹27,320")
        self.assertEqual(kf.inr_signed(-51491), "-₹51,491")
        self.assertEqual(kf.inr_signed(0), "₹0")


if __name__ == "__main__":
    unittest.main()
