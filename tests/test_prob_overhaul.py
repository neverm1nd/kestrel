"""Section 2 of the algorithm overhaul: explicit missing-value indicators and the gradient-boosted model.
The boosted model is only used when it beats the VIX-only baseline out of sample (it did not, so the default
is unchanged)."""
import unittest

import numpy as np
import pandas as pd

from levels import prob_model as pm


def frame(n=900, seed=1, gap=False):
    rng = np.random.default_rng(seed)
    x1, x2 = rng.normal(size=n), rng.normal(size=n)
    if gap:
        x2 = x2.copy()
        x2[::7] = np.nan                 # a stale feed: every seventh day missing
    sigma = np.full(n, 0.01)
    r = 0.002 * np.nan_to_num(x1) + rng.normal(scale=0.01, size=n)
    return pd.DataFrame({"x1": x1, "x2": x2, "sigma": sigma, "r": r,
                         "up": np.abs(r) + 0.005, "dn": np.abs(r) + 0.005})


class MissingIndicators(unittest.TestCase):
    def test_gaps_get_an_indicator_column(self):
        df = frame(gap=True)
        m = pm.Model(["x1", "x2"]).fit(df)
        self.assertEqual(m.missing, [1])                  # x2 had gaps in training
        X = m._X(df)
        self.assertEqual(X.shape[1], 1 + 2 + 1)           # intercept, two features, one indicator
        self.assertTrue(np.all(np.isin(X[:, -1], [0.0, 1.0])))
        self.assertEqual(int(X[:, -1].sum()), int(df["x2"].isna().sum()))

    def test_missing_value_is_not_the_average(self):
        df = frame(gap=True)
        m = pm.Model(["x1", "x2"]).fit(df)
        row = df.iloc[[0]].copy()
        row["x2"] = np.nan
        X = m._X(row)
        self.assertEqual(X[0, 2], 0.0)                    # the standardised value is 0 ...
        self.assertEqual(X[0, -1], 1.0)                   # ... and the indicator says it was missing

    def test_complete_data_has_no_indicator(self):
        df = frame(gap=False)
        m = pm.Model(["x1", "x2"]).fit(df)
        self.assertEqual(m.missing, [])
        self.assertEqual(m._X(df).shape[1], 3)


class GBM(unittest.TestCase):
    def test_probabilities_are_valid_and_fall_with_the_threshold(self):
        df = frame()
        m = pm.GBMModel(["x1", "x2"]).fit(df)
        ks = [0.005, 0.01, 0.02]
        probs = [m.prob(df, k) for k in ks]
        for p in probs:
            for name in ("close_up", "close_down", "touch_up", "touch_down"):
                self.assertTrue(np.all((p[name] >= 0) & (p[name] <= 1)), name)
        ups = [p["close_up"].mean() for p in probs]
        self.assertTrue(ups[0] >= ups[1] >= ups[2])       # a bigger move is less likely

    def test_model_spec_is_registered(self):
        df = frame()
        df["is_expiry"] = 0.0
        df["dte"] = 1.0
        for col in pm.MACRO_FEATURES:
            df[col] = np.nan                              # no macro feed: those features are not used
        specs = pm.model_specs("SENSEX", "open", df)
        self.assertIs(specs["gbm"][2], pm.GBMModel)
        self.assertIs(specs["vix"][1], True)

if __name__ == "__main__":
    unittest.main()
