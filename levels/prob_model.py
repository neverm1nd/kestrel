"""
Strike-crossing probabilities for NIFTY and SENSEX weekly options.

Two entry points, matching how you trade:
- "open":  expiry-day morning. Decision at the day's open; outcome is that day's high, low and close.
- "close": the day before expiry. Decision at the close; outcome is the next day's high, low and close.
For each, the model gives the probability that price touches, or closes beyond, a level k% away from
the entry price, on either side. Both sides are treated identically.

Inputs, each used only once it would really be known at the decision time:
- India VIX (previous close for "open", same-day close for "close") and 10-day realised volatility
- opening gap ("open" entry only)
- S&P 500, Nasdaq, Nikkei, Hang Seng: the last session completed before the Indian decision day
- NIFTY vs S&P 500 relative strength over 5 and 20 days
- FII index-futures positioning (net long share) and its 5-day change, from the previous day's NSE file
- NIFTY expiry day and days to expiry (NIFTY only; from the NSE option files)

Model: moves are scaled by VIX, then a linear model shifts the centre (direction) and scale (size) from
the inputs, and the leftover distribution is taken from history, not assumed normal. Three versions are
compared out of sample: "none" (no information), "vix" (volatility and gap only) and "full" (everything).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

K_GRID = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0]
EVENTS = ("touch_up", "touch_down", "close_up", "close_down")
BASE_FEATURES = {"open": ["log_vix", "log_rv10", "gap_z", "abs_gap_z"], "close": ["log_vix", "log_rv10"]}
MACRO_FEATURES = ["us_z", "abs_us_z", "nasdaq_z", "asia_z", "rs5", "rs20", "fii_net", "fii_chg5"]
EXPIRY_FEATURES = ["is_expiry", "dte"]
STEP = {"NIFTY": 50, "SENSEX": 100}


def _before(target: pd.DatetimeIndex, s: pd.Series | None) -> np.ndarray:
    """Value of `s` at the last date strictly before each target date."""
    if s is None:
        return np.full(len(target), np.nan)
    s = s.dropna().sort_index()
    if s.empty:
        return np.full(len(target), np.nan)
    pos = np.searchsorted(s.index.values, target.values, side="left") - 1
    vals = s.values[np.clip(pos, 0, None)]
    return np.where(pos >= 0, vals, np.nan).astype(float)


def _on_or_before(target: pd.DatetimeIndex, s: pd.Series | None) -> np.ndarray:
    if s is None:
        return np.full(len(target), np.nan)
    s = s.dropna().sort_index()
    pos = np.searchsorted(s.index.values, target.values, side="right") - 1
    vals = s.values[np.clip(pos, 0, None)] if len(s) else np.array([np.nan])
    return np.where(pos >= 0, vals, np.nan).astype(float)


def build_dataset(spot: pd.DataFrame, vix: pd.DataFrame | None, glob: dict, fii: pd.DataFrame | None,
                  expiries: set | None, entry: str) -> pd.DataFrame:
    """One row per decision day with its features and the outcome (percent moves from entry)."""
    s = spot.sort_index()
    o, h, l, c = (s[x].to_numpy(float) for x in ("open", "high", "low", "close"))
    dates = s.index
    logret = np.r_[np.nan, np.diff(np.log(c))]
    rv10 = pd.Series(logret).rolling(10, min_periods=8).std().to_numpy() * 100 * math.sqrt(252)
    n = len(s)
    if entry == "open":
        dec = np.arange(1, n)                       # decide at open of day t, outcome same day
        tgt = dec
        entry_px = o[dec]
        info = dec - 1                              # last close fully known
        vixv = _before(dates[dec], vix["close"] if vix is not None else None)
    else:
        dec = np.arange(0, n - 1)                   # decide at close of day t, outcome on t+1
        tgt = dec + 1
        entry_px = c[dec]
        info = dec
        vixv = _on_or_before(dates[dec], vix["close"] if vix is not None else None)
    sigma = vixv / math.sqrt(252)                   # VIX-implied daily move, %
    df = pd.DataFrame({"date": dates[dec], "target": dates[tgt], "entry": entry_px, "sigma": sigma})
    df["r"] = (c[tgt] / entry_px - 1) * 100
    df["up"] = np.clip((h[tgt] / entry_px - 1) * 100, 0, None)
    df["dn"] = np.clip((1 - l[tgt] / entry_px) * 100, 0, None)
    df["log_vix"] = np.log(vixv)
    df["log_rv10"] = np.log(rv10[info])
    if entry == "open":
        gap = (o[dec] / c[dec - 1] - 1) * 100
        df["gap_z"] = gap / sigma
        df["abs_gap_z"] = np.abs(df["gap_z"])
    dts = pd.DatetimeIndex(df["date"])
    rets = {}
    for name in ("SP500", "NASDAQ", "NIKKEI", "HANGSENG"):
        g = glob.get(name)
        rets[name] = None if g is None else g["close"].pct_change() * 100
    df["us_z"] = _before(dts, rets["SP500"]) / sigma
    df["abs_us_z"] = np.abs(df["us_z"])
    df["nasdaq_z"] = _before(dts, rets["NASDAQ"]) / sigma
    asia = [x for x in (_before(dts, rets["NIKKEI"]), _before(dts, rets["HANGSENG"]))]
    df["asia_z"] = np.nanmean(np.vstack(asia), axis=0) / sigma if all(np.isfinite(a).any() for a in asia) else np.nan
    for k in (5, 20):
        nifty_k = (c[info] / np.r_[np.full(k, np.nan), c[:-k]][info] - 1) * 100
        sp = glob.get("SP500")
        sp_k = _before(dts, None if sp is None else sp["close"].pct_change(k) * 100)
        df[f"rs{k}"] = nifty_k - sp_k
    if fii is not None and len(fii):
        long_, short_ = fii["fut_idx_long"].astype(float), fii["fut_idx_short"].astype(float)
        net = (long_ - short_) / (long_ + short_)
        df["fii_net"] = _before(dts, net)
        df["fii_chg5"] = _before(dts, net - net.shift(5))
    else:
        df["fii_net"] = df["fii_chg5"] = np.nan
    if expiries:
        exp = np.array(sorted(pd.Timestamp(e) for e in expiries), dtype="datetime64[ns]")
        tg = pd.DatetimeIndex(df["target"]).values
        df["is_expiry"] = np.isin(tg, exp).astype(float)
        pos = np.searchsorted(exp, tg, side="left")
        nxt = np.where(pos < len(exp), exp[np.clip(pos, 0, len(exp) - 1)], np.datetime64("NaT"))
        df["dte"] = (nxt - tg) / np.timedelta64(1, "D")
    else:
        df["is_expiry"] = df["dte"] = np.nan
    ok = np.isfinite(df["sigma"]) & np.isfinite(df["r"]) & (df["sigma"] > 0)
    return df[ok].reset_index(drop=True)


def _ridge(X: np.ndarray, y: np.ndarray, lam: float = 1.0) -> np.ndarray:
    pen = lam * np.eye(X.shape[1])
    pen[0, 0] = 0.0
    return np.linalg.solve(X.T @ X + pen, X.T @ y)


class Model:
    """Location-scale model with an empirical residual distribution."""

    def __init__(self, features: list, normalise: bool = True):
        self.features, self.normalise = list(features), normalise

    def _X(self, df: pd.DataFrame, fit: bool = False) -> np.ndarray:
        F = df[self.features].to_numpy(float) if self.features else np.zeros((len(df), 0))
        if fit:
            self.mu = np.nanmean(F, axis=0) if F.shape[1] else np.zeros(0)
            sd = np.nanstd(F, axis=0) if F.shape[1] else np.zeros(0)
            self.sd = np.where(sd > 0, sd, 1.0)
            # Features with gaps in the training data get an explicit "missing" indicator, so a stale feed is
            # visible to the model instead of silently acting as the average.
            self.missing = [j for j in range(F.shape[1]) if np.isnan(F[:, j]).any()]
        M = np.isnan(F)
        Z = np.where(M, 0.0, (F - self.mu) / self.sd) if F.shape[1] else F
        parts = [np.ones((len(df), 1)), Z]
        if self.missing:
            parts.append(M[:, self.missing].astype(float))
        return np.hstack(parts)

    def _sig(self, df):
        return df["sigma"].to_numpy(float) if self.normalise else np.ones(len(df))

    def fit(self, df: pd.DataFrame) -> "Model":
        X, sig = self._X(df, fit=True), self._sig(df)
        z = df["r"].to_numpy(float) / sig
        self.b_r = _ridge(X, z)
        e = z - X @ self.b_r
        self.g_r = _ridge(X, np.log(np.abs(e) + 1e-3))
        self.eps = np.sort(e / np.exp(X @ self.g_r))
        self.b_t, self.eta = {}, {}
        for side in ("up", "dn"):
            w = np.log(df[side].to_numpy(float) / sig + 0.01)
            self.b_t[side] = _ridge(X, w)
            self.eta[side] = np.sort(w - X @ self.b_t[side])
        return self

    def prob(self, df: pd.DataFrame, k: float) -> dict:
        X, sig = self._X(df), self._sig(df)
        mu, s = X @ self.b_r, np.exp(X @ self.g_r)
        n = len(self.eps)
        hi = (k / sig - mu) / s
        lo = (-k / sig - mu) / s
        out = {"close_up": 1 - np.searchsorted(self.eps, hi, side="left") / n,
               "close_down": np.searchsorted(self.eps, lo, side="right") / n}
        for side, ev in (("up", "touch_up"), ("dn", "touch_down")):
            x = np.log(k / sig + 0.01) - X @ self.b_t[side]
            out[ev] = 1 - np.searchsorted(self.eta[side], x, side="left") / len(self.eta[side])
        return out


class GBMModel(Model):
    """Non-linear version of Model: the mean of the standardised move comes from gradient-boosted trees
    (scikit-learn HistGradientBoostingRegressor, which handles gaps natively). The scale, the residual
    distribution and the touch probabilities are fitted as in Model, on the boosted residuals.
    sklearn is imported lazily, so the live app does not need it."""

    def fit(self, df: pd.DataFrame) -> "GBMModel":
        from sklearn.ensemble import HistGradientBoostingRegressor
        Model.fit(self, df)                      # ridge pieces: scale, touch probabilities, fallback
        raw = df[self.features].to_numpy(float)
        z = df["r"].to_numpy(float) / self._sig(df)
        self.gbm = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.05, max_depth=3,
                                                 min_samples_leaf=100, random_state=0).fit(raw, z)
        e = z - self.gbm.predict(raw)
        X = self._X(df)
        self.g_r = _ridge(X, np.log(np.abs(e) + 1e-3))
        self.eps = np.sort(e / np.exp(X @ self.g_r))
        return self

    def prob(self, df: pd.DataFrame, k: float) -> dict:
        X, sig = self._X(df), self._sig(df)
        mu = self.gbm.predict(df[self.features].to_numpy(float))
        s = np.exp(X @ self.g_r)
        n = len(self.eps)
        hi = (k / sig - mu) / s
        lo = (-k / sig - mu) / s
        out = {"close_up": 1 - np.searchsorted(self.eps, hi, side="left") / n,
               "close_down": np.searchsorted(self.eps, lo, side="right") / n}
        for side, ev in (("up", "touch_up"), ("dn", "touch_down")):
            x = np.log(k / sig + 0.01) - X @ self.b_t[side]
            out[ev] = 1 - np.searchsorted(self.eta[side], x, side="left") / len(self.eta[side])
        return out


def model_specs(symbol: str, entry: str, df: pd.DataFrame) -> dict:
    base = BASE_FEATURES[entry]
    full = base + [f for f in MACRO_FEATURES if df[f].notna().mean() > 0.5]
    if symbol == "NIFTY" and df["is_expiry"].notna().mean() > 0.5:
        full += EXPIRY_FEATURES
    specs = {"none": ([], False), "vix": (base, True), "full": (full, True)}
    if _sklearn_available():                  # the boosted model is compared only where scikit-learn is installed
        specs["gbm"] = (full, True, GBMModel)
    return specs


def _sklearn_available() -> bool:
    try:
        import sklearn  # noqa: F401
        return True
    except ImportError:
        return False


def outcomes(df: pd.DataFrame, k: float) -> dict:
    return {"touch_up": (df["up"] >= k).to_numpy(float), "touch_down": (df["dn"] >= k).to_numpy(float),
            "close_up": (df["r"] >= k).to_numpy(float), "close_down": (df["r"] <= -k).to_numpy(float)}


def walk_forward(df: pd.DataFrame, specs: dict, min_train_years: int = 3, test_end=None) -> pd.DataFrame:
    """Yearly walk-forward predictions. Long format: date, model, event, k, p, y."""
    years = sorted(pd.DatetimeIndex(df["date"]).year.unique())
    rows = []
    for Y in years[min_train_years:]:
        start = pd.Timestamp(year=int(Y), month=1, day=1)
        train = df[df["date"] < start - pd.Timedelta(days=5)]
        test = df[(df["date"] >= start) & (df["date"] < start + pd.DateOffset(years=1))]
        if test_end is not None:
            test = test[test["date"] <= test_end]
        if len(train) < 500 or test.empty:
            continue
        for name, spec in specs.items():
            feats, norm = spec[0], spec[1]
            cls = spec[2] if len(spec) > 2 else Model
            m = cls(feats, norm).fit(train)
            for k in K_GRID:
                p, y = m.prob(test, k), outcomes(test, k)
                for ev in EVENTS:
                    rows.append(pd.DataFrame({"date": test["date"].to_numpy(), "is_expiry": test["is_expiry"].to_numpy(),
                                              "model": name, "event": ev, "k": k, "p": p[ev], "y": y[ev]}))
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


def skill(pred: pd.DataFrame, B: int = 500, seed: int = 3) -> pd.DataFrame:
    """Brier score per model, skill vs the no-information model, and full-vs-vix with a block bootstrap."""
    if pred.empty:
        return pd.DataFrame()
    pred = pred.assign(se=(pred["p"] - pred["y"]) ** 2)
    out = []
    for subset, mask in (("all days", np.ones(len(pred), bool)), ("NIFTY expiry days", pred["is_expiry"] == 1)):
        sub = pred[mask]
        if sub.empty:
            continue
        b = sub.groupby("model")["se"].mean()
        daily = sub.pivot_table(index="date", columns="model", values="se", aggfunc="mean")
        rec = {"subset": subset, "days": len(daily)}
        for mname in b.index:
            rec[f"brier_{mname}"] = b[mname]
            rec[f"skill_{mname}_vs_none"] = 1 - b[mname] / b["none"] if "none" in b else math.nan
        if {"full", "vix"} <= set(daily.columns):
            d = (daily["vix"] - daily["full"]).dropna()  # positive = full is better
            blocks = (pd.DatetimeIndex(d.index).values.astype("datetime64[D]").astype(np.int64) // 28)
            ub, inv = np.unique(blocks, return_inverse=True)
            sums, cnt = np.bincount(inv, d.to_numpy()), np.bincount(inv).astype(float)
            w = np.random.default_rng(seed).multinomial(len(ub), np.full(len(ub), 1 / len(ub)), size=B)
            boot = (w @ sums) / (w @ cnt)
            rec.update({"full_minus_vix_improvement": float(d.mean()),
                        "ci_lo": float(np.percentile(boot, 2.5)), "ci_hi": float(np.percentile(boot, 97.5)),
                        "p": float(min(1.0, 2 * min((boot <= 0).mean(), (boot >= 0).mean()) + 1 / B))})
        out.append(rec)
    return pd.DataFrame(out)


def calibration(pred: pd.DataFrame, model: str = "full") -> pd.DataFrame:
    bins = [0, 0.02, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0001]
    sub = pred[pred["model"] == model]
    if sub.empty:
        return pd.DataFrame()
    cut = pd.cut(sub["p"], bins, right=False)
    g = sub.groupby(cut, observed=True).agg(predicted=("p", "mean"), observed=("y", "mean"), count=("y", "size"))
    g.index = [f"{iv.left:.2f}-{min(iv.right, 1):.2f}" for iv in g.index]
    return g.reset_index().rename(columns={"index": "bin"})


def live_table(model: Model, row: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Probabilities for strikes around the entry price for one decision row."""
    entry = float(row["entry"].iloc[0])
    step = STEP.get(symbol, 50)
    out = []
    for k in K_GRID:
        p = model.prob(row, k)
        out.append({"distance_pct": k,
                    "call_strike": int(math.ceil(entry * (1 + k / 100) / step) * step),
                    "put_strike": int(math.floor(entry * (1 - k / 100) / step) * step),
                    "p_touch_up": float(p["touch_up"][0]), "p_close_above": float(p["close_up"][0]),
                    "p_touch_down": float(p["touch_down"][0]), "p_close_below": float(p["close_down"][0])})
    return pd.DataFrame(out)


def next_decision_row(spot: pd.DataFrame, vix, glob, fii, expiries, entry: str, next_date: pd.Timestamp,
                      open_price: float | None = None) -> pd.DataFrame:
    """
    Feature row for the next decision, with no outcome yet. "close": decide at the latest close, outcome on
    next_date. "open": decide at next_date's open; without open_price it assumes no gap (recompute at the open).
    """
    s = spot.sort_index()
    last_close = float(s["close"].iloc[-1])
    px = last_close if open_price is None else float(open_price)
    bar = pd.DataFrame({"open": [px], "high": [px], "low": [px], "close": [px]}, index=pd.DatetimeIndex([next_date]))
    ext = pd.concat([s[["open", "high", "low", "close"]], bar])
    df = build_dataset(ext, vix, glob, fii, expiries, entry)
    return df.tail(1).reset_index(drop=True)
