"""Positional holds: kept through the square-off until their expiry day; MIS never kept."""
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from core import positional
from scanner import eod_squareoff as eod
from tests.fake_exchange import Exchange, FakeOM

MON = date(2026, 12, 7)


def at(h, m, d=MON):
    return datetime(d.year, d.month, d.day, h, m)


class Hold(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "p.json"
        self.p = mock.patch.object(positional, "FILE", self.path)
        self.p.start()
        self.t = mock.patch("scanner.trade_quality.is_trading_day", return_value=True)
        self.t.start()
        eod._done.clear()
        self.sent = []

    def tearDown(self):
        self.p.stop()
        self.t.stop()
        self.dir.cleanup()
        eod._done.clear()

    def notify(self, text, buttons=None):
        self.sent.append(text)

    def test_registry(self):
        positional.add("RELIANCE26DEC1400CE", date(2026, 12, 29), "ACCUMULATION", MON)
        self.assertEqual(positional.held(MON), {"RELIANCE26DEC1400CE"})
        self.assertEqual(positional.held(date(2026, 12, 29)), set())          # expiry day: not held
        self.assertTrue(positional.remove("RELIANCE26DEC1400CE"))
        self.assertFalse(positional.remove("RELIANCE26DEC1400CE"))

    def test_square_off_keeps_held_nrml_only(self):
        positional.add("RELIANCE26DEC1400CE", date(2026, 12, 29), "ACCUMULATION", MON)
        positional.add("TCS26DEC3500CE", date(2026, 12, 29), "manual", MON)
        ex = Exchange(net={"RELIANCE26DEC1400CE": 500, "RELIANCE26DEC1500CE": -500, "TCS26DEC3500CE": 175,
                           "NIFTY26D0826000CE": 65},
                      products={"TCS26DEC3500CE": "MIS", "NIFTY26D0826000CE": "MIS"})
        om = FakeOM(ex)
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 5)), ["warn"])
        self.assertIn("Kept overnight (positional hold)", self.sent[0])
        self.assertIn("RELIANCE26DEC1400CE", self.sent[0].split("Kept overnight")[1])
        self.assertEqual(eod.tick(ex, om, self.notify, at(15, 15)), ["closed"])
        self.assertEqual(ex.net["RELIANCE26DEC1400CE"], 500)                  # held NRML: kept
        self.assertEqual(ex.net["RELIANCE26DEC1500CE"], -500)                # NRML with 14 days left: kept (exits.squareoff rule)
        self.assertEqual(ex.net["TCS26DEC3500CE"], 0)                         # MIS: never kept
        self.assertEqual(ex.net["NIFTY26D0826000CE"], 0)
        self.assertTrue(all(p == "MIS" for s, p in zip([c[0] for c in ex.calls], ex.order_products)
                            if s in ("TCS26DEC3500CE", "NIFTY26D0826000CE")))

    def test_expiry_day_closes_held(self):
        exp = date(2026, 12, 29)
        positional.add("RELIANCE26DEC1400CE", exp, "ACCUMULATION", MON)
        ex = Exchange(net={"RELIANCE26DEC1400CE": 500})
        eod.tick(ex, FakeOM(ex), self.notify, at(15, 15, exp))
        self.assertEqual(ex.net["RELIANCE26DEC1400CE"], 0)


class HoldCommand(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(positional, "FILE", Path(self.dir.name) / "p.json")
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.dir.cleanup()

    def test_hold_checks_product_and_expiry(self):
        kite = mock.Mock()
        kite.positions.return_value = {"net": [{"tradingsymbol": "RELIANCE26DEC1400CE", "quantity": 500, "product": "NRML"},
                                               {"tradingsymbol": "TCS26DEC3500CE", "quantity": 175, "product": "MIS"}]}
        inst = {"RELIANCE26DEC1400CE": {"expiry": date(2026, 12, 29)}, "TCS26DEC3500CE": {"expiry": date(2026, 12, 29)}}
        with mock.patch("scanner.position_guard._instrument_map", return_value=inst):
            self.assertIn("held", positional.command(kite, "/hold reliance26dec1400ce", MON))
            self.assertIn("only NRML", positional.command(kite, "/hold TCS26DEC3500CE", MON))
            self.assertIn("no open position", positional.command(kite, "/hold INFY26DEC1500CE", MON))
            self.assertIn("expires today", positional.command(kite, "/hold RELIANCE26DEC1400CE", date(2026, 12, 29)))
        self.assertIn("RELIANCE26DEC1400CE until 2026-12-29", positional.command(kite, "/holds", MON))
        self.assertIn("removed", positional.command(kite, "/unhold RELIANCE26DEC1400CE", MON))
        self.assertIn("No positional holds", positional.command(kite, "/holds", MON))
        self.assertFalse(kite.place_order.called)
