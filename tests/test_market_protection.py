"""Market legs carry market protection (Kite rejects API market orders without it). Limit legs are unchanged."""
import unittest
from types import SimpleNamespace

try:
    from kite.order_manager import OrderManager
except Exception:
    from tests.test_resilience import _ensure_kiteconnect
    _ensure_kiteconnect()
    from kite.order_manager import OrderManager


class RecordingKite:
    VARIETY_REGULAR = "regular"

    def __init__(self):
        self.calls = []

    def place_order(self, **kw):
        self.calls.append(kw)
        return f"OID{len(self.calls)}"


def leg(order_type, price=0.0):
    return SimpleNamespace(exchange="NFO", tradingsymbol="BANKNIFTY26DEC63000PE", transaction_type="BUY",
                           quantity=60, order_type=order_type, price=price, product="NRML", tag="STS-test",
                           order_id=None, kite_status=None)


class MarketProtection(unittest.TestCase):
    def place(self, order_type, price=0.0):
        mgr = OrderManager.__new__(OrderManager)   # only the placement method is exercised
        mgr._kite = RecordingKite()
        mgr._find_recent_order = lambda *a, **k: None
        l = leg(order_type, price)
        self.assertTrue(mgr._place_one(l))
        return mgr._kite.calls[0], l

    def test_market_leg_sends_automatic_protection(self):
        call, l = self.place("MARKET")
        self.assertEqual(call["market_protection"], -1)
        self.assertEqual(call["order_type"], "MARKET")
        self.assertIsNone(call["price"])
        self.assertEqual(l.kite_status, "OPEN")

    def test_limit_leg_is_unchanged(self):
        call, _ = self.place("LIMIT", 821.8)
        self.assertNotIn("market_protection", call)
        self.assertEqual(call["price"], 821.8)
