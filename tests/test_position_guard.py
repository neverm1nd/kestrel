"""Max-loss guard for all open positions (alert only)."""
import unittest
from datetime import datetime
from unittest import mock

from scanner import position_guard as pg

INST = {"NIFTY26D0926000CE": {"name": "NIFTY", "instrument_type": "CE", "strike": 26000},
        "NIFTY26D0926200CE": {"name": "NIFTY", "instrument_type": "CE", "strike": 26200},
        "GOLDM27JANFUT": {"name": "GOLDM", "instrument_type": "FUT", "strike": 0}}


def pos(sym, q, avg, exch="NFO", mult=1):
    return {"tradingsymbol": sym, "quantity": q, "average_price": avg, "exchange": exch, "multiplier": mult}


class MaxLoss(unittest.TestCase):
    def test_spread_long_option_short_call_future(self):
        spread = [{"kind": "CE", "strike": 26000, "qty": 65, "avg": 120}, {"kind": "CE", "strike": 26200, "qty": -65, "avg": 50}]
        self.assertEqual(pg.max_loss(spread), 65 * 70)                      # net debit
        self.assertEqual(pg.max_loss([{"kind": "CE", "strike": 26000, "qty": 65, "avg": 120}]), 7800)
        self.assertIsNone(pg.max_loss([{"kind": "CE", "strike": 26000, "qty": -65, "avg": 120}]))
        self.assertIsNone(pg.max_loss([{"kind": "FUT", "strike": 0, "qty": -100, "avg": 128000}]))
        self.assertEqual(pg.max_loss([{"kind": "FUT", "strike": 0, "qty": 100, "avg": 128000}]), 12800000)
        self.assertEqual(pg.max_loss([], [-30000.0]), 30000)

    def test_stop_loss_order_caps_a_future(self):
        net = [pos("GOLDM27JANFUT", 1, 128000, "MCX", 100)]
        orders = [{"tradingsymbol": "GOLDM27JANFUT", "transaction_type": "SELL", "order_type": "SL-M",
                   "status": "TRIGGER PENDING", "quantity": 1, "pending_quantity": 1, "trigger_price": 127700}]
        g = pg.groups(net, orders, INST)["GOLDM (MCX)"]
        self.assertEqual(pg.max_loss(g["legs"], g["stops"]), 30000)        # 100 x 300 to the trigger
        g = pg.groups(net, [], INST)["GOLDM (MCX)"]
        self.assertEqual(pg.max_loss(g["legs"], g["stops"]), 12800000)


class Alerts(unittest.TestCase):
    def test_check_and_dedupe(self):
        net = [pos("NIFTY26D0926000CE", 650, 120), pos("NIFTY26D0926200CE", -650, 50)]   # can lose 45,500
        b = pg.check(net, [], INST, 5_000_000, 0.5)
        self.assertEqual([x["name"] for x in b], ["NIFTY (NFO)"])
        self.assertEqual((b[0]["max_loss"], b[0]["limit"]), (45500, 25000))
        self.assertIn("can lose ₹45,500 = 0.9% of the account", pg.message(b[0], 5_000_000, 0.5))
        self.assertEqual(pg.check(net, [], INST, 10_000_000, 0.5), [])                     # fits a bigger account

        kite = mock.Mock()
        kite.positions.return_value = {"net": net}
        kite.orders.return_value = []
        sent = []
        pg._alerted.clear()
        with mock.patch("core.account_pnl.account_value", return_value=5_000_000.0), \
                mock.patch("scanner.trade_quality.load_plan", return_value={"risk": {"max_position_risk_pct": 0.5}}), \
                mock.patch.object(pg, "_instrument_map", return_value=INST):
            now = datetime(2026, 12, 7, 10, 0)
            self.assertEqual(pg.tick(kite, sent.append, now), 1)
            self.assertEqual(pg.tick(kite, sent.append, now), 0)                           # once
            kite.positions.return_value = {"net": [pos("NIFTY26D0926000CE", 1300, 120), pos("NIFTY26D0926200CE", -1300, 50)]}
            self.assertEqual(pg.tick(kite, sent.append, now), 1)                           # doubled: again
        kite.orders.assert_called()
        self.assertFalse(any(c[0].startswith(("place", "modify", "cancel")) for c in kite.method_calls))


class Settled(unittest.TestCase):
    def test_expired_option_is_not_open_risk(self):
        short_call = {"NIFTY26D1500000CE": {"name": "NIFTY", "instrument_type": "CE", "strike": 26000,
                                            "expiry": "2026-12-15"}}
        net = [pos("NIFTY26D1500000CE", -65, 120)]
        now = datetime(2026, 12, 15, 15, 45)                 # after the 15:30 close on expiry day
        self.assertTrue(pg.settled(short_call["NIFTY26D1500000CE"], now))
        self.assertFalse(pg.settled(short_call["NIFTY26D1500000CE"], datetime(2026, 12, 15, 14, 0)))
        self.assertTrue(pg.settled(short_call["NIFTY26D1500000CE"], datetime(2026, 12, 16, 9, 30)))
        self.assertFalse(pg.settled({"instrument_type": "EQ"}, now))
