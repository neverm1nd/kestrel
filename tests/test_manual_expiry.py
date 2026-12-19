"""Manual option positions get expiry-day alerts only: never an order, never a button, once per rule per day."""
import unittest
from datetime import date
from unittest import mock

from scanner import manual_expiry as me

TODAY = date(2026, 12, 21)
EXP = date(2026, 12, 22)


def inst_row(sym, kind="CE", strike=22000, expiry=EXP, name="NIFTY"):
    return {"instrument_type": kind, "strike": strike, "expiry": expiry, "name": name}


class Groups(unittest.TestCase):
    def test_kestrel_futures_zero_and_expired_are_left_out(self):
        net = {"NIFTY26DEC22000CE": {"quantity": -50, "average_price": 100, "last_price": 300},
               "NIFTY26DEC21000PE": {"quantity": 0, "average_price": 50, "last_price": 60},
               "NIFTY26DEC22500CE": {"quantity": -50, "average_price": 100, "last_price": 300},
               "NIFTYFUT": {"quantity": 25, "average_price": 22000, "last_price": 22100},
               "NIFTY26DEC20000PE": {"quantity": -25, "average_price": 90, "last_price": 95}}
        inst = {"NIFTY26DEC22000CE": inst_row("NIFTY26DEC22000CE"),
                "NIFTY26DEC21000PE": inst_row("NIFTY26DEC21000PE", "PE", 21000),
                "NIFTY26DEC22500CE": inst_row("NIFTY26DEC22500CE", strike=22500),
                "NIFTYFUT": {"instrument_type": "FUT", "expiry": EXP, "name": "NIFTY"},
                "NIFTY26DEC20000PE": inst_row("NIFTY26DEC20000PE", "PE", 20000, expiry=date(2026, 12, 15))}
        groups = me.manual_groups(net, inst, {"NIFTY26DEC22500CE"}, TODAY)
        syms = [l["tradingsymbol"] for g in groups.values() for l in g]
        self.assertEqual(syms, ["NIFTY26DEC22000CE"])


class Alerts(unittest.TestCase):
    def test_hard_stop_alerts_once_with_no_button_and_places_nothing(self):
        net = {"NIFTY26DEC22000CE": {"quantity": -50, "average_price": 100, "last_price": 400}}
        inst = {"NIFTY26DEC22000CE": inst_row("NIFTY26DEC22000CE")}
        groups = me.manual_groups(net, inst, set(), TODAY)
        notify = mock.Mock()
        alerted = set()
        with mock.patch("kite.safe_exit.close_legs") as close:
            first = me.run(groups, {"NIFTY": 22100.0}, TODAY, notify, alerted, {})
            second = me.run(groups, {"NIFTY": 22100.0}, TODAY, notify, alerted, {})
        close.assert_not_called()
        self.assertTrue(first)
        self.assertEqual(second, [])
        self.assertEqual(notify.call_count, len(first))
        for c in notify.call_args_list:
            self.assertIn("Alert only", c.args[0])
            self.assertEqual(c.kwargs, {})          # no button argument


class KillSwitchManual(unittest.TestCase):
    def test_manual_rows_include_every_expiry_and_skip_kestrel(self):
        net = {"NIFTY26DEC22000CE": {"quantity": -50, "exchange": "NFO", "product": "NRML"},
               "NIFTY27JAN22000PE": {"quantity": 25, "exchange": "NFO", "product": "NRML"},
               "NIFTY26DEC21000PE": {"quantity": -25, "exchange": "NFO", "product": "NRML"},
               "NIFTYFUT": {"quantity": 25, "exchange": "NFO", "product": "NRML"}}
        inst = {"NIFTY26DEC22000CE": inst_row("NIFTY26DEC22000CE"),
                "NIFTY27JAN22000PE": inst_row("NIFTY27JAN22000PE", "PE", expiry=date(2027, 1, 28)),
                "NIFTY26DEC21000PE": inst_row("NIFTY26DEC21000PE", "PE", 21000),
                "NIFTYFUT": {"instrument_type": "FUT"}}
        rows = me.manual_option_rows(net, inst, {"NIFTY26DEC21000PE"})
        self.assertEqual(sorted(r["tradingsymbol"] for r in rows), ["NIFTY26DEC22000CE", "NIFTY27JAN22000PE"])

    def test_close_legs_sell_longs_and_buy_back_shorts(self):
        legs = me.close_legs_for([{"tradingsymbol": "A", "exchange": "NFO", "product": "NRML", "qty": -50},
                                  {"tradingsymbol": "B", "exchange": "NFO", "product": "NRML", "qty": 25}])
        self.assertEqual([(l["tradingsymbol"], l["transaction_type"], l["quantity"]) for l in legs],
                         [("A", "BUY", 50), ("B", "SELL", 25)])
