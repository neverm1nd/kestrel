"""
Live strike probabilities for Kestrel, recomputed with the current index price (for example at the open
on expiry day, when the gap is known). Uses the model chosen by the last run_prob_model.py run.
Read-only. Probabilities describe past behaviour, not certainties.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd

from levels import data as ld
from levels import macro
from levels import prob_model as pm

ROOT = Path(__file__).resolve().parent.parent
LATEST = ROOT / "data" / "prob_model" / "latest.json"
_cache: dict = {}


def latest() -> dict:
    if not LATEST.exists():
        return {"available": False, "hint": "Run: python scripts\\run_prob_model.py"}
    d = json.loads(LATEST.read_text(encoding="utf-8"))
    d["available"] = True
    return d


def _load(today: date) -> dict:
    key = ("inputs", today)
    if key not in _cache:
        from levels import nse_fo
        exp = set()
        for f in sorted(nse_fo.FO_DIR.glob("opt_*.csv.gz")):
            df = pd.read_csv(f, usecols=["symbol", "expiry"], compression="gzip")
            exp |= set(pd.to_datetime(df.loc[df["symbol"] == "NIFTY", "expiry"]).unique())
        _cache.clear()
        _cache[key] = {"vix": ld.vix_daily(), "glob": {n: macro.load_global(n) for n in macro.GLOBAL},
                       "fii": macro.load_participant("FII"), "expiries": exp}
    return _cache[key]


def live(symbol: str, entry: str, price: float, today: date | None = None) -> dict:
    today = today or date.today()
    t = pd.Timestamp(today)
    inp = _load(today)
    spot = ld.read_cache(f"IDX_{symbol}")
    if spot is None or inp["vix"] is None:
        raise ValueError(f"No cached history for {symbol} or India VIX")
    base = spot[spot.index < t][["open", "high", "low", "close"]]
    exp = inp["expiries"] if symbol == "NIFTY" else None
    mkey = ("model", today, symbol, entry)
    info = latest().get("symbols", {}).get(symbol, {}).get(entry, {})
    feats = info.get("features") or pm.BASE_FEATURES[entry]
    if mkey not in _cache:
        df = pm.build_dataset(base, inp["vix"], inp["glob"], inp["fii"], exp, entry)
        _cache[mkey] = pm.Model([f for f in feats if f in df.columns], True).fit(df)
    model = _cache[mkey]
    if entry == "open":
        row = pm.next_decision_row(base, inp["vix"], inp["glob"], inp["fii"], exp, "open", t, open_price=price)
        target = today
    else:
        bar = pd.DataFrame({"open": [price], "high": [price], "low": [price], "close": [price]}, index=pd.DatetimeIndex([t]))
        ext = pd.concat([base, bar])
        nxt = pd.bdate_range(t + pd.Timedelta(days=1), periods=1)[0]
        row = pm.next_decision_row(ext, inp["vix"], inp["glob"], inp["fii"], exp, "close", nxt)
        target = nxt.date()
    table = pm.live_table(model, row, symbol)
    return {"symbol": symbol, "entry": entry, "entry_price": price, "for_date": str(target),
            "model_used": info.get("model_used", "vix"), "features": model.features,
            "table": table.to_dict("records")}
