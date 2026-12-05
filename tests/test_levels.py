"""
Tests for the level scanner and its backtest. Offline, synthetic data only.

The replay tests are the important ones: scanning data cut off at day t must give exactly the same
result as using the full history as of day t. Any difference means something used future data.
"""
import math
import unittest

import numpy as np
import pandas as pd

from levels import stats
from levels.backtest import compute_outcomes, generate_events, run_backtest
from levels.core import (Instrument, Params, Zone, build_zones, clean_daily, relvol_at,
                         resample_completed, scan_at, zone_touches)
from levels.corporate import find_suspects, prepare

GOOD_FRIDAY = pd.Timestamp("2024-03-29")      # Friday holiday
MONTH_END_HOLIDAY = pd.Timestamp("2023-06-30")  # last weekday of June removed
SATURDAY = pd.Timestamp("2024-01-20")         # special Saturday session


def synth(seed=1, start="2016-01-01", end="2026-11-27", base=100.0, holidays=True):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start, end)
    if holidays:
        dates = dates.drop([d for d in (GOOD_FRIDAY, MONTH_END_HOLIDAY) if d in dates])
        if pd.Timestamp(start) <= SATURDAY <= pd.Timestamp(end):
            dates = dates.append(pd.DatetimeIndex([SATURDAY])).sort_values()
    c = base * np.exp(np.cumsum(rng.normal(0.0002, 0.015, len(dates))))
    o = c * np.exp(rng.normal(0, 0.004, len(c)))
    h = np.maximum(o, c) * np.exp(np.abs(rng.normal(0, 0.008, len(c))))
    lo = np.minimum(o, c) * np.exp(-np.abs(rng.normal(0, 0.008, len(c))))
    v = rng.lognormal(12, 0.4, len(c))
    return clean_daily(pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": v}, index=dates))


def _same(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return (math.isnan(a) and math.isnan(b)) or math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12)
    return a == b


class BarCompletionTests(unittest.TestCase):
    def setUp(self):
        self.d = synth(holidays=True)

    def test_week_incomplete_midweek(self):
        wed = pd.Timestamp("2024-03-13")
        bars = resample_completed(self.d, "W", asof=wed)
        self.assertLess(bars["avail"].iloc[-1], wed)
        self.assertEqual(bars["end"].iloc[-1], pd.Timestamp("2024-03-08"))

    def test_week_complete_on_friday(self):
        fri = pd.Timestamp("2024-03-15")
        bars = resample_completed(self.d, "W", asof=fri)
        self.assertEqual(bars["avail"].iloc[-1], fri)

    def test_friday_holiday_week_completes_next_trading_day(self):
        thu = pd.Timestamp("2024-03-28")
        self.assertNotEqual(resample_completed(self.d, "W", asof=thu)["end"].iloc[-1], thu)
        mon = pd.Timestamp("2024-04-01")
        bars = resample_completed(self.d, "W", asof=mon)
        self.assertEqual(bars["end"].iloc[-1], thu)
        self.assertEqual(bars["avail"].iloc[-1], mon)

    def test_month_with_holiday_on_last_weekday(self):
        thu = pd.Timestamp("2023-06-29")
        self.assertNotEqual(resample_completed(self.d, "M", asof=thu)["end"].iloc[-1], thu)
        bars = resample_completed(self.d, "M", asof=pd.Timestamp("2023-07-03"))
        self.assertEqual(bars["end"].iloc[-1], thu)
        self.assertEqual(bars["avail"].iloc[-1], pd.Timestamp("2023-07-03"))

    def test_month_complete_on_last_weekday(self):
        bars = resample_completed(self.d, "M", asof=pd.Timestamp("2024-05-31"))
        self.assertEqual(bars["avail"].iloc[-1], pd.Timestamp("2024-05-31"))


class PivotTests(unittest.TestCase):
    def test_pivots_confirmed_n_bars_later(self):
        inst = Instrument("T", synth(2))
        for tf, n in (("D", 5), ("W", 3), ("M", 2)):
            st = inst.states[tf]
            self.assertGreater(len(st.piv_price), 0)
            for pend, conf in zip(st.piv_end, st.piv_confirm):
                i = int(np.searchsorted(st.end, pend))
                self.assertEqual(conf, st.avail[i + n])
                self.assertGreaterEqual(conf, pend)


class ReplayTests(unittest.TestCase):
    """The no-look-ahead check: truncated data and full data as of t must agree exactly."""

    @classmethod
    def setUpClass(cls):
        cls.daily = synth(3)
        cls.full = Instrument("R", cls.daily)
        dates = cls.daily.index
        picks = [pd.Timestamp(x) for x in ("2024-03-28", "2024-04-01", "2023-06-29", "2023-07-03",
                                           "2024-01-19", "2024-01-20", "2024-05-31", "2026-11-27")]
        rng = np.random.default_rng(0)
        picks += list(dates[rng.choice(np.arange(400, len(dates)), 10, replace=False)])
        cls.picks = [p for p in picks if p in dates]

    def test_scan_replay(self):
        for t in self.picks:
            a = scan_at(self.full, t)
            b = scan_at(Instrument("R", self.daily.loc[:t]), t)
            self.assertEqual(set(a), set(b), t)
            for k in a:
                self.assertTrue(_same(a[k], b[k]), f"{t.date()} {k}: full={a[k]} truncated={b[k]}")

    def test_event_replay(self):
        full_events = generate_events(self.full)
        for t in self.picks[:6]:
            want = [(e["label"], e["tf"], e["i"], e["lower"], e["upper"]) for e in full_events if e["date"] <= t]
            got = [(e["label"], e["tf"], e["i"], e["lower"], e["upper"])
                   for e in generate_events(Instrument("R", self.daily.loc[:t]))]
            self.assertEqual(want, got, t)

    def test_index_replay(self):
        d = self.daily.copy()
        d.iloc[::7, d.columns.get_loc("volume")] = np.nan  # gaps in futures volume
        full = Instrument("I", d, kind="index")
        for t in self.picks[:6]:
            a, b = scan_at(full, t), scan_at(Instrument("I", d.loc[:t], kind="index"), t)
            for k in a:
                self.assertTrue(_same(a[k], b[k]), f"{t.date()} {k}")


class ZoneTests(unittest.TestCase):
    def test_zone_width_capped_without_chaining(self):
        prices = np.arange(100.0, 104.0, 0.3)  # each 0.3 apart: chains under a "within x of each other" rule
        ends = np.array(pd.date_range("2020-01-01", periods=len(prices)), dtype="datetime64[ns]")
        zones = build_zones(prices, ends, atr_value=1.0, p=Params())
        self.assertGreater(len(zones), 1)
        for z in zones:
            self.assertLessEqual(z.upper - z.lower, 1.0 + 1e-9)
        self.assertEqual(sum(z.n_pivots for z in zones), len(prices))

    def test_touch_counts_once_until_price_moves_away(self):
        centres = [110.0] * 30
        centres += list(np.arange(109.5, 100.4, -0.5))                 # approach: first touch
        centres += [100.5] * 5                                       # sideways inside: same touch
        centres += [101.0, 101.5, 102.0, 102.0, 102.0, 101.5, 101.0, 100.5]  # 0.5 ATR away: same touch
        centres += [101.0, 101.5, 102.0, 102.5, 103.0, 102.5, 102.0, 101.5, 101.0]  # 1 ATR away, back: touch 2
        c = np.array(centres)
        dates = pd.bdate_range("2024-01-01", periods=len(c))
        d = clean_daily(pd.DataFrame({"open": c, "high": c + 0.5, "low": c - 0.5, "close": c,
                                      "volume": np.full(len(c), 1000.0)}, index=dates))
        inst = Instrument("Z", d)
        k = inst.states["D"].n - 1
        self.assertAlmostEqual(inst.states["D"].atr[k], 1.0, places=6)
        res = zone_touches(inst, "D", k, Zone(100.0, 101.0, 1, None, None), inst.dates[-1])
        self.assertEqual(res["touches"], 2)


class VolumeTests(unittest.TestCase):
    def test_relvol_excludes_today(self):
        v = np.array([1.0] * 20 + [100.0])
        self.assertEqual(relvol_at(v, 20, 20), 100.0)
        self.assertTrue(math.isnan(relvol_at(v, 10, 20)))

    def test_index_relvol_blank_in_expiry_window(self):
        d = synth(4, start="2024-01-01", end="2024-06-28", holidays=False)
        inst = Instrument("NIFTY", d, kind="index")
        self.assertTrue(math.isnan(scan_at(inst, pd.Timestamp("2024-06-27"))["relvol"]))
        self.assertFalse(math.isnan(scan_at(inst, pd.Timestamp("2024-06-12"))["relvol"]))
        stock = Instrument("S", d, kind="stock")
        self.assertFalse(math.isnan(scan_at(stock, pd.Timestamp("2024-06-27"))["relvol"]))


class CorporateActionTests(unittest.TestCase):
    def setUp(self):
        self.d = synth(5, holidays=False)
        self.split = self.d.index[1500]
        u = self.d.copy()
        before = u.index < self.split
        u.loc[before, ["open", "high", "low", "close"]] *= 2   # unadjusted 1-to-2 split
        u.loc[before, "volume"] /= 2
        self.unadjusted = u
        self.bench = synth(6, base=8000, holidays=False)["close"]

    def test_split_detected(self):
        self.assertIn(self.split, find_suspects(self.unadjusted, self.bench))

    def test_unexplained_jump_drops_earlier_history(self):
        d, info = prepare(self.unadjusted, "XYZ", self.bench, actions=pd.DataFrame(columns=["symbol", "date", "ratio", "note"]))
        self.assertEqual(d.index[0], self.split)
        self.assertEqual(info["history_from"], self.split.date().isoformat())

    def test_recorded_split_adjusts_and_keeps_history(self):
        acts = pd.DataFrame({"symbol": ["XYZ"], "date": [self.split], "ratio": [2.0], "note": ["split"]})
        d, info = prepare(self.unadjusted, "XYZ", self.bench, actions=acts)
        self.assertEqual(info["corp_suspects"], "")
        self.assertEqual(len(d), len(self.d))
        self.assertTrue(np.allclose(d["close"].to_numpy(), self.d["close"].to_numpy()))

    def test_genuine_move_marked_with_ratio_one(self):
        acts = pd.DataFrame({"symbol": ["XYZ"], "date": [self.split], "ratio": [1.0], "note": ["genuine"]})
        d, info = prepare(self.unadjusted, "XYZ", self.bench, actions=acts)
        self.assertEqual(info["corp_suspects"], "")
        self.assertEqual(len(d), len(self.unadjusted))


class OutcomeTests(unittest.TestCase):
    def test_outcome_measured_from_next_open(self):
        inst = Instrument("O", synth(7))
        i = 1000
        o = compute_outcomes(inst, i, 0, math.nan, math.nan, "high_relvol", None)
        self.assertAlmostEqual(o["ret5"], inst.c[i + 5] / inst.o[i + 1] - 1)
        self.assertTrue(math.isnan(o["hit"]))  # no direction for relative volume

    def test_no_outcome_on_last_day(self):
        inst = Instrument("O", synth(7))
        self.assertIsNone(compute_outcomes(inst, len(inst.c) - 1, 1, 1.0, 2.0, "near_support", None))


class StatsTests(unittest.TestCase):
    def test_bh_matches_hand_calculation(self):
        q = stats.bh([0.01, 0.04, 0.03, float("nan"), 0.20])
        self.assertTrue(np.allclose(q[[0, 1, 2, 4]], [0.04, 0.0533333, 0.0533333, 0.2], atol=1e-6))
        self.assertTrue(math.isnan(q[3]))

    def test_bootstrap_finds_real_difference(self):
        rng = np.random.default_rng(1)
        ev, bs = rng.normal(1.0, 1, 600), rng.normal(0.0, 1, 1800)
        diff, lo, hi, p = stats.bootstrap_diff(ev, rng.integers(0, 60, 600), bs, rng.integers(0, 60, 1800),
                                               B=500, rng=rng)
        self.assertGreater(lo, 0.5)
        self.assertLess(p, 0.01)

    def test_no_false_discoveries_on_random_walks(self):
        nifty = synth(99, base=8000)
        items = [(f"S{k}", "stock", synth(10 + k)) for k in range(4)]
        ev, bs, err = run_backtest(items, Params(), "2016-06-01", None, nifty, None)
        self.assertEqual(err, {})
        s = stats.summarize(ev, bs, B=300)
        self.assertGreater(len(s), 0)
        self.assertGreater(s["q"].min(), 0.05)
        b = bs.merge(ev[["event_id"]], on="event_id")
        self.assertTrue(0.4 < b["hit"].mean() < 0.6)  # baseline hit near 0.5 on a random walk


if __name__ == "__main__":
    unittest.main()
