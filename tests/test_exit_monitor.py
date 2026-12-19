"""Position monitor: rule evaluation, alerts-first vs auto-exit, kill switch, stale feed, Telegram buttons."""
import unittest
from datetime import date, datetime
from unittest import mock

from scanner import exit_monitor as em
from scanner import exit_rules as xr
from scanner import risk_exit_monitor as rem
from scanner import options_chain as oc
from scanner.options_chain import IST

CFG_OFF = dict(xr.load_config(), auto_execute_exits=False)
CFG_ON = dict(xr.load_config(), auto_execute_exits=True)


def leg(qty, avg, ltp, strike, is_call=True, delta=None):
    return {"qty": qty, "avg": avg, "ltp": ltp, "strike": strike, "is_call": is_call, "delta": delta}


class Evaluate(unittest.TestCase):
    def test_credit_iron_condor_mtm_and_hard_stop_at_2_dte(self):
        # Shorts 75 x (100 CE, 90 PE), longs 75 x (40 CE, 50 PE). Credit 75*(190-90)=7500, stop -7500 on 2+ DTE.
        def condor(ce_ltp, pe_ltp):
            return [leg(-75, 100, ce_ltp, 25000), leg(75, 40, 40, 25200),
                    leg(-75, 90, pe_ltp, 24500, False), leg(75, 50, 50, 24300, False)]
        ev = em.evaluate({"legs": condor(105, 95), "max_profit": 7500, "lock": None}, 24900, 2, CFG_OFF)
        self.assertEqual(ev["kind"], "credit")
        self.assertEqual(ev["premium"], 7500)
        self.assertEqual(ev["mtm"], -750.0)     # -375 on the call, -375 on the put
        self.assertFalse(ev["hard_stop"])
        self.assertEqual(ev["stop_at"], -7500)
        self.assertTrue(em.evaluate({"legs": condor(200, 150), "max_profit": 7500, "lock": None},
                                    24900, 2, CFG_OFF)["hard_stop"])

    def test_hard_stop_tightens_to_75_percent_on_expiry_day(self):
        legs = [leg(-75, 100, 180, 25000)]     # credit 7500, MTM -6000
        ev = em.evaluate({"legs": legs, "max_profit": 7500, "lock": None}, None, 0, CFG_OFF)
        self.assertEqual(ev["stop_at"], -5625)  # 75% of 7500
        self.assertTrue(ev["hard_stop"])

    def test_gamma_tier2_on_expiry_day_within_0_15_percent(self):
        legs = [leg(-75, 100, 60, 25000, delta=-0.3)]
        ev = em.evaluate({"legs": legs, "max_profit": None, "lock": None}, 25000 * 1.001, 0, CFG_OFF)
        self.assertEqual(ev["gamma_tier"], 2)

    def test_gamma_inactive_beyond_one_dte(self):
        legs = [leg(-75, 100, 60, 25000, delta=-0.6)]
        ev = em.evaluate({"legs": legs, "max_profit": None, "lock": None}, 25000, 3, CFG_OFF)
        self.assertEqual(ev["gamma_tier"], 0)

    def test_profit_lock_hit_after_ratchet(self):
        legs = [leg(-75, 100, 60, 25000)]     # MTM = 75*(100-60)=3000
        ev = em.evaluate({"legs": legs, "max_profit": 7500, "lock": 2625}, None, 2, CFG_OFF)
        self.assertFalse(ev["lock_hit"])
        legs = [leg(-75, 100, 66, 25000)]     # MTM 2550 <= lock 2625
        self.assertTrue(em.evaluate({"legs": legs, "max_profit": 7500, "lock": 2625}, None, 2, CFG_OFF)["lock_hit"])


class Planning(unittest.TestCase):
    def test_alerts_only_when_auto_off(self):
        ev = {"hard_stop": True, "lock_hit": False, "gamma_tier": 2, "gamma_why": "x", "mtm": -9000,
              "stop_at": -7500, "lock": None}
        plan = em.plan_actions(em.triggers(ev), set(), auto_exit=False)
        self.assertFalse(plan["exit"])
        self.assertEqual({k for k, _ in plan["alert"]}, {"hardstop", "gamma2"})

    def test_exits_when_auto_on(self):
        ev = {"hard_stop": True, "lock_hit": False, "gamma_tier": 0, "gamma_why": "", "mtm": -9000,
              "stop_at": -7500, "lock": None}
        self.assertTrue(em.plan_actions(em.triggers(ev), set(), auto_exit=True)["exit"])

    def test_gamma_warning_never_exits_even_when_auto_on(self):
        ev = {"hard_stop": False, "lock_hit": False, "gamma_tier": 1, "gamma_why": "x", "mtm": 0,
              "stop_at": 0, "lock": None}
        plan = em.plan_actions(em.triggers(ev), set(), auto_exit=True)
        self.assertFalse(plan["exit"])
        self.assertEqual([k for k, _ in plan["alert"]], ["gamma1"])

    def test_each_rule_alerts_once_per_position(self):
        ev = {"hard_stop": True, "lock_hit": False, "gamma_tier": 0, "gamma_why": "", "mtm": -9000,
              "stop_at": -7500, "lock": None}
        self.assertEqual(em.plan_actions(em.triggers(ev), {"hardstop"}, auto_exit=False)["alert"], [])


class KillSwitch(unittest.TestCase):
    def test_trips_once_at_the_limit(self):
        self.assertTrue(em.kill_switch_action(-51491, CFG_OFF, done=False))
        self.assertFalse(em.kill_switch_action(-51491, CFG_OFF, done=True))
        self.assertFalse(em.kill_switch_action(-51490, CFG_OFF, done=False))

    def test_no_reading_does_not_trip(self):
        self.assertFalse(em.kill_switch_action(None, CFG_OFF, done=False))


class FakeKite:
    def __init__(self):
        self.instr = [{"tradingsymbol": "NIFTY26D1525000CE", "instrument_token": 111, "strike": 25000,
                       "exchange": "NFO", "instrument_type": "CE", "expiry": date(2026, 12, 15)}]

    def positions(self):
        return {"net": [{"tradingsymbol": "NIFTY26D1525000CE", "exchange": "NFO", "quantity": -75,
                         "average_price": 100, "product": "NRML"}], "day": []}

    def instruments(self, exchange):
        return self.instr if exchange == "NFO" else []


class FakeOM:
    def __init__(self, props):
        self.props = props

    def get_proposals(self, status=None):
        return list(self.props)


class FakeStream:
    def __init__(self, ticks):
        self.ticks = ticks
        self.monitor = set()

    def set_monitor_tokens(self, toks):
        self.monitor = set(toks)

    def snapshot(self, toks):
        return {t: v for t, v in self.ticks.items() if t in toks}


PROP = {"proposal_id": "P9", "underlying": "NIFTY", "expiry": "2026-12-15", "max_profit_inr": 7500,
        "legs": [{"tradingsymbol": "NIFTY26D1525000CE", "exchange": "NFO", "transaction_type": "SELL",
                  "quantity": 75, "price": 100, "product": "NRML"}]}


class TickOnce(unittest.TestCase):
    def setUp(self):
        em._day.update(day=None, alerted=set(), kill_done=False, stale_told=False, attempts={})
        em._net.update(at=0.0, rows={})
        self.notes = []
        self.now = datetime(2026, 12, 15, 13, 0, tzinfo=IST)
        self.patches = [
            mock.patch.object(rem, "_load", return_value={}),
            mock.patch.object(rem, "_save"),
            mock.patch.object(oc, "_instruments", return_value=FakeKite().instr),
            mock.patch("core.kite_funds.intraday_mtm", return_value=-1000.0),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def notify(self, text, buttons=None, silent=False):
        self.notes.append((text, buttons))

    def run_tick(self, ltp, cfg, ts=None):
        stream = FakeStream({111: {"ltp": ltp, "ts": (ts or self.now).timestamp()},
                             em.INDEX_TOKEN["NIFTY"]: {"ltp": 25000.0, "ts": (ts or self.now).timestamp()}})
        with mock.patch.object(xr, "load_config", return_value=cfg), \
             mock.patch("kite.safe_exit.close_legs", return_value={"ok": True, "message": "closed"}) as cl:
            em.tick_once(FakeKite(), FakeOM([PROP]), stream, self.notify, self.now)
        return cl

    def test_alert_only_with_exit_button_when_auto_off(self):
        cl = self.run_tick(ltp=200.0, cfg=CFG_OFF)          # short ltp 200 vs 100: MTM -7500 on 2 DTE? expiry day
        self.assertFalse(cl.called)
        alerts = [b for t, b in self.notes if b]
        self.assertTrue(alerts)
        self.assertEqual(alerts[0][0][0]["callback_data"], "exitpos:P9")

    @mock.patch("core.automation_mode.automated", return_value=True)   # these test live picks / auto exits
    def test_auto_close_when_auto_on(self, _am=None):
        cl = self.run_tick(ltp=200.0, cfg=CFG_ON)
        self.assertTrue(cl.called)

    def test_kill_switch_closes_without_the_flag(self):
        with mock.patch("core.kite_funds.intraday_mtm", return_value=-60000.0):
            cl = self.run_tick(ltp=100.0, cfg=CFG_OFF)
        self.assertTrue(cl.called)
        self.assertEqual(cl.call_args.kwargs.get("tag"), "KILL-SWITCH")

    def test_stale_feed_closes_nothing(self):
        old = self.now.replace(minute=0)
        from datetime import timedelta
        cl = self.run_tick(ltp=200.0, cfg=CFG_ON, ts=self.now - timedelta(minutes=5))
        self.assertFalse(cl.called)
        self.assertTrue(any("stale" in t.lower() for t, _ in self.notes))

    def test_trailed_position_keeps_the_trail_ladder(self):
        # MTM 6000 on max profit 7500 (80%): an untrailed position locks profit; a trailed one does not here.
        from scanner import trail_stop
        cl = self.run_tick(ltp=20.0, cfg=CFG_OFF)
        self.assertTrue(any("trailing stop moved" in t for t, _ in self.notes))
        self.notes.clear()
        em._day.update(alerted=set())
        with mock.patch.object(trail_stop, "open_positions", return_value={"P9": {}}):
            self.run_tick(ltp=20.0, cfg=CFG_OFF)
        self.assertFalse(any("trailing stop moved" in t for t, _ in self.notes))

    def test_outside_market_hours_does_nothing(self):
        late = datetime(2026, 12, 15, 15, 31, tzinfo=IST)
        stream = FakeStream({})
        em.tick_once(FakeKite(), FakeOM([PROP]), stream, self.notify, late)
        self.assertEqual(self.notes, [])


class Hours(unittest.TestCase):
    def test_market_hours(self):
        self.assertTrue(em.in_market_hours(datetime(2026, 12, 15, 9, 15, tzinfo=IST)))
        self.assertFalse(em.in_market_hours(datetime(2026, 12, 15, 15, 30, tzinfo=IST)))
        self.assertFalse(em.in_market_hours(datetime(2026, 12, 19, 11, 0, tzinfo=IST)))  # Saturday


if __name__ == "__main__":
    unittest.main()
