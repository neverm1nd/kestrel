"""Tests for the 9:30 picks and the trailing stop. Offline: Kite and the order manager are fakes."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scanner import morning_picks as mp
from scanner import trail_stop as ts


class FakeKite:
    def __init__(self, book, net):
        self.book, self.net, self.cancelled, self.open_orders = book, net, [], []

    def quote(self, keys):
        out = {}
        for k in keys:
            sym = k.split(":", 1)[1]
            if sym in self.book:
                bid, ask = self.book[sym]
                out[k] = {"last_price": (bid + ask) / 2, "depth": {"buy": [{"price": bid}], "sell": [{"price": ask}]}}
        return out

    def positions(self):
        return {"net": [{"tradingsymbol": s, "quantity": q} for s, q in self.net.items()]}

    def order_history(self, oid):
        return [{"status": "COMPLETE", "average_price": {"o1": 245.0, "o2": 122.0}.get(oid, 0)}]

    def orders(self):
        return self.open_orders

    def cancel_order(self, variety, order_id):
        self.cancelled.append(order_id)


class FakeOM:
    def __init__(self):
        self.exits = []

    def place_exit_order(self, **kw):
        self.exits.append(kw)
        return {"success": True, "order_id": f"x{len(self.exits)}"}


LEGS = [{"tradingsymbol": "NIFTY26D1525800CE", "exchange": "NFO", "transaction_type": "BUY", "quantity": 65},
        {"tradingsymbol": "NIFTY26D1526100CE", "exchange": "NFO", "transaction_type": "SELL", "quantity": 65}]
NOW = datetime(2026, 12, 7, 11, 0)


class Temp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.p = mock.patch.object(ts, "STATE_FILE", Path(self.dir.name) / "trail.json")
        self.p.start()
        ts._hits.clear()

    def tearDown(self):
        self.p.stop()
        self.dir.cleanup()

    def seed(self, **kw):
        rec = {"proposal_id": "p1", "symbol": "NIFTY", "kind": "index", "strategy": "debit_spread",
               "expiry": "2026-12-15", "lot": 65, "lots": 1,
               "legs": [{**l, "entry_price": p} for l, p in zip(LEGS, (243.0, 123.0))],
               "entry_value": 120.0, "max_profit": 180.0, "max_loss": 120.0, "peak": 0.0, "stop": -60.0,
               "status": "open"}
        rec.update(kw)
        ts.save({"p1": rec})
        return rec


class Ladder(unittest.TestCase):
    def test_ladder_only_moves_up(self):
        mpf, ml = 100.0, 50.0
        self.assertEqual(ts.ladder_stop(0, mpf, ml, None), -25.0)
        self.assertEqual(ts.ladder_stop(29, mpf, ml, -25.0), -25.0)
        self.assertEqual(ts.ladder_stop(30, mpf, ml, -25.0), 0.0)
        self.assertEqual(ts.ladder_stop(55, mpf, ml, 0.0), 25.0)
        self.assertEqual(ts.ladder_stop(75, mpf, ml, 25.0), 50.0)
        self.assertEqual(ts.ladder_stop(10, mpf, ml, 50.0), 50.0)       # never lower

    def test_prices(self):
        from kite.safe_exit import limit_price, round_tick
        q = {"depth": {"buy": [{"price": 10.0}], "sell": [{"price": 10.2}]}, "last_price": 10.1,
             "upper_circuit_limit": 30.0, "lower_circuit_limit": 0.05}
        self.assertEqual(round_tick(10.01, True), 10.05)
        self.assertEqual(round_tick(10.04, False), 10.0)
        self.assertEqual(limit_price(q, "BUY", 0), 10.75)        # 5% through the ask
        self.assertEqual(limit_price(q, "BUY", 2), 13.8)         # 35% through
        self.assertEqual(limit_price(q, "BUY", 3), 30.0)         # last try: circuit limit
        self.assertEqual(limit_price(q, "SELL", 0), 9.5)
        self.assertEqual(limit_price(q, "SELL", 3), 0.05)
        self.assertIsNone(limit_price({}, "SELL", 0))

    def test_remaining_caps_at_leg_quantity(self):
        net = {LEGS[0]["tradingsymbol"]: 130, LEGS[1]["tradingsymbol"]: -20}
        self.assertEqual(ts.remaining(LEGS, net), {LEGS[0]["tradingsymbol"]: 65, LEGS[1]["tradingsymbol"]: 20})


class Register(Temp):
    def test_fill_adjusts_max_profit_and_loss(self):
        prop = SimpleNamespace(proposal_id="p1", strategy="debit_spread", legs=[
            SimpleNamespace(tradingsymbol=LEGS[0]["tradingsymbol"], exchange="NFO", transaction_type="BUY",
                            quantity=65, price=243.0, order_id="o1"),
            SimpleNamespace(tradingsymbol=LEGS[1]["tradingsymbol"], exchange="NFO", transaction_type="SELL",
                            quantity=65, price=122.9, order_id="o2")])
        meta = {"symbol": "NIFTY", "kind": "index", "expiry": "2026-12-15", "lot": 65, "lots": 1,
                "max_profit": 179.9, "max_loss": 120.1, "entry_net": -120.1}
        rec = ts.register(FakeKite({}, {}), prop, meta)
        self.assertEqual(rec["entry_value"], 123.0)          # filled 245 / 122: 2.9 worse than quoted
        self.assertEqual(rec["max_profit"], 177.0)
        self.assertEqual(rec["max_loss"], 123.0)
        self.assertEqual(rec["stop"], -61.5)
        self.assertIn("p1", ts.open_positions())


class Tick(Temp):
    def setUp(self):
        super().setUp()
        from kite import safe_exit
        self._sleep, safe_exit.SLEEP = safe_exit.SLEEP, lambda s: None

    def tearDown(self):
        from kite import safe_exit
        safe_exit.SLEEP = self._sleep
        super().tearDown()

    S, L = LEGS[1]["tradingsymbol"], LEGS[0]["tradingsymbol"]

    def ex(self, buy, sell, held=True, **kw):
        from tests.fake_exchange import Exchange
        net = {self.L: 65 if held else 0, self.S: -65 if held else 0}
        return Exchange(net=net, book={self.L: buy, self.S: sell}, **kw)

    def run_tick(self, ex, msgs, now=NOW, today=date(2026, 12, 7)):
        from tests.fake_exchange import FakeOM
        return ts.tick(ex, FakeOM(ex), msgs.append, now, today)

    def test_stop_trails_then_exits_shorts_first(self):
        self.seed()
        msgs = []
        self.run_tick(self.ex((300, 302), (140, 142)), msgs)        # value 160 → P&L +40 (22% of max profit)
        self.assertEqual(ts.load()["p1"]["stop"], -60.0)
        self.run_tick(self.ex((330, 332), (150, 152)), msgs)        # value 180 → +60 (33%) → breakeven
        self.assertEqual(ts.load()["p1"]["stop"], 0.0)
        self.assertIn("STOP MOVED", msgs[-1])
        ex = self.ex((260, 262), (141, 143))                       # value 119 → −1: at/below stop
        self.run_tick(ex, msgs)
        self.assertEqual(ex.calls, [])                             # first check only
        self.run_tick(ex, msgs)
        self.assertEqual(ex.calls, [(self.S, "BUY", 65), (self.L, "SELL", 65)])   # short bought back first
        self.assertEqual(ex.net, {self.L: 0, self.S: 0})
        self.assertIn("STOP HIT", msgs[-1])
        self.assertEqual(ts.load()["p1"]["status"], "closed")

    def test_recovering_resets_confirmation(self):
        self.seed(stop=0.0, peak=60.0)
        ex1, ex2 = self.ex((260, 262), (141, 143)), self.ex((330, 332), (150, 152))
        for ex in (ex1, ex2, ex1):
            self.run_tick(ex, [])
        self.assertEqual(ex1.calls + ex2.calls, [])

    def test_unfilled_buy_back_keeps_long_and_retries(self):
        self.seed(stop=0.0, peak=60.0)
        msgs = []
        ex = self.ex((260, 262), (141, 143), unfilled={self.S})
        self.run_tick(ex, msgs)
        self.run_tick(ex, msgs)
        self.assertNotIn((self.L, "SELL", 65), ex.calls)           # hedge kept
        self.assertEqual(ex.net[self.L], 65)
        self.assertIn("NOT sold", msgs[-1])
        self.assertEqual(ts.load()["p1"]["status"], "open")         # retried on later checks
        ex.unfilled.clear()
        self.run_tick(ex, msgs)
        self.run_tick(ex, msgs)
        self.assertEqual(ts.load()["p1"]["status"], "closed")
        self.assertEqual(ex.net, {self.L: 0, self.S: 0})

    def test_partial_buy_back_sells_nothing(self):
        self.seed(stop=0.0, peak=60.0)
        ex = self.ex((260, 262), (141, 143), partial={self.S: 30})
        self.run_tick(ex, [])
        self.run_tick(ex, [])
        self.assertNotIn(self.L, [c[0] for c in ex.calls])
        self.assertEqual(ex.net[self.S], -35)                      # 30 of 65 bought back
        self.assertEqual(ex.net[self.L], 65)                       # long kept: still hedged

    def test_closed_by_hand(self):
        self.seed()
        msgs = []
        self.run_tick(self.ex((300, 302), (140, 142), held=False), msgs)
        self.assertEqual(ts.load()["p1"]["status"], "closed_outside")
        self.assertIn("no longer", msgs[0])

    def test_stock_closed_on_expiry_day(self):
        self.seed(kind="stock", expiry="2026-12-29")
        msgs = []
        ex = self.ex((300, 302), (140, 142))
        self.run_tick(ex, msgs, datetime(2026, 12, 29, 14, 5), date(2026, 12, 29))
        self.assertEqual(len(ex.calls), 2)
        self.assertIn("EXPIRY EXIT", msgs[0])

    def test_invalidation_near_close(self):
        self.seed(spot_key="NSE:NIFTY 50", invalid_below=25700.0)
        msgs = []
        ex = self.ex((300, 302), (140, 142))
        ex.book["NIFTY 50"] = (25600.0, 25600.0)
        self.run_tick(ex, msgs, datetime(2026, 12, 7, 15, 0))      # before 15:20: not judged
        self.assertEqual(ex.calls, [])
        self.run_tick(ex, msgs, datetime(2026, 12, 7, 15, 21))
        self.assertEqual(len(ex.calls), 2)
        self.assertIn("INVALIDATED", msgs[-1])

    def test_outside_market_hours_does_nothing(self):
        self.seed()
        ex = self.ex((1, 2), (1, 2))
        self.assertEqual(self.run_tick(ex, [], datetime(2026, 12, 7, 16, 0)), [])
        self.assertEqual(ex.calls, [])


STRIKES = [25500.0 + 50 * i for i in range(20)]   # 25500 .. 26450


def setUpModule():
    global _meta_dir, _meta_patch
    _meta_dir = tempfile.TemporaryDirectory()
    _meta_patch = mock.patch.object(mp, "META_FILE", Path(_meta_dir.name) / "pick_meta.json")
    _meta_patch.start()
    from scanner import forward_log
    global _fwd_patch
    _fwd_patch = mock.patch.object(forward_log, "DB_FILE", Path(_meta_dir.name) / "forward.db")
    _fwd_patch.start()
    global _paper_patch
    _paper_patch = mock.patch.object(mp, "PAPER_FILE", Path(_meta_dir.name) / "paper.json")
    _paper_patch.start()


def tearDownModule():
    _meta_patch.stop()
    _fwd_patch.stop()
    _paper_patch.stop()
    _meta_dir.cleanup()


class Picks(unittest.TestCase):
    def test_vertical_strikes(self):
        legs = mp._vertical("bull_call", STRIKES, 25699, 356)
        self.assertEqual([(l["side"], l["type"], l["strike"]) for l in legs], [("B", "C", 25700.0), ("S", "C", 26050.0)])
        legs = mp._vertical("bull_put", STRIKES, 26200, 356, anchor=26000)
        self.assertEqual([(l["side"], l["strike"]) for l in legs], [("S", 26000.0), ("B", 25650.0)])
        legs = mp._vertical("bear_call", STRIKES, 25699, 356, anchor=25790)
        self.assertEqual([(l["side"], l["strike"]) for l in legs], [("S", 25800.0), ("B", 26150.0)])
        self.assertIsNone(mp._vertical("bear_put", STRIKES, 25520, 356))     # lower strike off the chain

    def test_cross_legs(self):
        idea = {"legs": [{"side": "B", "bid": 240, "ask": 246.02, "source": "mid"},
                         {"side": "S", "bid": 121.98, "ask": 124, "source": "mid"}]}
        self.assertEqual([l["price"] for l in mp.cross_legs(idea)], [246.05, 121.95])
        idea["legs"][0]["source"] = "ltp"
        self.assertIsNone(mp.cross_legs(idea))

    def test_report_ideas_age_and_expiry(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(mp, "REPORTS", Path(d)):
            Path(d, "2026-12-04_ideas.json").write_text(json.dumps({"ideas": [
                {"id": "a", "expiry": "2026-12-15"}, {"id": "b", "expiry": "2026-12-08"}]}))
            Path(d, "2026-11-20_ideas.json").write_text(json.dumps({"ideas": [{"id": "old", "expiry": "2026-12-29"}]}))
            ideas, src = mp.report_ideas(date(2026, 12, 7))
            self.assertEqual(([i["id"] for i in ideas], src), (["a"], "2026-12-04_ideas.json"))
            self.assertEqual(mp.report_ideas(date(2026, 12, 12))[0], [])          # too old

    def _priced(self):
        legs = [{"side": "B", "type": "C", "strike": 25800.0, "tradingsymbol": "NIFTY26D1525800CE", "exchange": "NFO",
                 "bid": 240.0, "ask": 246.0, "mid": 243.0, "source": "mid", "price": 243.0},
                {"side": "S", "type": "C", "strike": 26100.0, "tradingsymbol": "NIFTY26D1526100CE", "exchange": "NFO",
                 "bid": 122.0, "ask": 124.0, "mid": 123.0, "source": "mid", "price": 123.0}]
        good = {"symbol": "NIFTY", "expiry": "2026-12-15", "direction": "bullish", "setup": "break_up",
                "strategy": "Bull call spread", "legs": legs, "lot": 65, "spot": 25699.0, "selected": True,
                "size": {"lots": 1}, "pop": 40.0, "pop_market": 41.0, "ev_net": 2.0,
                "vol": {"atm_iv": 15.8, "rv20": 16.8, "signal": "fair"}, "edge": {"grade": "unproven"},
                "thesis": "test", "invalidation": "close below 25,009"}
        bad = {"symbol": "TCS", "strategy": "Bull call spread", "selected": False, "skip_reason": "EV not positive"}
        return {"ideas": [good, bad], "vix": 15.1, "regime": "normal_volatility"}

    @mock.patch("core.automation_mode.automated", return_value=True)   # these test live picks / auto exits
    def test_run_sends_proposal_with_risk_and_profit(self, _am=None):
        sent, made = [], []

        def create_proposal(**kw):
            made.append(kw)
            return SimpleNamespace(proposal_id="pp1", status=SimpleNamespace(value="pending"),
                                   error="Checklist warnings: Entry after 11:00 AM IST")

        om = SimpleNamespace(create_proposal=create_proposal)
        plan = {"account": {"capital_allocated": 500000}, "risk": {"max_risk_per_trade_pct": 2,
                "max_risk_per_trade_inr": 10000, "max_lots_per_position": 2}, "regimes": {},
                "automation": {"picks_mode": "live"}}
        with mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "2026-12-04_ideas.json")), \
                mock.patch.object(mp.tq, "evaluate_ideas", return_value=self._priced()), \
                mock.patch.object(mp.tq, "load_plan", return_value=plan):
            res = mp.run(object(), om, lambda t, b=None: sent.append((t, b)), today=date(2026, 12, 7), force=True)
        self.assertEqual(res["sent"], ["pp1"])
        text, buttons = sent[0]
        self.assertIn("MAX RISK ₹8,060", text)                # (246 − 122 = 124) × 65
        self.assertIn("MAX PROFIT ₹11,440", text)             # (300 − 124 = 176) × 65
        self.assertIn("Entry after 11:00", text)
        self.assertEqual(buttons[0][0]["callback_data"], "approve:pp1:limit")
        kw = made[0]
        self.assertEqual([l["price"] for l in kw["legs"]], [246.0, 122.0])
        self.assertEqual(kw["max_risk_inr"], 124.0 * 65)
        self.assertTrue(kw["setup_reason"].startswith("setup:break_up"))
        self.assertTrue(mp.is_pick("pp1"))
        mp._meta.clear()

    def test_paper_mode_sends_no_proposal_and_no_buttons(self):
        sent = []
        plan = {"account": {"capital_allocated": 500000}, "risk": {"max_risk_per_trade_pct": 2,
                "max_risk_per_trade_inr": 10000, "max_lots_per_position": 2}, "regimes": {},
                "automation": {"picks_mode": "paper", "picks_max_lots": 1}}

        def no_orders(**kw):
            raise AssertionError("paper mode must not create a proposal")

        with mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                mock.patch.object(mp.tq, "evaluate_ideas", return_value=self._priced()), \
                mock.patch.object(mp.tq, "load_plan", return_value=plan):
            res = mp.run(object(), SimpleNamespace(create_proposal=no_orders),
                         lambda t, b=None, silent=False: sent.append((t, b)), today=date(2026, 12, 7), force=True)
        self.assertEqual((res["mode"], res["sent"]), ("paper", ["paper-20261207-1"]))
        text, buttons = sent[0]
        self.assertTrue(text.startswith("PAPER PICK (no order placed)"))
        self.assertIn("/forward", text)
        self.assertEqual(buttons[0][0]["callback_data"], "real:paper-20261207-1")
        self.assertIn("Place for real", buttons[0][0]["text"])
        saved = mp._load_paper()["paper-20261207-1"]
        self.assertEqual((saved["day"], saved["lots"], saved["idea"]["legs"][0]["tradingsymbol"]),
                         ("2026-12-07", 1, "NIFTY26D1525800CE"))
        self.assertFalse(mp.is_pick("paper-20261207-1"))
        self.assertEqual(mp.picks_mode(), mp.picks_mode())          # reads the plan without error

    def test_run_says_when_nothing_qualifies(self):
        sent = []
        priced = {"ideas": [{"symbol": "TCS", "strategy": "x", "selected": False, "skip_reason": "EV not positive"}]}
        with mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                mock.patch.object(mp.tq, "evaluate_ideas", return_value=priced):
            mp.run(object(), SimpleNamespace(), lambda t, b=None: sent.append(t), today=date(2026, 12, 7), force=True)
        self.assertIn("Standing aside", sent[0])

    def test_due_window(self):
        mp._last_run.clear()
        mp._slots_done.clear()
        self.assertTrue(mp.due(datetime(2026, 12, 7, 9, 30)))
        self.assertFalse(mp.due(datetime(2026, 12, 7, 9, 29)))
        self.assertFalse(mp.due(datetime(2026, 12, 5, 9, 31)))   # Saturday



class Settings(Temp):
    def test_widths_and_narrow_vertical(self):
        self.assertEqual(mp.widths(STRIKES, 356), [7, 4, 2])
        legs = mp._vertical("bull_call", STRIKES, 25699, 356, n=2)
        self.assertEqual([l["strike"] for l in legs], [25700.0, 25800.0])

    @mock.patch("core.automation_mode.automated", return_value=True)   # these test live picks / auto exits
    def test_lot_cap_from_plan(self, _am=None):
        sent, made = [], []
        priced = Picks()._priced()
        priced["ideas"][0]["size"] = {"lots": 2}

        def create_proposal(**kw):
            made.append(kw)
            return SimpleNamespace(proposal_id="pp2", status=SimpleNamespace(value="pending"), error="")

        plan = {"account": {"capital_allocated": 500000}, "risk": {"max_risk_per_trade_pct": 5,
                "max_risk_per_trade_inr": 50000, "max_lots_per_position": 2}, "regimes": {},
                "automation": {"picks_max_lots": 1, "picks_mode": "live"}}
        with mock.patch.object(mp, "report_ideas", return_value=([{"id": "x", "symbol": "NIFTY"}], "f")), \
                mock.patch.object(mp.tq, "evaluate_ideas", return_value=priced), \
                mock.patch.object(mp.tq, "load_plan", return_value=plan):
            mp.run(object(), SimpleNamespace(create_proposal=create_proposal), lambda t, b=None: sent.append(t),
                   today=date(2026, 12, 7), force=True)
        self.assertEqual(made[0]["num_lots"], 1)
        self.assertIn("1 lot × 65", sent[0])
        mp._meta.clear()

    def test_heartbeat_written_in_market_hours(self):
        hb = Path(self.dir.name) / "hb.json"
        with mock.patch.object(ts, "HEARTBEAT_FILE", hb):
            ts.tick(FakeKite({}, {}), FakeOM(), print, NOW, date(2026, 12, 7))
            self.assertEqual(json.loads(hb.read_text())["at"], NOW.isoformat(timespec="seconds"))

    def test_entry_time_from_plan(self):
        from core.risk_manager import RiskManager
        rm = RiskManager.__new__(RiskManager)
        rm._risk = {"entry_after": "09:30"}
        self.assertEqual(rm._entry_after(), "09:30")
        rm._risk = {}
        self.assertEqual(rm._entry_after(), "11:00")
        rm._risk = {"entry_after": "bad"}
        self.assertEqual(rm._entry_after(), "11:00")

    def test_engine_proposals_switch(self):
        from scanner import telegram_ops as tg
        with mock.patch("scanner.trade_quality.load_plan", return_value={"automation": {"engine_proposals": False}}):
            self.assertFalse(tg._automation("engine_proposals", True))
            self.assertIsNone(tg._engine_check(object()))       # returns before touching Kite
        with mock.patch("scanner.trade_quality.load_plan", side_effect=OSError):
            self.assertTrue(tg._automation("engine_proposals", True))


if __name__ == "__main__":
    unittest.main()
