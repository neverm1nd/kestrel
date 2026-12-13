"""Profit lock and gamma exits: ratchet, breach exit, gamma exit, retry cap, and no action when flat."""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from scanner import risk_exit_monitor as m
from scanner.options_chain import IST


class FakeKite:
    def __init__(self, pnl_per_leg, qty=75, spot=25000.0, strike=25040.0):
        self.pnl_per_leg = pnl_per_leg
        self.qty = qty
        self.spot = spot
        self.strike = strike

    def positions(self):
        return {"net": [
            {"tradingsymbol": "NIFTY2612625000PE", "quantity": -self.qty, "pnl": self.pnl_per_leg / 2},
            {"tradingsymbol": "NIFTY2612624000PE", "quantity": self.qty, "pnl": self.pnl_per_leg / 2},
        ]}

    def instruments(self, exchange):
        return [{"tradingsymbol": "NIFTY2612625000PE", "strike": self.strike}]

    def quote(self, syms):
        return {s: {"last_price": self.spot} for s in syms}


def proposal(max_profit=10000.0, expiry="2026-12-14"):
    legs = [{"tradingsymbol": "NIFTY2612625000PE", "exchange": "NFO", "transaction_type": "SELL",
             "quantity": 75, "product": "MIS"},
            {"tradingsymbol": "NIFTY2612624000PE", "exchange": "NFO", "transaction_type": "BUY",
             "quantity": 75, "product": "MIS"}]
    return {"proposal_id": "P1", "underlying": "NIFTY", "expiry": expiry, "legs": legs,
            "max_profit_inr": max_profit, "timestamp": "2026-12-14T10:00:00"}


class Om:
    def __init__(self, props):
        self.props = props

    def get_proposals(self, status=None):
        return self.props


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        patcher = mock.patch.object(m, "STATE", Path(self.dir) / "risk_exits.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(m, "enabled", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.notes = []
        self.close = mock.Mock(return_value={"ok": True, "message": "closed", "fills": {}})
        patcher = mock.patch.object(m, "close_legs", self.close)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_tick(self, kite, now, props=None):
        m.tick(kite, Om(props or [proposal()]), self.notes.append, now=now)

    def at(self, h, mi):
        return datetime(2026, 12, 14, h, mi, tzinfo=IST)

    def test_ratchet_then_breach_exits(self):
        self.run_tick(FakeKite(pnl_per_leg=3600), self.at(10, 30))          # 36% of max: breakeven lock
        self.assertTrue(any("moved" in n for n in self.notes))
        self.close.assert_not_called()
        self.run_tick(FakeKite(pnl_per_leg=-100), self.at(10, 31))          # below the lock: exit
        self.close.assert_called_once()
        self.assertEqual(self.close.call_args.kwargs["tag"], "RISK-EXIT")

    def test_lock_does_not_go_down(self):
        self.run_tick(FakeKite(pnl_per_leg=6000), self.at(10, 30))          # 60%: lock 25% = 2500
        self.run_tick(FakeKite(pnl_per_leg=3000), self.at(10, 31))          # 30%: still above 2500, no exit
        self.close.assert_not_called()
        state = json.loads((Path(self.dir) / "risk_exits.json").read_text(encoding="utf-8"))
        self.assertEqual(state["P1"]["lock"], 2500)

    def test_gamma_exit_after_1300_near_short_strike(self):
        self.run_tick(FakeKite(pnl_per_leg=0, spot=25000.0, strike=25040.0), self.at(13, 30),
                      [proposal(expiry="2026-12-14")])                      # 0.16% from the short strike
        self.close.assert_called_once()

    def test_no_gamma_exit_before_1300(self):
        self.run_tick(FakeKite(pnl_per_leg=0, spot=25000.0, strike=25040.0), self.at(12, 30),
                      [proposal(expiry="2026-12-14")])
        self.close.assert_not_called()

    def test_gives_up_after_three_attempts(self):
        self.close.return_value = {"ok": False, "message": "rejected", "fills": {}}
        self.run_tick(FakeKite(pnl_per_leg=6000), self.at(10, 29))           # lock 2500 first
        for mi in (30, 31, 32, 33, 34):
            self.run_tick(FakeKite(pnl_per_leg=-500), self.at(10, mi))
        self.assertEqual(self.close.call_count, m.MAX_ATTEMPTS)

    def test_disabled_does_nothing(self):
        with mock.patch.object(m, "enabled", return_value=False):
            self.run_tick(FakeKite(pnl_per_leg=-5000), self.at(10, 30))
        self.close.assert_not_called()


if __name__ == "__main__":
    unittest.main()
