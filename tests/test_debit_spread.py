"""Debit spread constructor: Bull Call and Bear Put strike selection, net-debit sizing, the 1.3:1 reward-to-risk gate,
and the full build against a fake chain."""
import unittest
from datetime import date, datetime
from unittest import mock

from scanner import debit_spread as ds
from scanner import options_chain as oc
from scanner import position_risk as prk
from scanner.options_chain import IST

SPOT = 25200.0
STEP = 50.0
STRIKES = [25000.0 + 50 * i for i in range(9)]           # 25000 .. 25400

# Absolute deltas by strike, for calls and puts (the inputs the constructor would get from Black-Scholes).
CALL_D = {25000: .80, 25050: .65, 25100: .58, 25150: .52, 25200: .50, 25250: .44, 25300: .36, 25350: .28, 25400: .20}
PUT_D = {25000: .20, 25050: .28, 25100: .36, 25150: .44, 25200: .50, 25250: .52, 25300: .58, 25350: .65, 25400: .80}


def chain_rows(call_ltp=None, put_ltp=None):
    rows = []
    for k in STRIKES:
        c = max(SPOT - k, 0) + 50
        p = max(k - SPOT, 0) + 50
        rows.append({"strike": k,
                     "call": {"ltp": (call_ltp or {}).get(k, c), "oi": 1},
                     "put": {"ltp": (put_ltp or {}).get(k, p), "oi": 1}})
    return rows


def delta_table(row, is_call):
    return (CALL_D if is_call else PUT_D)[int(row["strike"])]


class Selection(unittest.TestCase):
    def test_bull_call_long_near_0575_and_short_near_0275(self):
        pick = ds.pick_legs(chain_rows(), SPOT, "bull", STEP, delta_table)
        self.assertEqual(pick["long_k"], 25100)        # delta .58, at or slightly ITM
        self.assertEqual(pick["short_k"], 25350)       # delta .28, out of the money
        self.assertEqual(pick["basis"], {"long": "delta", "short": "delta"})

    def test_bear_put_long_near_0575_and_short_near_0275(self):
        pick = ds.pick_legs(chain_rows(), SPOT, "bear", STEP, delta_table)
        self.assertEqual(pick["long_k"], 25300)        # |delta| .58, at or slightly ITM for a put
        self.assertEqual(pick["short_k"], 25050)       # |delta| .28, out of the money

    def test_short_leg_keeps_the_minimum_width(self):
        # 25150 has a delta of .27 but is only one step from the long leg: it must not be chosen.
        table = {**CALL_D, 25150: .27}
        pick = ds.pick_legs(chain_rows(), SPOT, "bull", STEP, lambda r, c: table[int(r["strike"])])
        self.assertGreaterEqual(pick["short_k"] - pick["long_k"], ds.MIN_WIDTH_STEPS * STEP)

    def test_no_delta_falls_back_to_atm_and_one_sd(self):
        pick = ds.pick_legs(chain_rows(), SPOT, "bull", STEP, lambda r, c: None, sd_points=100)
        self.assertEqual(pick["long_k"], 25200)                       # ATM
        self.assertEqual(pick["short_k"], 25300)                      # 1 x 1-SD above spot
        self.assertEqual(pick["basis"], {"long": "ATM", "short": "1-SD expected move"})

    def test_no_delta_and_no_sd_is_an_error(self):
        self.assertIn("error", ds.pick_legs(chain_rows(), SPOT, "bull", STEP, lambda r, c: None))


class Sizing(unittest.TestCase):
    def test_lots_from_net_debit_times_lot(self):
        # 60 per unit x 75 = 4,500 per lot: Rs 10,000 buys 2 lots
        self.assertEqual(ds.size_lots(60.0, 75, 10000.0, 99), (2, None))

    def test_capped_by_max_lots(self):
        self.assertEqual(ds.size_lots(60.0, 75, 10000.0, 1), (1, None))

    def test_one_lot_above_the_cap_is_refused(self):
        lots, err = ds.size_lots(60.0, 75, 4000.0, 99)
        self.assertEqual(lots, 0)
        self.assertIn("above", err)

    def test_non_positive_debit_is_refused(self):
        self.assertIsNotNone(ds.size_lots(0.0, 75, 10000.0, 99)[1])


class RewardToRisk(unittest.TestCase):
    def test_gate_at_one_point_three(self):
        self.assertAlmostEqual(ds.reward_risk(250, 100), 1.5)       # passes
        self.assertLess(ds.reward_risk(250, 150), ds.MIN_RR)        # 0.67: rejected
        self.assertGreaterEqual(ds.reward_risk(230, 100), ds.MIN_RR)        # exactly 1.3: passes


class Build(unittest.TestCase):
    def setUp(self):
        self.expiry = date(2026, 12, 22)
        self.now = datetime(2026, 12, 15, 10, 0, tzinfo=IST)
        self.instruments = []
        for k in STRIKES:
            for t in ("CE", "PE"):
                self.instruments.append({"name": "NIFTY", "expiry": self.expiry, "instrument_type": t,
                                         "strike": k, "tradingsymbol": f"NIFTY{int(k)}{t}", "exchange": "NFO",
                                         "lot_size": 75})
        self.patches = [
            mock.patch.object(oc, "_instruments", return_value=self.instruments),
            mock.patch.object(oc, "implied_vol", return_value=15.0),
            mock.patch.object(prk, "delta_bs", side_effect=lambda spot, k, t, iv, is_call: delta_table({"strike": k}, is_call)),
            mock.patch.object(prk, "years_to_expiry", return_value=0.02),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def chain(self, **kw):
        return {"spot": SPOT, "rows": chain_rows(**kw), "atm_iv": 15.0}

    def test_bull_call_debit_spread(self):
        r = ds.build(None, "NIFTY", self.expiry, self.chain(), 10000, 99, "bull", self.now)
        self.assertNotIn("error", r)
        self.assertEqual(r["structure"], "bull_call_debit")
        self.assertEqual((r["long_strike"], r["short_strike"]), (25100, 25350))
        buy, sell = r["legs"]
        self.assertEqual((buy["transaction_type"], buy["tradingsymbol"]), ("BUY", "NIFTY25100CE"))   # BUY first
        self.assertEqual((sell["transaction_type"], sell["tradingsymbol"]), ("SELL", "NIFTY25350CE"))
        self.assertEqual(r["net_debit_per_unit"], 100.0)          # 150 - 50
        self.assertEqual(r["lots"], 1)                             # 100 x 75 = 7,500 per lot under the 10,000 cap
        self.assertEqual(r["max_loss_inr"], 7500.0)
        self.assertEqual(r["max_profit_inr"], 11250.0)             # (250 - 100) x 75
        self.assertEqual(r["breakeven"], 25200.0)

    def test_bear_put_debit_spread(self):
        r = ds.build(None, "NIFTY", self.expiry, self.chain(), 20000, 99, "bear", self.now)
        self.assertEqual(r["structure"], "bear_put_debit")
        self.assertEqual((r["long_strike"], r["short_strike"]), (25300, 25050))
        self.assertEqual(r["legs"][0]["tradingsymbol"], "NIFTY25300PE")
        self.assertEqual(r["breakeven"], 25200.0)                  # long strike minus the debit

    def test_available_cash_caps_the_lots(self):
        # 100 x 75 = 7,500 per lot. Risk allows 2 lots, but cash of 8,000 covers only 1.
        r = ds.build(None, "NIFTY", self.expiry, self.chain(), 20000, 99, "bull", self.now, available_margin=8000)
        self.assertEqual(r["lots"], 1)
        self.assertEqual(r["max_loss_inr"], 7500.0)

    def test_cash_that_does_not_cover_one_lot_is_refused(self):
        r = ds.build(None, "NIFTY", self.expiry, self.chain(), 20000, 99, "bull", self.now, available_margin=5000)
        self.assertIn("does not cover one lot", r["error"])

    def test_no_cash_figure_means_no_cap(self):
        r = ds.build(None, "NIFTY", self.expiry, self.chain(), 20000, 99, "bull", self.now)
        self.assertEqual(r["lots"], 2)

    def test_rejected_below_one_point_three_to_one(self):
        r = ds.build(None, "NIFTY", self.expiry, self.chain(call_ltp={25100: 230}), 10000, 99, "bull", self.now)
        self.assertIn("Reward-to-risk", r["error"])

    def test_no_debit_is_rejected(self):
        r = ds.build(None, "NIFTY", self.expiry, self.chain(call_ltp={25100: 40}), 10000, 99, "bull", self.now)
        self.assertIn("error", r)


if __name__ == "__main__":
    unittest.main()
