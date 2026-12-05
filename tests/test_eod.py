"""MIS-aware exits and the end-of-day option square-off (15:15 NSE/BSE, MCX close - 15 min)."""
import unittest
from datetime import date, datetime
from types import SimpleNamespace
from unittest import mock

from kite import safe_exit
from scanner import eod_squareoff as eod
from tests.fake_exchange import Exchange, FakeOM


def setUpModule():
    global _sleep
    _sleep = mock.patch.object(safe_exit, "SLEEP", lambda s: None)
    _sleep.start()


def tearDownModule():
    _sleep.stop()


class ProductAwareExits(unittest.TestCase):
    def test_units_split_by_product_without_double_counting(self):
        net = {("X", "MIS"): 50, ("X", "NRML"): 25, ("Y", "MIS"): -40}
        legs = [{"tradingsymbol": "X", "transaction_type": "BUY", "quantity": 50},
                {"tradingsymbol": "X", "transaction_type": "BUY", "quantity": 50},
                {"tradingsymbol": "Y", "transaction_type": "SELL", "quantity": 100}]
        units = [(l["tradingsymbol"], p, q) for l, p, q in safe_exit.close_units(legs, net)]
        self.assertEqual(units, [("X", "MIS", 50), ("X", "NRML", 25), ("Y", "MIS", 40)])

    def test_mis_position_closed_with_mis_orders(self):
        ex = Exchange(net={"S": -65, "L": 65}, products={"S": "MIS", "L": "MIS"})
        res = safe_exit.close_legs(ex, FakeOM(ex), [
            {"tradingsymbol": "S", "exchange": "NFO", "transaction_type": "SELL", "quantity": 65},
            {"tradingsymbol": "L", "exchange": "NFO", "transaction_type": "BUY", "quantity": 65}], tag="T")
        self.assertTrue(res["ok"])
        self.assertEqual(ex.order_products, ["MIS", "MIS"])
        self.assertEqual(ex.net, {"S": 0, "L": 0})
        self.assertEqual([c[:2] for c in ex.calls], [("S", "BUY"), ("L", "SELL")])   # short bought back first

    def test_unwind_uses_the_entry_product(self):
        from kite.order_manager import ENTRY_PRODUCT, OrderManager
        ex = Exchange()
        om = FakeOM(ex)
        om._kite = ex
        legs = [SimpleNamespace(tradingsymbol="S", exchange="NFO", transaction_type="SELL", filled_quantity=65,
                                product=ENTRY_PRODUCT)]
        OrderManager._unwind(om, legs)
        self.assertEqual((ENTRY_PRODUCT, ex.order_products), ("MIS", ["MIS"]))

    def test_new_entries_default_to_mis(self):
        from kite.order_manager import OrderLeg
        self.assertEqual(OrderLeg(tradingsymbol="X", exchange="NFO", transaction_type="BUY", quantity=1).product, "MIS")


MON = date(2026, 12, 7)          # December: no US daylight saving, MCX closes 23:55


def at(h, m):
    return datetime(2026, 12, 7, h, m)


class SquareOff(unittest.TestCase):
    def setUp(self):
        eod._done.clear()
        self.sent = []
        self.trading = mock.patch("scanner.trade_quality.is_trading_day", return_value=True)
        self.trading.start()

    def tearDown(self):
        self.trading.stop()
        eod._done.clear()

    def notify(self, text, buttons=None):
        self.sent.append((text, buttons))
        return True

    def book(self, **kw):
        net = {"NIFTY26D1525800CE": 65, "NIFTY26D1526100CE": -65, "SENSEX26D1882000PE": -20,
               "NIFTY26DECFUT": 75, "CRUDEOIL26DEC6000CE": -100}
        ex = Exchange(net=net, products={"NIFTY26D1525800CE": "MIS", "NIFTY26D1526100CE": "MIS",
                                          "SENSEX26D1882000PE": "NRML", "CRUDEOIL26DEC6000CE": "MIS"},
                      exchanges={"SENSEX26D1882000PE": "BFO", "CRUDEOIL26DEC6000CE": "MCX"}, **kw)
        return ex, FakeOM(ex)

    def test_times(self):
        s = {x["name"]: x for x in eod.sessions_for(MON)}
        self.assertEqual((s["NSE/BSE"]["at"], s["MCX"]["at"]), (15 * 60 + 15, 23 * 60 + 40))
        summer = {x["name"]: x for x in eod.sessions_for(date(2026, 7, 6))}
        self.assertEqual(summer["MCX"]["at"], 23 * 60 + 15)

    def test_warning_then_close_options_only(self):
        ex, om = self.book()
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 4)), [])
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 5)), ["warn"])
        self.assertIn("no cancel", self.sent[0][0])
        self.assertEqual(self.sent[0][1][0][0]["callback_data"], "eodnow:NSE/BSE")
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 6)), [])               # warned once
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 15)), ["closed"])
        self.assertEqual(ex.net["NIFTY26D1525800CE"], 0)
        self.assertEqual(ex.net["NIFTY26D1526100CE"], 0)
        self.assertEqual(ex.net["SENSEX26D1882000PE"], 0)                            # BSE, NRML: closed too
        self.assertEqual(ex.net["NIFTY26DECFUT"], 75)                                # futures untouched
        self.assertEqual(ex.net["CRUDEOIL26DEC6000CE"], -100)                        # MCX waits for its time
        shorts_first = [c[0] for c in ex.calls]
        self.assertLess(shorts_first.index("NIFTY26D1526100CE"), shorts_first.index("NIFTY26D1525800CE"))
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 16)), [])              # flat: nothing more

    def test_mcx_closed_fifteen_minutes_before_its_close(self):
        ex, om = self.book()
        self.assertEqual(eod.tick(ex, om, self.notify, at(23, 30)), ["warn"])
        self.assertEqual(eod.tick(ex, om, self.notify, at(23, 40)), ["closed"])
        self.assertEqual(ex.net["CRUDEOIL26DEC6000CE"], 0)
        self.assertEqual(ex.net["NIFTY26D1525800CE"], 65)                            # equity session is over

    def test_retries_then_urgent(self):
        ex, om = self.book(unfilled={"NIFTY26D1526100CE"})
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 15)), ["retry"])
        self.assertIn("incomplete", self.sent[-1][0])
        self.assertEqual(ex.net["NIFTY26D1525800CE"], 65)                            # long kept while short is open
        n = len(self.sent)
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 16)), ["retry"])
        self.assertEqual(len(self.sent), n)                                          # retries quietly
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 25)), ["retry", "urgent"])
        self.assertIn("URGENT", self.sent[-1][0])
        ex.unfilled.clear()
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 26)), ["closed"])

    def test_not_logged_in_says_so(self):
        self.assertEqual(eod.tick(None, None, self.notify, at(15, 10)), [])
        self.assertEqual(eod.tick(None, None, self.notify, at(15, 15)), ["nologin"])
        self.assertEqual(eod.tick(None, None, self.notify, at(15, 16)), [])
        self.assertIn("not logged in", self.sent[0][0])

    def test_holiday_only_mcx(self):
        with mock.patch("scanner.trade_quality.is_trading_day", return_value=False):
            self.assertEqual([s["name"] for s in eod.sessions_for(MON)], ["MCX"])
            self.assertEqual(eod.sessions_for(date(2026, 12, 5)), [])                # Saturday: nothing

    def test_close_now_button(self):
        ex, om = self.book()
        msg = eod.close_now(ex, om, "NSE/BSE", MON)
        self.assertIn("square-off done", msg)
        self.assertIn("not connected", eod.close_now(None, None, "NSE/BSE", MON))


if __name__ == "__main__":
    unittest.main()
