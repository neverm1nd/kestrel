"""Spread entries: the long (hedge) leg is worked from the mid; the short leg is then taken with stepped
limits, never past its floor; anything that fails is unwound."""
import unittest

from tests.test_review_fixes import EntryExchange, OrderManager, Quiet
from tests.test_order_flow import FakeJournal, FakeRisk

SPREAD = [{"tradingsymbol": "L", "transaction_type": "BUY", "quantity": 65, "price": 10.6},
          {"tradingsymbol": "S", "transaction_type": "SELL", "quantity": 65, "price": 5.0}]


class Entry(Quiet):
    def place(self, ex, max_risk=65 * 5.6):
        om = OrderManager(ex, FakeRisk(), FakeJournal())
        p = om.create_proposal(underlying="NIFTY", strategy="debit_spread", legs=SPREAD, lot_size=65,
                               max_risk_inr=max_risk)
        return om.execute_proposal(p.proposal_id), p

    def test_hedge_worked_from_mid_saves_spread(self):
        ex = EntryExchange(book={"L": (9.8, 10.6), "S": (4.9, 5.1)})
        ex.fill_at["L"] = 10.4                     # a seller appears at 10.40
        res, p = self.place(ex)
        self.assertEqual(res["status"], "placed")
        long_leg = p.legs[0]
        self.assertEqual(ex.orders["o1"]["price"], 10.5)          # 10.20 (mid) -> 10.35 -> 10.50: filled
        self.assertEqual([m[1] for m in ex.modified], [10.35, 10.5])
        self.assertLess(long_leg.price, 10.6)                     # paid less than the ask
        self.assertEqual(long_leg.product, "MIS")
        self.assertEqual(ex.net, {"L": 65, "S": -65})

    def test_hedge_not_filled_within_cap_sends_nothing_else(self):
        ex = EntryExchange(book={"L": (9.8, 10.6), "S": (4.9, 5.1)})
        ex.fill_at["L"] = 99.0
        res, p = self.place(ex)
        self.assertEqual(res["status"], "failed")
        self.assertNotIn("S", [c[0] for c in ex.calls])           # the short was never sent
        self.assertEqual({s: q for s, q in ex.net.items() if q}, {})

    def test_short_taken_even_after_the_bid_moved(self):
        ex = EntryExchange(book={"L": (10.0, 10.2), "S": (4.8, 5.0)})   # bid fell from 5.00 to 4.80
        res, p = self.place(ex)
        self.assertEqual(res["status"], "placed")
        self.assertEqual(p.legs[1].filled_quantity, 65)
        self.assertLess(p.legs[1].average_price, 5.0)
        self.assertGreaterEqual(p.legs[1].average_price, 5.0 - 0.1 * 5.6 / 2 - 0.05)   # within its floor

    def test_short_floor_holds_and_long_is_unwound(self):
        ex = EntryExchange(book={"L": (10.0, 10.2), "S": (3.0, 3.2)})   # bid collapsed far below the floor
        ex.fill_at["S"] = 3.0
        res, p = self.place(ex)
        self.assertEqual(res["status"], "partial")
        sells = [c for c in ex.calls if c[0] == "S"]
        self.assertTrue(sells)
        self.assertTrue(all(o["price"] >= 4.7 for o in ex.orders.values() if o["sym"] == "S"))   # never under floor
        self.assertIn(("L", "SELL", 65), ex.calls)                 # hedge sold back
        self.assertEqual({s: q for s, q in ex.net.items() if q}, {})


if __name__ == "__main__":
    unittest.main()
