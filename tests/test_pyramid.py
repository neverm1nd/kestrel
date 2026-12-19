"""Sizing from the account, /size, and pyramid plans with one-tap buttons (fake Kite, no real orders)."""
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from core import sizing
from scanner import pyramid as pyr
from scanner import size_command as sc

OPT = {"tradingsymbol": "NIFTY26D0926000CE", "name": "NIFTY", "instrument_type": "CE", "strike": 26000.0,
       "lot_size": 65, "tick_size": 0.05, "exchange": "NFO", "expiry": date(2026, 12, 8)}
GOLD = {"tradingsymbol": "GOLDM27JANFUT", "name": "GOLDM", "instrument_type": "FUT", "strike": 0, "lot_size": 1,
        "tick_size": 1.0, "exchange": "MCX", "expiry": date(2027, 1, 5)}
INST = {OPT["tradingsymbol"]: OPT, GOLD["tradingsymbol"]: GOLD}


class Sizing(unittest.TestCase):
    def test_lots_split_and_plan(self):
        b = sizing.budget(5876678, 0.5)
        self.assertEqual(sizing.full_lots(120, 90, 65, b), 15)
        self.assertEqual(sizing.split(15), [8, 4, 3])
        self.assertEqual(sizing.split(2), [1, 1])
        self.assertEqual(sizing.split(1), [1])
        p = sizing.plan("BUY", 120, 90, 65, b)
        self.assertEqual([(s["at"], s["lots"], s["stop"], s["open_risk"]) for s in p["steps"]],
                         [(120, 8, 90, 15600), (150, 4, 120, 7800), (180, 3, 150, 5850)])
        s = sizing.plan("SELL", 100, 110, 65, b)                       # a short: levels go down
        self.assertEqual([x["at"] for x in s["steps"]], [100, 90, 80])
        with self.assertRaises(ValueError):
            sizing.plan("BUY", 100, 110, 65, b)
        self.assertEqual(sizing.units_per_lot(GOLD), 10)
        self.assertEqual(sizing.units_per_lot(OPT), 65)
        self.assertIn("full size 15 lots", sizing.plan_text("X", p, 5876678, 0.5))
        self.assertIn("Too big", sizing.plan_text("X", sizing.plan("BUY", 120, 0, 65, 1000), 5876678, 0.5))


class SizeCommand(unittest.TestCase):
    def test_parse_forms(self):
        self.assertEqual(sc.parse("/size nifty 26000 ce buy 120 stop 90"),
                         {"symbol": ["NIFTY", "26000", "CE"], "side": "BUY", "price": 120.0, "stop": 90.0})
        self.assertEqual(sc.parse("/size nifty 26000 ce stop 90")["price"], None)
        self.assertEqual(sc.parse("/size nifty26d0926000ce sell 120 stop 150")["symbol"], ["NIFTY26D0926000CE"])
        self.assertEqual(sc.parse("/size goldm fut buy 127800 stop 127500")["price"], 127800.0)
        with self.assertRaises(ValueError):
            sc.parse("/size nifty 26000 ce buy 120")

    def test_find_and_run(self):
        self.assertIs(sc.find(["NIFTY", "26000", "CE"], INST, date(2026, 12, 7)), OPT)
        self.assertIs(sc.find(["GOLDM", "FUT"], INST, date(2026, 12, 7)), GOLD)
        self.assertIsNone(sc.find(["NIFTY", "25000", "CE"], INST, date(2026, 12, 7)))
        kite = mock.Mock()
        kite.ltp.return_value = {"NFO:NIFTY26D0926000CE": {"last_price": 120.0}}
        with mock.patch("core.account_pnl.account_value", return_value=5876678.0), \
                mock.patch("scanner.position_guard._instrument_map", return_value=INST), \
                mock.patch("scanner.trade_quality.load_plan", return_value={"risk": {"max_position_risk_pct": 0.5}}), \
                mock.patch.object(sc, "date") as fake_date:
            fake_date.today.return_value = date(2026, 12, 7)
            out = sc.run(kite, "/size nifty 26000 ce buy stop 90")
        self.assertIn("full size 15 lots", out)
        self.assertIn("2) At 150: move all stops to 120, add 4", out)
        self.assertFalse(kite.place_order.called)


class FakeKite:
    VARIETY_REGULAR = "regular"

    def __init__(self, qty=520, avg=120.0, ltp=120.0, trigger=90.0):
        self.net = [{"tradingsymbol": OPT["tradingsymbol"], "exchange": "NFO", "product": "MIS",
                     "quantity": qty, "average_price": avg}]
        self.sl = [{"order_id": "S1", "tradingsymbol": OPT["tradingsymbol"], "transaction_type": "SELL",
                    "order_type": "SL", "status": "TRIGGER PENDING", "quantity": qty, "pending_quantity": qty,
                    "trigger_price": trigger}]
        self.price = ltp
        self.modified, self.placed = [], []

    def positions(self):
        return {"net": self.net}

    def orders(self):
        return self.sl

    def ltp(self, keys):
        return {k: {"last_price": self.price} for k in keys}

    def modify_order(self, variety, order_id, **kw):
        self.modified.append((order_id, kw))

    def place_order(self, **kw):
        self.placed.append(kw)
        return "P1"


class Pyramid(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "p.json"
        self.p = mock.patch("scanner.position_guard._instrument_map", return_value=INST)
        self.p.start()
        self.sent = []

    def tearDown(self):
        self.p.stop()
        self.dir.cleanup()

    def send(self, text, buttons=None):
        self.sent.append((text, buttons))

    def tick(self, kite):
        return pyr.tick(kite, self.send, set(), 5876678.0, 0.5, self.path)

    def plan(self):
        return next(iter(pyr._load(self.path).values()))

    def test_plan_alerts_and_one_tap(self):
        kite = FakeKite()                                       # 8 lots held, stop 90: full size 15
        self.assertEqual(self.tick(kite), 0)
        p = self.plan()
        self.assertEqual((p["full_lots"], p["held_lots"]), (15, 8))
        self.assertEqual([(s["at"], s["lots"], s["stop"]) for s in p["steps"]], [(150.0, 4, 120.0), (180.0, 3, 150.0)])
        kite.price = 149.0
        self.assertEqual(self.tick(kite), 0)                    # not at the level yet
        kite.price = 151.0
        self.assertEqual(self.tick(kite), 1)
        self.assertIn("move all stops to 120 and add 4 lots", self.sent[-1][0])
        self.assertEqual(self.sent[-1][1][0][0]["callback_data"], f"pyr:{p['id']}:1:go")
        self.assertEqual(self.tick(kite), 0)                    # alerted once
        self.assertEqual(kite.modified, [])                     # nothing sent before a tap
        self.assertEqual(kite.placed, [])

        risk = mock.Mock()
        risk.can_trade.return_value = {"allowed": True}
        with mock.patch("kite.safe_exit.close_one", return_value={"filled": 260, "avg": 151.5, "error": ""}) as co:
            out = pyr.on_button(kite, object(), risk, f"{p['id']}:1:go", self.path)
        self.assertEqual(kite.modified, [("S1", {"trigger_price": 120.0, "price": 116.4})])   # stop moved first
        self.assertEqual(co.call_args.args[2:7], (OPT["tradingsymbol"], "NFO", "BUY", 260, pyr.TAG_ADD))
        self.assertAlmostEqual(co.call_args.kwargs["worst"], 154.5)
        self.assertEqual(kite.placed[0]["trigger_price"], 120.0)
        self.assertEqual((kite.placed[0]["quantity"], kite.placed[0]["transaction_type"]), (260, "SELL"))
        self.assertIn("Added 260 at 151.5", out)
        self.assertEqual(self.plan()["done"], 1)
        again = pyr.on_button(kite, object(), risk, f"{p['id']}:1:go", self.path)
        self.assertIn("not the next step", again)                # a double tap does nothing

    def test_refusals(self):
        kite = FakeKite()
        self.tick(kite)
        p = self.plan()
        risk = mock.Mock()
        risk.can_trade.return_value = {"allowed": True}
        kite.price = 140.0                                      # fell back more than 0.25R below 150
        with mock.patch("kite.safe_exit.close_one") as co:
            self.assertIn("fallen back", pyr.on_button(kite, object(), risk, f"{p['id']}:1:go", self.path))
            kite.price = 151.0
            risk.can_trade.return_value = {"allowed": False, "reason": "Daily loss limit"}
            self.assertIn("risk rules block", pyr.on_button(kite, object(), risk, f"{p['id']}:1:go", self.path))
            risk.can_trade.return_value = {"allowed": True}
            kite.modify_order = mock.Mock(side_effect=Exception("rejected"))
            self.assertIn("Nothing was added", pyr.on_button(kite, object(), risk, f"{p['id']}:1:go", self.path))
            co.assert_not_called()
        self.assertEqual(kite.placed, [])
        self.assertIn("skipped", pyr.on_button(kite, object(), risk, f"{p['id']}:1:skip", self.path))

    def test_no_stop_no_plan_and_kestrel_positions_ignored(self):
        kite = FakeKite()
        kite.sl = []
        self.tick(kite)
        self.assertEqual(pyr._load(self.path), {})
        kite = FakeKite()
        pyr.tick(kite, self.send, {OPT["tradingsymbol"]}, 5876678.0, 0.5, self.path)
        self.assertEqual(pyr._load(self.path), {})

    def test_averaging_down_warning_and_close(self):
        kite = FakeKite()
        self.tick(kite)
        kite.net[0]["quantity"] = 780
        kite.price = 100.0
        self.tick(kite)
        self.assertIn("LOSING position", self.sent[-1][0])
        kite.net = []
        self.tick(kite)
        self.assertEqual(pyr._load(self.path), {})               # closed: plan ends

    def test_mcx_alert_has_no_button(self):
        kite = FakeKite()
        kite.net = [{"tradingsymbol": "GOLDM27JANFUT", "exchange": "MCX", "product": "NRML", "quantity": 5,
                     "average_price": 127800.0}]
        kite.sl = [{"order_id": "G1", "tradingsymbol": "GOLDM27JANFUT", "transaction_type": "SELL", "order_type": "SL",
                    "status": "TRIGGER PENDING", "quantity": 5, "pending_quantity": 5, "trigger_price": 127500.0}]
        kite.price = 127800.0
        self.tick(kite)
        p = self.plan()
        self.assertEqual(p["full_lots"], 9)                     # ₹3,000 a lot against ₹29,383
        kite.price = 128100.0
        self.tick(kite)
        self.assertIsNone(self.sent[-1][1])
        self.assertIn("do this in Kite yourself", self.sent[-1][0])
        self.assertIn("one-tap orders are for NSE/BSE", pyr.on_button(kite, object(), None, f"{p['id']}:1:go", self.path))
