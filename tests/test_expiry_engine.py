"""Offline tests for scanner.expiry_engine and scanner.expiry_regime. No broker calls."""
import unittest

from scanner import expiry_engine as ee
from scanner import expiry_regime as rg

LOT = 65
STEP = 50.0
SPOT = 22000.0


def call_rows():
    # premium falls 0.25 per point of strike, so a 50-point wing earns 12.5 of credit
    out = []
    for k in range(21500, 22700, 50):
        ltp = max(1.0, 80 - 0.25 * (k - 22300))
        oi = 120000 if k in (22300, 22500) else 80000
        out.append({"strike": float(k), "ltp": round(ltp, 2), "oi": oi})
    return out


def put_rows():
    # premium rises 0.25 per point of strike, so a 50-point put wing earns 12.5 of credit
    out = []
    for k in range(21300, 22500, 50):
        ltp = max(1.0, 80 + 0.25 * (k - 21700))
        oi = 120000 if k in (21700, 21500) else 80000
        out.append({"strike": float(k), "ltp": round(ltp, 2), "oi": oi})
    return out


def regime(strategy="bear_call", name="BEAR"):
    return {"regime": name, "strategy": strategy, "reasons": [], "facts": {}}


def ctx(structure, strategy="bear_call", **over):
    c = {"regime": regime(strategy), "dte": 0, "minutes_now": 10 * 60, "expiry_trades_today": 0,
         "risk_ok": True, "risk_reason": "", "event_risk": False,
         "spot": SPOT, "max_pain": 22100.0, "spread_pct": 2.0, "structure": structure, "vix": 14.0}
    c.update(over)
    return c


class StructureTests(unittest.TestCase):
    def test_bear_call_shorts_above_floor(self):
        st = ee.pick_structure("bear_call", call_rows(), put_rows(), SPOT, STEP, LOT)
        self.assertIsNotNone(st)
        self.assertGreaterEqual(st["short_strikes"][0], SPOT * 1.005)
        self.assertEqual([l["side"] for l in st["legs"]], ["CE", "CE"])

    def test_bull_put_shorts_below_floor(self):
        st = ee.pick_structure("bull_put", call_rows(), put_rows(), SPOT, STEP, LOT)
        self.assertIsNotNone(st)
        self.assertLessEqual(st["short_strikes"][0], SPOT * 0.995)
        self.assertEqual([l["side"] for l in st["legs"]], ["PE", "PE"])

    def test_iron_condor_has_four_legs_and_single_risk(self):
        st = ee.pick_structure("iron_condor", call_rows(), put_rows(), SPOT, STEP, LOT)
        self.assertIsNotNone(st)
        self.assertEqual(len(st["legs"]), 4)
        self.assertEqual(st["risk_per_lot"], round((st["width"] - st["credit"]) * LOT, 2))
        self.assertLessEqual(st["risk_per_lot"], ee._cap())

    def test_unknown_kind_returns_none(self):
        self.assertIsNone(ee.pick_structure("straddle", call_rows(), put_rows(), SPOT, STEP, LOT))

    def test_breakeven_directions(self):
        call = ee.pick_structure("bear_call", call_rows(), put_rows(), SPOT, STEP, LOT)
        put = ee.pick_structure("bull_put", call_rows(), put_rows(), SPOT, STEP, LOT)
        r1 = ee.decide(ctx(call, "bear_call"))
        r2 = ee.decide(ctx(put, "bull_put", regime=regime("bull_put", "BULL")))
        self.assertGreater(r1["breakeven"], call["short_strikes"][0])
        self.assertLess(r2["breakeven"], put["short_strikes"][0])


class DecideTests(unittest.TestCase):
    def setUp(self):
        self.st = ee.pick_structure("bear_call", call_rows(), put_rows(), SPOT, STEP, LOT)

    def test_all_pass_suggests_within_cap(self):
        r = ee.decide(ctx(self.st))
        self.assertEqual(r["verdict"], "SUGGEST")
        self.assertLessEqual(r["max_loss_inr"], ee._cap())

    def test_no_regime_is_no_trade(self):
        r = ee.decide(ctx(None, None))
        self.assertEqual(r["verdict"], "NO_TRADE")

    def test_window_and_expiry_rules(self):
        self.assertEqual(ee.decide(ctx(self.st, minutes_now=9 * 60 + 20))["verdict"], "NO_TRADE")
        self.assertEqual(ee.decide(ctx(self.st, minutes_now=14 * 60 + 31))["verdict"], "NO_TRADE")
        self.assertEqual(ee.decide(ctx(self.st, minutes_now=9 * 60 + 59))["verdict"], "NO_TRADE")
        self.assertEqual(ee.decide(ctx(self.st, minutes_now=14 * 60 + 29))["verdict"], "SUGGEST")
        self.assertEqual(ee.decide(ctx(self.st, minutes_now=10 * 60))["verdict"], "SUGGEST")
        self.assertEqual(ee.decide(ctx(self.st, dte=2))["verdict"], "NO_TRADE")
        self.assertEqual(ee.decide(ctx(self.st, expiry_trades_today=1))["verdict"], "NO_TRADE")

    def test_risk_and_liquidity_rules(self):
        self.assertEqual(ee.decide(ctx(self.st, event_risk=None))["verdict"], "NO_TRADE")
        self.assertEqual(ee.decide(ctx(self.st, spread_pct=None))["verdict"], "NO_TRADE")
        self.assertEqual(ee.decide(ctx(self.st, spread_pct=9.0))["verdict"], "NO_TRADE")
        self.assertEqual(ee.decide(ctx(self.st, risk_ok=False))["verdict"], "NO_TRADE")

    def test_pinning_rule_bear_call(self):
        self.assertEqual(ee.decide(ctx(self.st, max_pain=22400.0))["verdict"], "NO_TRADE")

    def test_thin_oi_blocks(self):
        bad = dict(self.st, long_oi_min=10_000)
        self.assertEqual(ee.decide(ctx(bad))["verdict"], "NO_TRADE")

    def test_vix_gate(self):
        self.assertEqual(ee.decide(ctx(self.st, vix=20.0))["verdict"], "NO_TRADE")
        self.assertEqual(ee.decide(ctx(self.st, vix=19.9))["verdict"], "SUGGEST")
        self.assertEqual(ee.decide(ctx(self.st, vix=None))["verdict"], "NO_TRADE")

    def test_no_structure_blocks(self):
        self.assertEqual(ee.decide(ctx(None))["verdict"], "NO_TRADE")


class ExitTests(unittest.TestCase):
    def test_take_profit_alert_at_half_credit(self):
        self.assertEqual(ee.exit_decision(30, 15, LOT, 1, 720)["action"], "TAKE_PROFIT")

    def test_hold_to_expiry_when_nearly_worthless(self):
        r = ee.exit_decision(30, 2, LOT, 1, 14 * 60 + 50, spot=22000, short_strikes=[22400.0], sides=["CE"])
        self.assertEqual(r["action"], "HOLD_TO_EXPIRY")

    def test_stop_loss_capped_at_5000_per_lot(self):
        self.assertEqual(ee.exit_decision(30, 110, LOT, 1, 720)["action"], "STOP_LOSS")

    def test_hold_inside_bands(self):
        self.assertEqual(ee.exit_decision(30, 25, LOT, 1, 720)["action"], "HOLD")

    def test_proximity_risk_call_and_put(self):
        r = ee.exit_decision(30, 25, LOT, 1, 720, spot=22000, short_strikes=[22050.0], sides=["CE"])
        self.assertEqual(r["action"], "PROXIMITY_RISK")
        r = ee.exit_decision(30, 25, LOT, 1, 720, spot=22000, short_strikes=[21950.0], sides=["PE"])
        self.assertEqual(r["action"], "PROXIMITY_RISK")

    def test_far_strikes_do_not_trigger_proximity(self):
        r = ee.exit_decision(30, 25, LOT, 1, 720, spot=22000, short_strikes=[22400.0], sides=["CE"])
        self.assertNotEqual(r["action"], "PROXIMITY_RISK")

    def test_final_review_at_1510_is_not_forced(self):
        r = ee.exit_decision(30, 25, LOT, 1, 15 * 60 + 10)
        self.assertEqual(r["action"], "FINAL_REVIEW")
        self.assertNotIn(r["action"], ("STOP_LOSS", "TIME_EXIT"))


class RegimeTests(unittest.TestCase):
    def bars(self, start=21000.0, drift=10.0, n=30, rng=60.0):
        out, c = [], start
        for i in range(n):
            o = c
            c = c + drift
            out.append({"open": o, "high": max(o, c) + rng / 2, "low": min(o, c) - rng / 2, "close": c})
        return out

    def test_uptrend_is_bull(self):
        b = self.bars(drift=40)
        r = rg.classify(b, b[-1]["close"], fii_5d=None)
        self.assertEqual(r["regime"], "BULL")
        self.assertEqual(r["strategy"], "bull_put")

    def test_downtrend_is_bear(self):
        b = self.bars(drift=-40)
        r = rg.classify(b, b[-1]["close"], fii_5d=None)
        self.assertEqual(r["regime"], "BEAR")
        self.assertEqual(r["strategy"], "bear_call")

    def test_flat_is_range_iron_condor(self):
        b = self.bars(drift=0)
        r = rg.classify(b, b[-1]["close"], fii_5d=None)
        self.assertEqual(r["regime"], "RANGE")
        self.assertEqual(r["strategy"], "iron_condor")

    def test_fii_selling_vetoes_uptrend(self):
        b = self.bars(drift=40)
        r = rg.classify(b, b[-1]["close"], fii_5d=-50_000)
        self.assertEqual(r["regime"], "RANGE")
        self.assertIn("FII veto", " ".join(r["reasons"]))

    def test_fii_buying_with_uptrend_is_not_a_veto(self):
        b = self.bars(drift=40)
        r = rg.classify(b, b[-1]["close"], fii_5d=50_000)
        self.assertEqual(r["regime"], "BULL")

    def test_big_range_day_is_volatile(self):
        b = self.bars(drift=5)
        b[-1] = dict(b[-1], high=b[-1]["close"] + 500, low=b[-1]["close"] - 500)
        r = rg.classify(b, b[-1]["close"], fii_5d=None)
        self.assertEqual(r["regime"], "VOLATILE")
        self.assertIsNone(r["strategy"])

    def test_big_gap_is_volatile(self):
        b = self.bars(drift=5)
        r = rg.classify(b, b[-1]["close"] * 1.02, fii_5d=None)
        self.assertEqual(r["regime"], "VOLATILE")

    def test_short_history_unknown(self):
        r = rg.classify(self.bars(n=10), 21000.0, fii_5d=None)
        self.assertEqual(r["regime"], "UNKNOWN")

    def test_survival_proxy(self):
        bar = {"open": 22000, "high": 22080, "low": 21950}
        self.assertTrue(rg.survived("bear_call", bar, 22000, 0.5))   # high 22080 < 22110
        self.assertTrue(rg.survived("bull_put", bar, 22000, 0.5))    # low 21950 > 21890
        self.assertFalse(rg.survived("iron_condor", {"open": 22000, "high": 22200, "low": 21950}, 22000))




class MonitorTests(unittest.TestCase):
    """Exit order: shorts bought back and CONFIRMED filled first; longs kept if a buy-back does not fill."""

    LEGS = [
        {"tradingsymbol": "S1", "exchange": "NFO", "transaction_type": "SELL", "quantity": 65, "price": 60},
        {"tradingsymbol": "L1", "exchange": "NFO", "transaction_type": "BUY", "quantity": 65, "price": 30},
    ]

    def setUp(self):
        from kite import safe_exit
        self._sleep, safe_exit.SLEEP = safe_exit.SLEEP, lambda s: None

    def tearDown(self):
        from kite import safe_exit
        safe_exit.SLEEP = self._sleep

    def _om(self, **kw):
        from tests.fake_exchange import Exchange, FakeOM
        ex = Exchange(net={"S1": -65, "L1": 65}, **kw)
        return ex, FakeOM(ex, [{"proposal_id": "P1", "legs": self.LEGS}])

    def test_shorts_bought_back_before_longs_sold(self):
        from scanner import expiry_monitor as em
        ex, om = self._om()
        msg = em.execute_exit(kite=ex, order_mgr=om, pid="P1")
        self.assertEqual(om.calls, [("S1", "BUY"), ("L1", "SELL")])
        self.assertEqual(ex.net, {"S1": 0, "L1": 0})
        self.assertIn("Closed", msg)

    def test_abort_keeps_longs_when_buy_back_fails(self):
        from scanner import expiry_monitor as em
        ex, om = self._om(reject={"S1"})
        msg = em.execute_exit(kite=ex, order_mgr=om, pid="P1")
        self.assertEqual({c for c in om.calls}, {("S1", "BUY")})
        self.assertIn("Long legs were NOT sold", msg)
        self.assertEqual(ex.net["L1"], 65)

    def test_unfilled_buy_back_keeps_longs(self):
        from scanner import expiry_monitor as em
        ex, om = self._om(unfilled={"S1"})
        msg = em.execute_exit(kite=ex, order_mgr=om, pid="P1")
        self.assertNotIn(("L1", "SELL"), om.calls)          # accepted but never filled: no long sold
        self.assertEqual(len(ex.cancelled), 4)              # every repriced attempt was cancelled
        self.assertIn("NOT sold", msg)

    def test_nothing_closes_without_kite(self):
        from scanner import expiry_monitor as em
        ex, om = self._om()
        self.assertIn("Nothing closed", em.execute_exit(kite=None, order_mgr=om, pid="P1"))
        self.assertEqual(om.calls, [])


class IntradayTests(unittest.TestCase):
    from scanner import expiry_intraday as _ei

    def _bars(self, closes, spread=20.0):
        out, prev = [], closes[0]
        for c in closes:
            hi, lo = max(prev, c) + spread / 2, min(prev, c) - spread / 2
            out.append({"open": prev, "high": hi, "low": lo, "close": c})
            prev = c
        return out

    def test_up_chart_is_bull(self):
        r = self._ei.classify_intraday(self._bars([22000, 22040, 22080, 22120, 22160, 22200]))
        self.assertEqual(r["regime"], "BULL")

    def test_down_chart_is_bear(self):
        r = self._ei.classify_intraday(self._bars([22200, 22160, 22120, 22080, 22040, 22000]))
        self.assertEqual(r["regime"], "BEAR")

    def test_flat_chart_is_neutral(self):
        r = self._ei.classify_intraday(self._bars([22000, 22010, 21995, 22005, 22000, 22008]))
        self.assertEqual(r["regime"], "NEUTRAL")

    def test_too_few_bars_unknown(self):
        self.assertEqual(self._ei.classify_intraday(self._bars([22000, 22010]))["regime"], "UNKNOWN")


class CombineTests(unittest.TestCase):
    def test_agreement_gives_strategy(self):
        r = rg.combine({"regime": "BULL", "reasons": []}, {"regime": "BULL", "reasons": []})
        self.assertEqual(r["strategy"], "bull_put")
        r = rg.combine({"regime": "RANGE", "reasons": []}, {"regime": "NEUTRAL", "reasons": []})
        self.assertEqual(r["strategy"], "iron_condor")

    def test_disagreement_is_no_trade(self):
        r = rg.combine({"regime": "BULL", "reasons": []}, {"regime": "NEUTRAL", "reasons": []})
        self.assertIsNone(r["strategy"])
        self.assertEqual(r["regime"], "CONFLICT")
        r = rg.combine({"regime": "BULL", "reasons": []}, {"regime": "BEAR", "reasons": []})
        self.assertIsNone(r["strategy"])

    def test_volatile_or_unknown_daily_is_no_trade(self):
        self.assertIsNone(rg.combine({"regime": "VOLATILE", "reasons": []},
                                     {"regime": "BULL", "reasons": []})["strategy"])
        self.assertIsNone(rg.combine({"regime": "BULL", "reasons": []},
                                     {"regime": "UNKNOWN", "reasons": []})["strategy"])




class FlowTests(unittest.TestCase):
    from scanner import expiry_flow as _fl

    def _rows(self, bull=True):
        rows = []
        for k in range(21700, 22350, 50):
            call = {"ltp": 10, "oi": 100000, "oi_change_pct": 0.0}
            put = {"ltp": 10, "oi": 100000, "oi_change_pct": 0.0}
            rows.append({"strike": float(k), "call": call, "put": put})
        for r in rows:
            k = r["strike"]
            if bull:
                if 21950 <= k <= 22000 or 21700 <= k <= 21800:   # put writing near ATM and OTM
                    r["put"]["oi_change_pct"] = 40.0
                if 22200 <= k <= 22300:                          # small call unwinding
                    r["call"]["oi_change_pct"] = -10.0
            else:
                if 22000 <= k <= 22050 or 22200 <= k <= 22300:   # call writing near ATM and OTM
                    r["call"]["oi_change_pct"] = 40.0
                if 21700 <= k <= 21800:
                    r["put"]["oi_change_pct"] = -10.0
        return rows

    def test_bull_flow(self):
        fut = {"price": 22040, "vwap": 22000, "oi": 1100, "prev_oi": 1000,
               "prev_close": 22000, "vol_ratio": 1.5}
        r = self._fl.classify_flow(self._rows(True), 22000, 50, fut)
        self.assertEqual(r["regime"], "BULL")

    def test_bear_flow(self):
        fut = {"price": 21960, "vwap": 22000, "oi": 1100, "prev_oi": 1000,
               "prev_close": 22000, "vol_ratio": 1.5}
        r = self._fl.classify_flow(self._rows(False), 22000, 50, fut)
        self.assertEqual(r["regime"], "BEAR")

    def test_mixed_flow_is_neutral(self):
        fut = {"price": 22010, "vwap": 22000, "oi": 1000, "prev_oi": 1000,
               "prev_close": 22000, "vol_ratio": 0.9}
        rows = self._rows(True)
        for row in rows:                      # no writing on either side
            row["put"]["oi_change_pct"] = 0.0
            row["call"]["oi_change_pct"] = 0.0
        r = self._fl.classify_flow(rows, 22000, 50, fut)
        self.assertEqual(r["regime"], "NEUTRAL")

    def test_missing_data_unknown(self):
        self.assertEqual(self._fl.classify_flow([], 22000, 50, None)["regime"], "UNKNOWN")


class CombineIntradayTests(unittest.TestCase):
    def test_agreement_and_conflict(self):
        b, n, br = {"regime": "BULL", "reasons": []}, {"regime": "NEUTRAL", "reasons": []}, {"regime": "BEAR", "reasons": []}
        self.assertEqual(rg.combine_intraday(b, dict(b))["regime"], "BULL")
        self.assertEqual(rg.combine_intraday(n, dict(n))["regime"], "NEUTRAL")
        self.assertEqual(rg.combine_intraday(b, br)["regime"], "CONFLICT")
        self.assertEqual(rg.combine_intraday(b, n)["regime"], "CONFLICT")
        self.assertEqual(rg.combine_intraday({"regime": "UNKNOWN", "reasons": []}, b)["regime"], "UNKNOWN")




class AutoStopTests(unittest.TestCase):
    """Stop loss exits automatically after two consecutive checks, and only once."""

    class Now:
        hour, minute = 11, 0

    def setUp(self):
        from scanner import expiry_monitor as em
        from scanner.options_chain import today_ist
        self.em = em
        em._alerted.clear()
        em._stop_hits.clear()
        self.expiry = today_ist().isoformat()
        self.inst = {
            "S1": {"tradingsymbol": "S1", "strike": 22400.0, "instrument_type": "CE", "lot_size": 65},
            "L1": {"tradingsymbol": "L1", "strike": 22450.0, "instrument_type": "CE", "lot_size": 65},
        }
        self.legs = [
            {"tradingsymbol": "S1", "exchange": "NFO", "transaction_type": "SELL", "quantity": 65, "price": 60},
            {"tradingsymbol": "L1", "exchange": "NFO", "transaction_type": "BUY", "quantity": 65, "price": 30},
        ]

    def OM(self, legs, expiry):
        from tests.fake_exchange import Exchange, FakeOM
        from kite import safe_exit
        safe_exit.SLEEP = lambda s: None
        self.ex = Exchange(net={"S1": -65, "L1": 65})
        return FakeOM(self.ex, [{"proposal_id": "P1", "underlying": "NIFTY", "expiry": expiry,
                                 "strategy": "credit_spread", "legs": legs}])

    def _run(self, om, notes):
        em = self.em
        em._instruments = lambda kite: list(self.inst.values())
        em.get_spot = lambda kite, name: 22000.0
        em._debit_now = lambda kite, legs: 110.0      # loss 80 per unit, beyond the 5,000 cap
        orig = em._stale_check
        em._stale_check = lambda *a, **k: False     # prices are stubbed here, so skip the freshness check
        try:
            return em.tick(kite=self.ex, order_mgr=om, notify=lambda t, b: notes.append(t), now=self.Now())
        finally:
            em._stale_check = orig

    def test_auto_exit_after_two_checks(self):
        om, notes = self.OM(self.legs, self.expiry), []
        self._run(om, notes)
        self.assertEqual(om.calls, [])                 # first check: wait for confirmation
        self._run(om, notes)
        self.assertEqual(om.calls, [("S1", "BUY"), ("L1", "SELL")])
        self.assertTrue(any("AUTO STOP-LOSS" in n for n in notes))

    def test_no_repeat_exit(self):
        om, notes = self.OM(self.legs, self.expiry), []
        self._run(om, notes); self._run(om, notes)
        self._run(om, notes); self._run(om, notes)
        self.assertEqual(len(om.calls), 2)




class PositionRiskTests(unittest.TestCase):
    def test_delta_signs_and_atm(self):
        from scanner import position_risk as pr
        from datetime import datetime
        t = pr.years_to_expiry(datetime(2026, 12, 23).date(), datetime(2026, 11, 23, 10, 0))
        call = pr.delta_bs(22000, 22000, t, 15, True)
        put = pr.delta_bs(22000, 22000, t, 15, False)
        self.assertAlmostEqual(call, 0.5, delta=0.1)  # r=6.5% adds a small upward shift
        self.assertLess(put, 0)
        self.assertAlmostEqual(call + 1, put + 1 + 1, delta=0.01)

    def test_short_put_far_otm_low_itm_chance(self):
        from scanner import position_risk as pr
        from datetime import datetime
        now = datetime(2026, 11, 23, 10, 0)
        inst = {"tradingsymbol": "NIFTY26PE", "name": "NIFTY", "strike": 21000.0,
                "instrument_type": "PE", "expiry": datetime(2026, 11, 23).date()}
        pos = {"tradingsymbol": "NIFTY26PE", "quantity": -65, "average_price": 50,
               "last_price": 10, "pnl": 2600}
        row = pr.position_row(pos, inst, 22000.0, now)
        self.assertEqual(row["side"], "SHORT")
        self.assertIsNotNone(row["itm_chance_pct"])
        self.assertLess(row["itm_chance_pct"], 20)

    def test_summary_breach(self):
        from scanner import position_risk as pr
        s = pr.summary([], -80000, 75000)
        self.assertTrue(s["breached"])
        self.assertEqual(pr.summary([], -10000, 75000)["limit_used_pct"], 13.3)


class FlattenTests(unittest.TestCase):
    def setUp(self):
        from scanner import portfolio_watch as pw
        from kite import safe_exit
        self.pw = pw
        self._sleep, safe_exit.SLEEP = safe_exit.SLEEP, lambda s: None
        pw._instruments = lambda kite: [
            {"tradingsymbol": "P26", "instrument_type": "PE"},
            {"tradingsymbol": "C26", "instrument_type": "CE"},
            {"tradingsymbol": "FUT1", "instrument_type": "FUT"},
        ]

    def tearDown(self):
        from kite import safe_exit
        safe_exit.SLEEP = self._sleep

    def test_shorts_first_then_longs_and_futures_reported(self):
        from tests.fake_exchange import Exchange, FakeOM
        ex = Exchange(net={"P26": -65, "C26": 65, "FUT1": 65})
        msg = self.pw.flatten(ex, FakeOM(ex))
        self.assertEqual(ex.calls, [("P26", "BUY", 65), ("C26", "SELL", 65)])
        self.assertIn("FUT1", msg)

    def test_stop_if_buy_back_fails(self):
        from tests.fake_exchange import Exchange, FakeOM
        ex = Exchange(net={"P26": -65, "C26": 65}, reject={"P26"})
        msg = self.pw.flatten(ex, FakeOM(ex))
        self.assertEqual({c[:2] for c in ex.calls}, {("P26", "BUY")})
        self.assertIn("Long legs were NOT sold", msg)


class BreachFlowTests(unittest.TestCase):
    """Breach: alert first, auto-flatten after the countdown, unless cancelled or undelivered."""

    class Kite:
        pass

    class OM:
        pass

    def setUp(self):
        from scanner import portfolio_watch as pw
        from datetime import datetime
        self.pw = pw
        self._orig = (pw.snapshot, pw.flatten)
        pw._breach_day = None
        pw._cancelled_day = None
        pw._pending_deadline = None
        pw._last_report = 10**12           # suppress the 10-minute report in these tests
        self.now = datetime(2026, 11, 23, 11, 0)
        self.clock = [1000.0]
        self.flattened = []
        pw.snapshot = lambda kite, limit: {"summary": {"breached": True, "total_pnl": -80000},
                                           "rows": [], "updated_at": "2026-11-23T11:00:00"}
        pw.flatten = lambda kite, om: (self.flattened.append(1) or "done")

    def tearDown(self):
        self.pw.snapshot, self.pw.flatten = self._orig

    def _tick(self, delivered=True, notes=None):
        notes = notes if notes is not None else []
        def notify(text, buttons):
            notes.append(text)
            return delivered
        self.pw.tick(self.Kite(), notify, 75000, self.OM(), now=self.now, clock=lambda: self.clock[0])
        return notes

    def test_alert_then_auto_flatten_after_countdown(self):
        self._tick()
        self.assertEqual(self.flattened, [])
        self.clock[0] += 60
        self._tick()
        self.assertEqual(self.flattened, [])
        self.clock[0] += 120
        self._tick()
        self.assertEqual(len(self.flattened), 1)

    def test_cancel_prevents_flatten(self):
        self._tick()
        self.pw.cancel_auto_flatten()
        self.clock[0] += 500
        self._tick()
        self.assertEqual(self.flattened, [])

    def test_no_flatten_if_alert_not_delivered(self):
        self._tick(delivered=False)
        self.clock[0] += 500
        self._tick(delivered=False)
        self.assertEqual(self.flattened, [])
        self.assertIsNone(self.pw._pending_deadline)

    def test_flatten_now_runs_immediately(self):
        self._tick()
        self.pw.flatten_now(self.Kite(), self.OM())
        self.assertEqual(len(self.flattened), 1)
        self.clock[0] += 500
        self._tick()
        self.assertEqual(len(self.flattened), 1)


if __name__ == "__main__":
    unittest.main()


class LossCapFromCapital(unittest.TestCase):
    def test_cap_is_half_a_percent_of_plan_capital(self):
        from unittest import mock
        with mock.patch("scanner.trade_quality.load_plan", return_value={"account": {"capital_allocated": 6000000}}):
            self.assertAlmostEqual(ee._cap(), 30000.0)
        with mock.patch("scanner.trade_quality.load_plan", return_value={"account": {}}):
            self.assertEqual(ee._cap(), ee.MAX_LOSS_PER_LOT)
