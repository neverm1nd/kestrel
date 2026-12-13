"""Freeze-quantity slicing in the executor: paired hedge-then-short batches, unwind on failure."""
import unittest
from types import SimpleNamespace
from unittest import mock

from kite.order_manager import OrderLeg, OrderManager


def make_mgr(work_ok=lambda leg: True, take_ok=lambda leg: True):
    om = object.__new__(OrderManager)
    calls = []

    def work(leg, cap):
        calls.append(("BUY", leg.quantity))
        leg.filled_quantity = leg.quantity
        leg.average_price = 100.0
        return "COMPLETE" if work_ok(leg) else "OPEN"

    def take(leg, floor):
        calls.append(("SELL", leg.quantity))
        ok = take_ok(leg)
        leg.filled_quantity = leg.quantity if ok else 0
        leg.average_price = 90.0
        return ok

    om._work_buy = mock.Mock(side_effect=work)
    om._take_sell = mock.Mock(side_effect=take)
    om._unwind = mock.Mock(return_value="unwound")
    om._slack = mock.Mock(return_value=0.0)
    return om, calls


def spread(qty):
    return SimpleNamespace(
        underlying="NIFTY", max_risk_inr=0.0,
        legs=[OrderLeg(tradingsymbol="NIFTY24000PE", transaction_type="BUY", quantity=qty, price=50.0),
              OrderLeg(tradingsymbol="NIFTY23800PE", transaction_type="SELL", quantity=qty, price=80.0)])


class SliceTests(unittest.TestCase):
    def test_paired_batches_in_order(self):
        om, calls = make_mgr()
        placed, failed = [], []
        om._place_legs_safely(spread(3900), placed, failed)
        self.assertEqual(failed, [])
        self.assertEqual(calls, [("BUY", 1800), ("SELL", 1800), ("BUY", 1800), ("SELL", 1800),
                                 ("BUY", 300), ("SELL", 300)])
        self.assertEqual(len(placed), 6)

    def test_parent_legs_roll_up_fills(self):
        om, _ = make_mgr()
        p = spread(3900)
        om._place_legs_safely(p, [], [])
        self.assertEqual([l.filled_quantity for l in p.legs], [3900, 3900])

    def test_short_batch_failure_unwinds_all_children(self):
        om, calls = make_mgr(take_ok=lambda leg: leg.quantity != 1800 or calls.count(("SELL", 1800)) < 2)
        placed, failed = [], []
        om._place_legs_safely(spread(3900), placed, failed)
        self.assertEqual(len(failed), 1)
        self.assertIn("short batch 2", failed[0]["error"])
        children = om._unwind.call_args[0][0]
        self.assertEqual([c.quantity for c in children], [1800, 1800, 1800, 1800])
        # Only what actually filled is unwound: the hedge of batch 1 and 2, and the short of batch 1.
        self.assertEqual([c.filled_quantity for c in children], [1800, 1800, 1800, 0])

    def test_small_order_uses_normal_path(self):
        om, _ = make_mgr()
        with mock.patch.object(OrderManager, "_place_sliced") as sliced:
            om._place_legs_safely(spread(75), [], [])
            sliced.assert_not_called()


if __name__ == "__main__":
    unittest.main()
