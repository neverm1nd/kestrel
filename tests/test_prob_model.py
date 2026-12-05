"""Probability model: no look-ahead in inputs, parsers, and calibration on data with known odds."""
import math
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from levels import macro
from levels import prob_model as pm

PART_TEXT = """Participant wise Open Interest (no. of contracts) in Equity Derivatives as on Nov 27, 2026
Client Type,Future Index Long,Future Index Short,Future Stock Long,Future Stock Short\t,Option Index Call Long,Option Index Put Long,Option Index Call Short,Option Index Put Short,Option Stock Call Long,Option Stock Put Long,Option Stock Call Short,Option Stock Put Short,Total Long Contracts\t,Total Short Contracts
Client,200000,150000,2500000,300000,1500000,1200000,1600000,1100000,500000,300000,400000,200000,7000000,6000000
DII,50000,120000,200000,3000000,10,0,0,20000,0,0,0,0,300000,3200000
FII,120000,180000,1500000,1200000,400000,500000,300000,600000,100000,100000,80000,90000,3000000,2800000
Pro,90000,60000,600000,300000,900000,800000,850000,900000,200000,100000,150000,100000,3000000,2900000
TOTAL,460000,510000,4800000,4800000,2800000,2500000,2750000,2620000,800000,500000,630000,390000,13300000,14900000
"""
STOOQ_TEXT = "Date,Open,High,Low,Close,Volume\n2026-11-25,6000,6050,5990,6040,1\n2026-11-26,6040,6060,6000,6010,1\n"


def synth(seed=1, start="2012-01-02", end="2026-11-27", skew=0.0):
    """Index whose daily moves follow a VIX-driven scale, so true probabilities are known and stable."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, end)
    n = len(dates)
    v = np.empty(n)
    v[0] = 15
    for i in range(1, n):
        v[i] = max(8, v[i - 1] + 0.05 * (15 - v[i - 1]) + rng.normal(0, 0.8))
    sig = v / math.sqrt(252) / 100
    c, o, h, lo = np.empty(n), np.empty(n), np.empty(n), np.empty(n)
    prev = 10000.0
    for i in range(n):
        s = sig[i - 1] if i else sig[0]
        o[i] = prev * math.exp(rng.normal(0, 0.3 * s))
        c[i] = o[i] * math.exp(rng.normal(skew * s, s))
        h[i] = max(o[i], c[i]) * math.exp(abs(rng.normal(0, 0.3 * s)))
        lo[i] = min(o[i], c[i]) * math.exp(-abs(rng.normal(0, 0.3 * s)))
        prev = c[i]
    spot = pd.DataFrame({"open": o, "high": h, "low": lo, "close": c}, index=dates)
    vix = pd.DataFrame({"open": v, "high": v, "low": v, "close": v}, index=dates)
    return spot, vix


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.spot, self.vix = synth(2, start="2020-01-01", end="2020-12-31")

    def test_before_is_strict(self):
        s = pd.Series([1.0, 2.0, 3.0], index=pd.to_datetime(["2020-01-01", "2020-01-02", "2020-01-03"]))
        got = pm._before(pd.DatetimeIndex(pd.to_datetime(["2020-01-02", "2020-01-04"])), s)
        self.assertEqual(list(got), [1.0, 3.0])

    def test_us_session_on_the_decision_day_is_not_used(self):
        d = pd.Timestamp("2020-06-10")
        idx = pd.bdate_range("2020-01-01", "2020-12-31")
        close = pd.Series(100.0, index=idx)
        close[close.index >= d] = 110.0           # +10% on US date 2020-06-10
        sp = pd.DataFrame({"close": close})
        for entry in ("open", "close"):
            df = pm.build_dataset(self.spot, self.vix, {"SP500": sp}, None, None, entry).set_index("date")
            self.assertAlmostEqual(df.loc[d, "us_z"], 0.0)              # not known yet on Indian 10 June
            self.assertGreater(df.loc[d + pd.offsets.BDay(1), "us_z"], 5)  # known on 11 June

    def test_fii_file_used_from_next_session(self):
        idx = pd.bdate_range("2020-01-01", "2020-12-31")
        fii = pd.DataFrame({"fut_idx_long": 100.0, "fut_idx_short": 100.0}, index=idx)
        d = pd.Timestamp("2020-06-10")
        fii.loc[d:, "fut_idx_long"] = 300.0       # net turns +0.5 in the file dated 10 June
        for entry in ("open", "close"):
            df = pm.build_dataset(self.spot, self.vix, {}, fii, None, entry).set_index("date")
            self.assertAlmostEqual(df.loc[d, "fii_net"], 0.0)
            self.assertAlmostEqual(df.loc[d + pd.offsets.BDay(1), "fii_net"], 0.5)

    def test_entry_prices_and_outcomes(self):
        o = pm.build_dataset(self.spot, self.vix, {}, None, None, "open").set_index("date")
        c = pm.build_dataset(self.spot, self.vix, {}, None, None, "close").set_index("date")
        d = pd.Timestamp("2020-06-10")
        s = self.spot
        self.assertAlmostEqual(o.loc[d, "entry"], s.loc[d, "open"])
        self.assertAlmostEqual(o.loc[d, "r"], (s.loc[d, "close"] / s.loc[d, "open"] - 1) * 100)
        self.assertAlmostEqual(o.loc[d, "log_vix"], math.log(self.vix.loc[d - pd.offsets.BDay(1), "close"]))
        nxt = d + pd.offsets.BDay(1)
        self.assertAlmostEqual(c.loc[d, "entry"], s.loc[d, "close"])
        self.assertAlmostEqual(c.loc[d, "r"], (s.loc[nxt, "close"] / s.loc[d, "close"] - 1) * 100)
        self.assertAlmostEqual(c.loc[d, "log_vix"], math.log(self.vix.loc[d, "close"]))

    def test_next_decision_row(self):
        nxt = pd.Timestamp("2021-01-01")
        row = pm.next_decision_row(self.spot, self.vix, {}, None, None, "close", nxt)
        self.assertEqual(len(row), 1)
        self.assertAlmostEqual(row["entry"].iloc[0], self.spot["close"].iloc[-1])
        row_o = pm.next_decision_row(self.spot, self.vix, {}, None, None, "open", nxt, open_price=float(self.spot["close"].iloc[-1]) * 1.01)
        self.assertGreater(row_o["gap_z"].iloc[0], 0)


class CalibrationTests(unittest.TestCase):
    def test_calibrated_and_vix_helps(self):
        spot, vix = synth(5)
        for entry in ("open", "close"):
            df = pm.build_dataset(spot, vix, {}, None, None, entry)
            pred = pm.walk_forward(df, pm.model_specs("SENSEX", entry, df))
            cal = pm.calibration(pred, "full")
            big = cal[cal["count"] > 300]
            self.assertLess((big["predicted"] - big["observed"]).abs().max(), 0.04, cal.to_string())
            sk = pm.skill(pred)
            self.assertGreater(sk.iloc[0]["skill_vix_vs_none"], 0.0)

    def test_symmetric_data_gives_symmetric_odds(self):
        spot, vix = synth(7)
        df = pm.build_dataset(spot, vix, {}, None, None, "close")
        m = pm.Model(pm.BASE_FEATURES["close"]).fit(df)
        p = m.prob(df.tail(200), 1.0)
        self.assertLess(abs(p["touch_up"].mean() - p["touch_down"].mean()), 0.03)
        self.assertLess(abs(p["close_up"].mean() - p["close_down"].mean()), 0.03)


class ParserTests(unittest.TestCase):
    def test_participant(self):
        rows = {r["client_type"]: r for r in macro.parse_participant(PART_TEXT, date(2026, 11, 27))}
        self.assertEqual(set(rows), {"CLIENT", "DII", "FII", "PRO", "TOTAL"})
        self.assertEqual(rows["FII"]["fut_idx_long"], 120000.0)
        self.assertEqual(rows["FII"]["fut_idx_short"], 180000.0)
        self.assertEqual(rows["FII"]["opt_idx_put_short"], 600000.0)

    def test_stooq(self):
        rows = macro.parse_stooq(STOOQ_TEXT)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["close"], 6010.0)

    def test_participant_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            with mock.patch.object(macro, "MACRO_DIR", tmp), mock.patch.object(macro, "PART_FILE", tmp / "p.csv"), \
                    mock.patch.object(macro, "PART_STATUS", tmp / "s.csv"):
                calls = []

                def fake(day):
                    calls.append(day)
                    return macro.parse_participant(PART_TEXT, day), "ok"
                quiet = dict(sleep_sec=0, log=lambda *a: None, sleep=lambda s: None, fetch=fake)
                macro.fetch_participant(date(2020, 1, 6), date(2020, 1, 10), **quiet)
                macro.fetch_participant(date(2020, 1, 6), date(2020, 1, 10), **quiet)
                self.assertEqual(len(calls), 5)
                fii = macro.load_participant("FII")
                self.assertEqual(len(fii), 5)


if __name__ == "__main__":
    unittest.main()
