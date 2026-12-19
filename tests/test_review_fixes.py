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
        unwind = [c for c in ex.calls if c[0] != "S2"][3:]           # S2 was tried (refused) before the unwind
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
            self.assertEqual([{k: o[k] for k in ("id", "pnl", "known")} for o in out],
                             [{"id": tid, "pnl": -700.0, "known": True}])   # charges are 0 here: no turnover in the net rows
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
        # isolate from the live account ledger and value file
        rm.ledger_path = db.parent / "no_ledger.json"
        rm.value_path = db.parent / "no_value.json"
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
        prop = SimpleNamespace(proposal_id="p", status=OrderStatus.PENDING, legs=[], strategy="x",
                               underlying="NIFTY", spot_at_entry=100.0,
                               expiry=(datetime.now().date() + timedelta(days=30)).isoformat(),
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
        with mock.patch("scanner.order_rules.in_execution_window", return_value=True):
            out = approval.approve(om, None, "p", ttl_sec=900)
        self.assertFalse(out["ok"])
        self.assertEqual(calls, [])
        self.assertEqual(prop.status, OrderStatus.REJECTED)

    def test_fresh_proposal_placed(self):
        from scanner import approval
        om, calls, _ = self.om(10)
        with mock.patch("scanner.morning_picks.is_pick", return_value=False), \
                mock.patch("scanner.order_rules.in_execution_window", return_value=True), \
                mock.patch("scanner.approval._spot_now", return_value=100.0), \
                mock.patch("scanner.approval._spread_block", return_value=None):
            out = approval.approve(om, None, "p", ttl_sec=900)
        self.assertTrue(out["ok"])
        self.assertEqual(calls, ["p"])


class RiskReport(unittest.TestCase):
    """Sent only with open positions, and only when P&L is worse than at the last report sent."""

    def setUp(self):
        from scanner import portfolio_watch as pw
        self.pw = pw
        pw._last_report, pw._last_sent_pnl, pw._last_sent_day = 0.0, None, None
        self.t = 0.0
        self.sent = []

    def check(self, pnl, rows=True):
        self.t += 600
        snap = {"summary": {"total_pnl": pnl, "breached": False, "limit": 40000, "limit_used_pct": 0,
                            "net_delta_units": 0},
                "rows": [{"side": "SHORT", "strike": 100, "type": "PE", "quantity": -65, "pnl": 0,
                          "distance_pct": 1, "itm_chance_pct": 10}] if rows else [],
                "updated_at": "2026-12-07T11:00:00"}
        with mock.patch.object(self.pw, "snapshot", return_value=snap):
            self.pw.tick(object(), lambda t, b=None: self.sent.append(t) or True, 40000,
                         now=datetime(2026, 12, 7, 11, 0), clock=lambda: self.t)
        return len(self.sent)

    def test_rules(self):
        self.assertEqual(self.check(0, rows=False), 0)      # no positions: nothing
        self.assertEqual(self.check(-1000), 1)              # first with positions: baseline report
        self.assertEqual(self.check(-1000), 1)              # unchanged: nothing
        self.assertEqual(self.check(-1300), 1)              # worse by less than ₹500: nothing
        self.assertEqual(self.check(2000), 1)               # better: nothing
        self.assertEqual(self.check(-1600), 2)              # worse by ₹600 than the last report sent
        self.assertIn("Worse by ₹600", self.sent[-1])
        self.assertEqual(self.check(-1700), 2)              # compared with -1600 now
        self.assertEqual(self.check(0, rows=False), 2)      # closed out
        self.assertEqual(self.check(-200), 3)               # new position: new baseline


class HourlyMerged(unittest.TestCase):
    def test_one_message_with_pnl(self):
        from scanner import connection_watch as cw
        cw._hourly_sent.clear()
        sent = []
        with mock.patch.object(cw, "EXTRA_TEXT", lambda: "Today: +₹0 · daily loss limit ₹40,000"):
            cw._hourly(sent.append, datetime(2026, 12, 7, 10, 1), mode="market")
        self.assertEqual(len(sent), 1)
        self.assertIn("Kestrel health", sent[0])
        self.assertIn("daily loss limit", sent[0])


class McxAndNotifications(unittest.TestCase):
    def test_mcx_close_follows_us_dst(self):
        from datetime import date
        from scanner import sessions
        self.assertEqual(sessions.mcx_close_min(date(2026, 12, 7)), 23 * 60 + 55)   # US standard time
        self.assertEqual(sessions.mcx_close_min(date(2026, 7, 6)), 23 * 60 + 30)    # US daylight time

    def _tick(self, at, has_mcx):
        from scanner import portfolio_watch as pw
        pw._last_report, pw._last_sent_pnl, pw._last_sent_day = 0.0, None, None
        calls, sent = [], []
        snap = {"summary": {"total_pnl": -500, "breached": False, "limit": 40000, "limit_used_pct": 1,
                            "net_delta_units": 0},
                "rows": [{"kind": "other", "side": "LONG", "exchange": "MCX", "tradingsymbol": "CRUDEOIL26DECFUT",
                          "quantity": 1, "pnl": -500, "day_pnl": -500}],
                "updated_at": at.isoformat(), "has_mcx": has_mcx}

        def fake_snapshot(kite, limit):
            calls.append(1)
            return snap
        with mock.patch.object(pw, "snapshot", fake_snapshot):
            pw.tick(object(), lambda t, b=None, silent=False: sent.append((t, silent)) or True, 40000,
                    now=at, clock=lambda: 10**9)
        return calls, sent

    def test_watch_runs_to_mcx_close_only_with_mcx(self):
        calls, sent = self._tick(datetime(2026, 12, 7, 21, 0), has_mcx=True)
        self.assertEqual(len(sent), 1)
        self.assertIn("MCX:CRUDEOIL26DECFUT", sent[0][0])
        self.assertTrue(sent[0][1])                                    # silent
        calls, sent = self._tick(datetime(2026, 12, 7, 21, 0), has_mcx=False)
        self.assertEqual(sent, [])
        calls, sent = self._tick(datetime(2026, 12, 7, 23, 56), has_mcx=True)   # after the MCX close
        self.assertEqual((calls, sent), ([], []))

    def test_flatten_closes_mcx_options_not_futures(self):
        from scanner import portfolio_watch as pw
        from tests.fake_exchange import Exchange, FakeOM

        class McxExchange(Exchange):
            def positions(self):
                return {"net": [{"tradingsymbol": s, "quantity": q, "exchange": "MCX", "pnl": 0, "m2m": 0}
                                for s, q in self.net.items()]}
        self._sleep, safe_exit.SLEEP = safe_exit.SLEEP, lambda s: None
        self.addCleanup(setattr, safe_exit, "SLEEP", self._sleep)
        ex = McxExchange(net={"CRUDEOIL26DEC5000CE": -2, "CRUDEOIL26DEC5200CE": 2, "GOLD26DECFUT": 1})
        with mock.patch.object(pw, "_instruments", lambda kite: []):
            msg = pw.flatten(ex, FakeOM(ex))
        self.assertEqual(ex.calls, [("CRUDEOIL26DEC5000CE", "BUY", 2), ("CRUDEOIL26DEC5200CE", "SELL", 2)])
        self.assertIn("GOLD26DECFUT", msg)

    def test_hourly_only_with_positions_and_silent(self):
        from scanner import connection_watch as cw
        cw._hourly_sent.clear()
        sent = []
        notify = lambda t, b=None, silent=False: sent.append(silent)
        with mock.patch.object(cw, "SHOULD_SEND", lambda now: False):
            self.assertFalse(cw._hourly(notify, datetime(2026, 12, 7, 22, 1), mode="market"))
        cw._hourly_sent.clear()
        with mock.patch.object(cw, "SHOULD_SEND", lambda now: True):
            self.assertTrue(cw._hourly(notify, datetime(2026, 12, 7, 22, 1), mode="market"))
        self.assertEqual(sent, [True])

    def test_hourly_gate_uses_session(self):
        from scanner import telegram_ops as tg
        mcx = [{"tradingsymbol": "CRUDEOIL26DECFUT", "exchange": "MCX", "quantity": 1}]
        fo = [{"tradingsymbol": "NIFTY26D1525800CE", "exchange": "NFO", "quantity": 65}]
        with mock.patch.object(tg, "_net_rows", return_value=mcx):
            self.assertTrue(tg._hourly_due(datetime(2026, 12, 7, 22, 0)))
        with mock.patch.object(tg, "_net_rows", return_value=fo):
            self.assertFalse(tg._hourly_due(datetime(2026, 12, 7, 22, 0)))
            self.assertTrue(tg._hourly_due(datetime(2026, 12, 7, 11, 0)))
        with mock.patch.object(tg, "_net_rows", return_value=[]):
            self.assertFalse(tg._hourly_due(datetime(2026, 12, 7, 11, 0)))

    def test_silent_payload(self):
        from scanner import telegram_ops as tg
        bot = tg._Bot("t", "1")
        seen = []
        bot.call = lambda method, payload, timeout=35: seen.append(payload) or {}
        bot.send("x", silent=True)
        bot.send("y")
        self.assertTrue(seen[0]["disable_notification"])
        self.assertNotIn("disable_notification", seen[1])

    def test_day_summaries(self):
        from scanner import telegram_ops as tg
        tg._sent_today.clear()
        net = [{"tradingsymbol": "NIFTY26D1525800CE", "exchange": "NFO", "quantity": 0, "m2m": 1200},
               {"tradingsymbol": "CRUDEOIL26DECFUT", "exchange": "MCX", "quantity": 1, "m2m": -300}]
        sent = []
        bot = SimpleNamespace(send=lambda t, b=None, silent=False: sent.append((t, silent)))
        with mock.patch.object(tg, "_net_rows", return_value=net), \
                mock.patch.dict(tg._ctx, {"risk": None, "journal": None}):
            tg._day_summaries(bot, datetime(2026, 12, 7, 15, 36))
            self.assertEqual(len(sent), 1)
            self.assertIn("F&O close", sent[0][0])
            self.assertIn("MCX ₹-300", sent[0][0])
            self.assertTrue(sent[0][1])
            tg._day_summaries(bot, datetime(2026, 12, 7, 23, 50))      # MCX still trading (closes 23:55)
            self.assertEqual(len(sent), 1)
            tg._day_summaries(bot, datetime(2026, 12, 7, 23, 57))
            self.assertEqual(len(sent), 2)
            self.assertIn("MCX close", sent[1][0])
        tg._sent_today.clear()


class OneTapLogin(unittest.TestCase):
    def test_link_at_845_then_reminder_at_920(self):
        from scanner import telegram_ops as tg
        tg._sent_today.clear()
        sent = []
        bot = SimpleNamespace(send=lambda t, b=None, silent=False: sent.append((t, b)))
        with mock.patch.object(tg, "_kite", return_value=None), \
                mock.patch("scanner.trade_quality.is_trading_day", return_value=True):
            tg._login_nudge(bot, datetime(2026, 12, 7, 8, 40))
            self.assertEqual(sent, [])                                   # too early
            tg._login_nudge(bot, datetime(2026, 12, 7, 8, 45))
            tg._login_nudge(bot, datetime(2026, 12, 7, 9, 0))
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][1][0][0]["url"], tg.login_link())
            self.assertTrue(tg.login_link().endswith("/auth/start"))
            tg._login_nudge(bot, datetime(2026, 12, 7, 9, 21))
            self.assertEqual(len(sent), 2)
            tg._login_nudge(bot, datetime(2026, 12, 7, 9, 25))
            self.assertEqual(len(sent), 2)
        tg._sent_today.clear()
        class LiveKite:
            def profile(self):
                return {"user_id": "X"}

        with mock.patch.object(tg, "_kite", return_value=LiveKite()):
            tg._login_nudge(bot, datetime(2026, 12, 7, 8, 50))           # already logged in: nothing
        self.assertEqual(len(sent), 2)

        class DeadKite:
            def profile(self):
                raise RuntimeError("Invalid token")

        tg._sent_today.clear()
        with mock.patch.object(tg, "_kite", return_value=DeadKite()):
            tg._login_nudge(bot, datetime(2026, 12, 7, 8, 50))           # object exists but Kite refuses: nudge
        self.assertEqual(len(sent), 3)
        tg._sent_today.clear()


class ApiGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        from unittest import mock
        from fastapi.testclient import TestClient
        # the live .env is not needed for these route checks; skip loading it
        # and keep the app's log and proposal files out of the live data folder
        cls._tmp = tempfile.TemporaryDirectory()
        with mock.patch.dict("os.environ", {"KESTREL_DATA_DIR": cls._tmp.name}), \
                mock.patch("dotenv.main.DotEnv.dict", return_value={}):
            import app
        cls.client = TestClient(app.app)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_state_change_needs_client_header(self):
        r = self.client.post("/api/trade/reject/nope")
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/api/trade/reject/nope", headers={"X-Kestrel-Client": "test"})
        self.assertNotEqual(r.status_code, 403)

    def test_login_start_redirects_to_zerodha(self):
        import app
        fake = SimpleNamespace(is_authenticated=False,
                               get_login_url=lambda: "https://kite.zerodha.com/connect/login?api_key=x&v=3")
        with mock.patch.object(app, "kite_auth", fake), mock.patch.object(app, "_kite_available", True):
            r = self.client.get("/auth/start", follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r.headers["location"].startswith("https://kite.zerodha.com/connect/login"))

    def test_both_callback_addresses_exist(self):
        for path in ("/auth/callback", "/api/kite/callback"):
            r = self.client.get(path)                  # no token: the "not completed" page, not a 404
            self.assertEqual(r.status_code, 400)
            self.assertIn("Login not completed", r.text)

    def test_other_sites_get_no_cors(self):
        r = self.client.options("/api/trade/reject/nope", headers={
            "Origin": "https://evil.example", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-kestrel-client"})
        self.assertNotEqual(r.headers.get("access-control-allow-origin"), "https://evil.example")
        self.assertNotEqual(r.headers.get("access-control-allow-origin"), "*")


if __name__ == "__main__":
    unittest.main()
