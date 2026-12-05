"""Tests for the review fixes: entry unwind, proposal persistence, journal schema and sync, risk P&L and
drawdown, Kite day P&L, pricing model, edge and correlation rules, pick invalidation, approval window,
and the API guard."""
import json
import math
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    from kite.order_manager import OrderManager, OrderStatus
except Exception:
    from tests.test_resilience import _ensure_kiteconnect
    _ensure_kiteconnect()
    from kite.order_manager import OrderManager, OrderStatus

from kite import safe_exit
from tests.fake_exchange import Exchange
from tests.test_order_flow import FakeJournal, FakeRisk


class EntryExchange(Exchange):
    """Exchange that also takes entry orders through kite.place_order, like the order manager sends."""

    def place_order(self, **kw):
        ok, r = self.submit(kw["tradingsymbol"], kw["transaction_type"], kw["quantity"], kw.get("price") or 0)
        if not ok:
            raise Exception(r)
        return r


IC = [{"tradingsymbol": "L1", "transaction_type": "BUY", "quantity": 65, "price": 10},
      {"tradingsymbol": "L2", "transaction_type": "BUY", "quantity": 65, "price": 10},
      {"tradingsymbol": "S1", "transaction_type": "SELL", "quantity": 65, "price": 20},
      {"tradingsymbol": "S2", "transaction_type": "SELL", "quantity": 65, "price": 20}]


class Quiet(unittest.TestCase):
    def setUp(self):
        self._sleep, safe_exit.SLEEP = safe_exit.SLEEP, lambda s: None
        self._wait = mock.patch.object(OrderManager, "_wait_filled",
                                       lambda self, oid, timeout=15: self._kite.order_history(oid)[-1]["status"])
        self._wait.start()

    def tearDown(self):
        safe_exit.SLEEP = self._sleep
        self._wait.stop()


class EntryUnwind(Quiet):
    def place(self, ex):
        om = OrderManager(ex, FakeRisk(), FakeJournal())
        p = om.create_proposal(underlying="NIFTY", strategy="iron_condor", legs=IC, lot_size=65, max_risk_inr=5000)
        return om.execute_proposal(p.proposal_id)

    def test_second_short_fails_first_short_is_bought_back_first(self):
        ex = EntryExchange(reject={"S2"})
        res = self.place(ex)
        self.assertEqual(res["status"], "partial")
        unwind = ex.calls[4:]
        self.assertEqual(unwind[0], ("S1", "BUY", 65))             # the naked short goes first
        self.assertEqual({c[:2] for c in unwind[1:]}, {("L1", "SELL"), ("L2", "SELL")})
        self.assertEqual({s: q for s, q in ex.net.items() if q}, {})

    def test_partly_filled_short_is_unwound(self):
        ex = EntryExchange(partial={"S1": 30})
        self.place(ex)
        self.assertIn(("S1", "BUY", 30), ex.calls)                 # only what filled
        self.assertEqual({s: q for s, q in ex.net.items() if q}, {})

    def test_full_fill_records_fills(self):
        ex = EntryExchange()
        om = OrderManager(ex, FakeRisk(), FakeJournal())
        p = om.create_proposal(underlying="NIFTY", strategy="iron_condor", legs=IC, lot_size=65, max_risk_inr=5000)
        res = om.execute_proposal(p.proposal_id)
        self.assertEqual(res["status"], "placed")
        self.assertTrue(all(l.filled_quantity == 65 and l.average_price for l in p.legs))


class Persistence(unittest.TestCase):
    def test_proposals_survive_restart(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "proposals.json"
            om = OrderManager(EntryExchange(), FakeRisk(), FakeJournal(), state_file=f)
            p = om.create_proposal(underlying="NIFTY", strategy="iron_condor", legs=IC, lot_size=65, max_risk_inr=5000)
            om._proposals[p.proposal_id].status = OrderStatus.PLACING
            om._save()
            om2 = OrderManager(EntryExchange(), FakeRisk(), FakeJournal(), state_file=f)
            q = om2.get_proposal(p.proposal_id)
            self.assertEqual(q.status, OrderStatus.PARTIAL)          # interrupted: treated as open
            self.assertEqual([l.tradingsymbol for l in q.legs], ["L1", "L2", "S1", "S2"])


class JournalSchema(unittest.TestCase):
    OLD = ("CREATE TABLE trades (id TEXT PRIMARY KEY, trade_date TEXT, underlying TEXT, strategy TEXT, "
           "direction TEXT, status TEXT, pnl_net REAL DEFAULT 0, max_risk REAL DEFAULT 0, margin_used REAL "
           "DEFAULT 0, followed_plan INTEGER DEFAULT 1, entry_ts TEXT, exit_ts TEXT, data TEXT)")

    def test_old_empty_table_replaced_and_insert_works(self):
        from core.models import TradeEntry
        from core.trade_journal import TradeJournal
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "j.db"
            c = sqlite3.connect(db); c.execute(self.OLD); c.commit(); c.close()
            j = TradeJournal(str(db))
            self.assertTrue(j.log_trade(TradeEntry(underlying="NIFTY", strategy="x")))

    def test_old_table_with_rows_kept(self):
        from core.trade_journal import TradeJournal
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "j.db"
            c = sqlite3.connect(db); c.execute(self.OLD); c.execute("INSERT INTO trades (id) VALUES ('a')")
            c.commit(); c.close()
            TradeJournal(str(db))
            c = sqlite3.connect(db)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM trades_legacy").fetchone()[0], 1)
            c.close()


class JournalSync(unittest.TestCase):
    def test_trade_closed_when_legs_gone(self):
        from core import journal_sync
        from core.models import TradeEntry
        from core.trade_journal import TradeJournal
        with tempfile.TemporaryDirectory() as d:
            j = TradeJournal(str(Path(d) / "j.db"))
            legs = [{"tradingsymbol": "L1", "transaction_type": "BUY", "quantity": 65, "filled_quantity": 65},
                    {"tradingsymbol": "S1", "transaction_type": "SELL", "quantity": 65, "filled_quantity": 65}]
            tid = j.log_trade(TradeEntry(underlying="NIFTY", strategy="x", status="entered", legs=legs,
                                         notes="Proposal abc"))
            held = SimpleNamespace(positions=lambda: {"net": [
                {"tradingsymbol": "L1", "quantity": 65, "pnl": 0}, {"tradingsymbol": "S1", "quantity": -65, "pnl": 0}]})
            self.assertEqual(journal_sync.sync(held, j), [])
            gone = SimpleNamespace(positions=lambda: {"net": [
                {"tradingsymbol": "L1", "quantity": 0, "pnl": -1200.0},
                {"tradingsymbol": "S1", "quantity": 0, "pnl": 500.0}]})
            out = journal_sync.sync(gone, j)
            self.assertEqual(out, [{"id": tid, "pnl": -700.0, "known": True}])
            t = j.get_trade(tid)
            self.assertEqual((t["status"], t["pnl_net"]), ("exited", -700.0))


class RiskNumbers(unittest.TestCase):
    def rm(self, db):
        from core import risk_manager as r
        self.p = mock.patch.object(r, "DB_PATH", db)
        self.p.start()
        self.addCleanup(self.p.stop)
        rm = r.RiskManager.__new__(r.RiskManager)
        rm._capital, rm._risk = 500000, {}
        rm._init_db()
        rm.live_pnl_provider = lambda: -1000.0
        return rm

    def add(self, db, tid, pnl, exit_ts, status="exited"):
        c = sqlite3.connect(db)
        c.execute("INSERT INTO trades (id, trade_date, underlying, strategy, status, pnl_net, exit_ts) "
                  "VALUES (?, ?, 'NIFTY', 'x', ?, ?, ?)", (tid, exit_ts[:10], status, pnl, exit_ts))
        c.commit(); c.close()

    def test_drawdown_is_current_not_worst_ever(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "j.db"
            rm = self.rm(db)
            self.add(db, "a", -100000, "2026-01-01T10:00")      # 20% down
            self.add(db, "b", 100000, "2026-02-01T10:00")       # fully recovered
            self.assertEqual(rm._get_drawdown_pct(), 0)
            self.add(db, "c", -25000, "2026-03-01T10:00")
            self.assertEqual(rm._get_drawdown_pct(), 5.0)

    def test_weekly_uses_exit_date_plus_today(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "j.db"
            rm = self.rm(db)
            today = datetime.now()
            monday = today - timedelta(days=today.weekday())
            if today.weekday() > 0:
                self.add(db, "a", -5000, monday.strftime("%Y-%m-%dT10:00"))
            self.add(db, "b", -9999, (monday - timedelta(days=3)).strftime("%Y-%m-%dT10:00"))   # last week
            self.add(db, "c", -7777, today.strftime("%Y-%m-%dT10:00"))   # today: already in Kite's day P&L
            expect = (-5000 if today.weekday() > 0 else 0) - 1000
            self.assertEqual(rm._get_weekly_pnl(), expect)

    def test_partial_trades_count_as_open(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "j.db"
            rm = self.rm(db)
            self.add(db, "a", 0, "", status="partial")
            self.add(db, "b", 0, "", status="entered")
            self.assertEqual(rm._get_open_positions_count(), 2)


class DayPnl(unittest.TestCase):
    def test_m2m_not_since_entry(self):
        from scanner.position_risk import day_pnl
        self.assertEqual(day_pnl({"pnl": -30000, "m2m": -2000}), -2000)
        self.assertEqual(day_pnl({"pnl": -300}), -300)


class Model(unittest.TestCase):
    def legs(self, spec, spot=25700.0, days=8, iv=None):
        from scanner import trade_quality as tq
        t = days / 365
        fwd = spot * math.exp(tq.RISK_FREE * t)
        out = []
        for side, typ, k, v in spec:
            leg = {"side": side, "type": typ, "strike": k, "iv": v}
            leg["price"] = tq.leg_value(leg, fwd, v, t, tq.RISK_FREE)    # the market's own price
            out.append(leg)
        return out

    def test_no_view_means_no_ev_either_direction(self):
        from scanner import trade_quality as tq
        bear = self.legs([("B", "P", 25700, 15.8), ("S", "P", 25350, 17.5)])     # skew: OTM put richer
        bull = self.legs([("B", "C", 25700, 15.8), ("S", "C", 26050, 14.6)])
        self.assertAlmostEqual(tq.model_ev(bear, 25700, 8, 1.0), 0, places=6)
        self.assertAlmostEqual(tq.model_ev(bull, 25700, 8, 1.0), 0, places=6)

    def test_views_move_ev(self):
        from scanner import trade_quality as tq
        bear = self.legs([("B", "P", 25700, 15.8), ("S", "P", 25350, 17.5)])
        self.assertGreater(tq.model_ev(bear, 25700, 8, 1.0, drift_pct=-1.0), 0)
        self.assertLess(tq.model_ev(bear, 25700, 8, 1.0, drift_pct=1.0), 0)

    def test_edge_rules(self):
        from scanner.trade_quality import has_edge
        self.assertTrue(has_edge({"edge": {"grade": "supported"}, "net": -10})[0])
        self.assertTrue(has_edge({"edge": {"grade": "unproven"}, "vol": {"signal": "cheap"}, "net": -10})[0])
        self.assertFalse(has_edge({"edge": {"grade": "unproven"}, "vol": {"signal": "cheap"}, "net": 10})[0])
        self.assertTrue(has_edge({"edge": {"grade": "unproven"}, "vol": {"signal": "rich"}, "net": 10})[0])
        self.assertFalse(has_edge({"edge": {"grade": "unproven"}, "vol": {"signal": "fair"}, "net": -10})[0])

    def idea(self, sym, direction, score, grade="supported"):
        d = {"bullish": 1, "bearish": -1}[direction]
        return {"symbol": sym, "direction": direction, "dir": d, "score": score, "ev_net": 1.0,
                "liquidity": "ok", "edge": {"grade": grade}, "size": {"lots": 1}, "net": -10, "vol": {}}

    def test_opposite_bets_on_correlated_indices(self):
        from scanner.trade_quality import select_portfolio
        ideas = [self.idea("MIDCPNIFTY", "bullish", 0.3), self.idea("NIFTY", "bearish", 0.2)]
        select_portfolio(ideas, lambda a, b: 0.85, 3, 2)
        self.assertEqual([i["selected"] for i in ideas], [True, False])
        self.assertIn("opposite bet", ideas[1]["skip_reason"])

    def test_tiny_ev_skipped(self):
        from scanner.trade_quality import select_portfolio
        ideas = [self.idea("AXISBANK", "bullish", 0.004)]
        select_portfolio(ideas, lambda a, b: None, 3, 2)
        self.assertIn("too small", ideas[0]["skip_reason"])

    def test_require_edge(self):
        from scanner.trade_quality import select_portfolio
        ideas = [self.idea("NIFTY", "bearish", 0.3, grade="unproven")]
        select_portfolio(ideas, lambda a, b: None, 3, 2, require_edge=True)
        self.assertIn("no proven edge", ideas[0]["skip_reason"])


class Invalidation(unittest.TestCase):
    def test_levels(self):
        from scanner.morning_picks import already_invalid, invalid_levels
        sup, res = (25000.0, 25100.0), (26000.0, 26100.0)
        self.assertEqual(invalid_levels("near_support", "bull_put", sup, res)["invalid_below"], 25000.0)
        self.assertEqual(invalid_levels("break_up", "bull_call", sup, res)["invalid_below"], 25100.0)
        self.assertEqual(invalid_levels("near_resistance", "bear_call", sup, res)["invalid_above"], 26100.0)
        self.assertEqual(invalid_levels("break_down", "bear_put", sup, res)["invalid_above"], 26000.0)
        self.assertTrue(already_invalid(24900, {"invalid_below": 25000.0}))
        self.assertFalse(already_invalid(25050, {"invalid_below": 25000.0}))


class Approval(unittest.TestCase):
    def om(self, age_sec):
        calls = []
        prop = SimpleNamespace(proposal_id="p", status=OrderStatus.PENDING, legs=[],
                               timestamp=(datetime.now() - timedelta(seconds=age_sec)).isoformat())

        def execute(pid, emotion="calm"):
            calls.append(pid)
            return {"status": "placed", "placed": [{}], "error": ""}

        om = SimpleNamespace(get_proposal=lambda pid: prop, execute_proposal=execute,
                             reject_proposal=lambda pid, r: setattr(prop, "status", OrderStatus.REJECTED))
        return om, calls, prop

    def test_stale_proposal_refused(self):
        from scanner import approval
        om, calls, prop = self.om(1000)
        out = approval.approve(om, None, "p", ttl_sec=900)
        self.assertFalse(out["ok"])
        self.assertEqual(calls, [])
        self.assertEqual(prop.status, OrderStatus.REJECTED)

    def test_fresh_proposal_placed(self):
        from scanner import approval
        om, calls, _ = self.om(10)
        with mock.patch("scanner.morning_picks.is_pick", return_value=False):
            out = approval.approve(om, None, "p", ttl_sec=900)
        self.assertTrue(out["ok"])
        self.assertEqual(calls, ["p"])


class ApiGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        import app
        cls.client = TestClient(app.app)

    def test_state_change_needs_client_header(self):
        r = self.client.post("/api/trade/reject/nope")
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/api/trade/reject/nope", headers={"X-Kestrel-Client": "test"})
        self.assertNotEqual(r.status_code, 403)

    def test_other_sites_get_no_cors(self):
        r = self.client.options("/api/trade/reject/nope", headers={
            "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-kestrel-client"})
        self.assertNotEqual(r.headers.get("access-control-allow-origin"), "https://evil.example")
        self.assertNotEqual(r.headers.get("access-control-allow-origin"), "*")


if __name__ == "__main__":
    unittest.main()
