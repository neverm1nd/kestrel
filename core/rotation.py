"""ROTATION: is money moving between US tech and India (the two decoupled), and is that unwinding?

All inputs are as of yesterday's close (known before 09:15):
  corr60 / corr20   correlation of NIFTY's daily returns with the previous Nasdaq session, 60 and 20 days
  rel60             NIFTY's 60-day return minus the Nasdaq's
  ndq10, nifty10    10-day returns
  FII               index-futures net position ((long - short) / (long + short), NSE participant OI) and
                    its 5-day change; FII cash buying over the last 5 sessions (NSE, data/fii_dii.json)

State:
  ON      decoupled (corr60 < 0.15) and NIFTY 5%+ ahead of or behind the Nasdaq over 60 days
  UNWIND  ON (now or within the last 10 sessions) and at least 2 of: short-term correlation back above 0.30;
          the Nasdaq up 3%+ in 10 days and beating NIFTY; FIIs selling (5-day cash net < 0 or futures net
          falling 0.05+ in 5 days)
  OFF     otherwise
Research (2016-26, research/rotation.py): the rotation does NOT predict NIFTY's direction. While decoupled,
US moves passed through to India's open about half as much as usual; since 2024 a falling Nasdaq was
followed by a firmer NIFTY. Realignment came mostly from the Nasdaq catching up, not NIFTY falling.
So this is context for which side to lean and when to be careful, not a buy or sell signal.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "data" / "rotation_state.json"
CORR_ON = 0.15
REL_ON = 0.05
CORR_BACK = 0.30
NDQ_CATCHUP = 0.03
FII_FUT_DROP = 0.05
UNWIND_LOOKBACK = 10
MAX_FII_AGE_DAYS = 7           # older FII positions (download behind) are ignored, not carried forward


def _before(dates: pd.DatetimeIndex, s: pd.Series) -> np.ndarray:
    s = s.dropna().sort_index()
    pos = np.searchsorted(s.index.values, dates.values, side="left") - 1
    return np.where(pos >= 0, s.values[np.clip(pos, 0, None)], np.nan)


def series(nifty: pd.Series, nasdaq: pd.Series, fii: pd.DataFrame | None = None) -> pd.DataFrame:
    """Daily rotation inputs and state per Indian session (each row uses data up to the previous close)."""
    df = pd.DataFrame({"nifty": nifty.sort_index()})
    df["ndq"] = _before(df.index, nasdaq)
    df = df.dropna()
    rn, rq = np.log(df["nifty"]).diff(), np.log(df["ndq"]).diff()
    x = pd.DataFrame(index=df.index)
    x["corr60"] = rn.rolling(60).corr(rq)
    x["corr20"] = rn.rolling(20).corr(rq)
    ln, lq = np.log(df["nifty"]), np.log(df["ndq"])
    x["rel60"] = (ln - ln.shift(60)) - (lq - lq.shift(60))
    x["ndq10"] = lq - lq.shift(10)
    x["nifty10"] = ln - ln.shift(10)
    if fii is not None and len(fii):
        net = (fii["fut_idx_long"] - fii["fut_idx_short"]) / (fii["fut_idx_long"] + fii["fut_idx_short"])
        net.index = pd.to_datetime(net.index)
        x["fii_fut"] = _before(x.index + pd.Timedelta(days=1), net)     # positions published after each close
        seen = pd.Series([d.toordinal() for d in net.index], index=net.index, dtype=float)
        age = np.array([d.toordinal() for d in x.index], dtype=float) - _before(x.index + pd.Timedelta(days=1), seen)
        x.loc[~(age <= MAX_FII_AGE_DAYS), "fii_fut"] = np.nan          # also NaN when no data at all
        x["fii_fut_chg5"] = x["fii_fut"] - x["fii_fut"].shift(5)
    else:
        x["fii_fut"] = x["fii_fut_chg5"] = np.nan
    x = x.shift(1)                                                       # as of yesterday's close
    on = (x["corr60"] < CORR_ON) & (x["rel60"].abs() >= REL_ON)
    x["on"] = on
    recent_on = on.astype(float).rolling(UNWIND_LOOKBACK, min_periods=1).max().astype(bool)
    fii_sell = x["fii_fut_chg5"] <= -FII_FUT_DROP
    sig = ((x["corr20"] > CORR_BACK).astype(int)
           + ((x["ndq10"] >= NDQ_CATCHUP) & (x["ndq10"] > x["nifty10"])).astype(int)
           + fii_sell.fillna(False).astype(int))
    x["unwind_signals"] = sig
    x["state"] = np.where(recent_on & (sig >= 2), "UNWIND", np.where(on, "ON", "OFF"))
    return x


def _cash_5d(records: list[dict], today: date) -> float | None:
    rows = [r for r in records if r.get("date") and r["date"] < today.isoformat()][-5:]
    return round(sum(float(r.get("fii_net") or 0) for r in rows), 0) if len(rows) >= 3 else None


def state(today: date, nifty: pd.Series, nasdaq: pd.Series, fii: pd.DataFrame | None = None,
          cash: list[dict] | None = None) -> dict:
    """Rotation state for the Indian session on `today`."""
    hist = nifty[nifty.index < pd.Timestamp(today)]
    t = pd.Timestamp(today)
    x = series(pd.concat([hist, pd.Series([np.nan], index=[t])]).ffill(), nasdaq, fii)
    if t not in x.index or pd.isna(x.loc[t, "corr60"]):
        raise ValueError("not enough history")
    r = x.loc[t]
    cash5 = _cash_5d(cash or [], today)
    st = str(r["state"])
    signals = int(r["unwind_signals"])
    if st in ("ON", "UNWIND") and cash5 is not None and cash5 < 0 and not (r["fii_fut_chg5"] <= -FII_FUT_DROP):
        signals += 1                                        # FII cash selling counts when futures data is silent
        if st == "ON" and signals >= 2:
            st = "UNWIND"
    return {"day": today.isoformat(), "state": st,
            "direction": "into India" if r["rel60"] > 0 else "out of India",
            "corr60": round(float(r["corr60"]), 2), "corr20": round(float(r["corr20"]), 2),
            "rel60_pct": round(100 * float(r["rel60"]), 1), "ndq10_pct": round(100 * float(r["ndq10"]), 1),
            "nifty10_pct": round(100 * float(r["nifty10"]), 1),
            "fii_fut": None if pd.isna(r["fii_fut"]) else round(float(r["fii_fut"]), 3),
            "fii_fut_chg5": None if pd.isna(r["fii_fut_chg5"]) else round(float(r["fii_fut_chg5"]), 3),
            "fii_cash_5d_cr": cash5, "unwind_signals": signals}


def live(today: date | None = None) -> dict:
    from levels import data as ld, macro
    from scanner import fii_dii
    today = today or date.today()
    nifty = ld.read_cache("IDX_NIFTY")
    ndq = macro.load_global("NASDAQ")
    if nifty is None or ndq is None:
        raise ValueError("no NIFTY or Nasdaq history")
    fii = macro.load_participant("FII")
    try:
        cash = fii_dii.load_records()
    except Exception:
        cash = []
    return state(today, nifty["close"], ndq["close"], fii, cash)


def remember(s: dict) -> str | None:
    """Store today's state; return the previous state if it changed (for an alert), else None."""
    try:
        prev = json.loads(STATE_FILE.read_text())
    except Exception:
        prev = {}
    changed = prev.get("state") if prev.get("day") != s["day"] and prev.get("state") not in (None, s["state"]) else None
    if prev.get("day") != s["day"]:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(s, indent=1))
    return changed


def text(s: dict, changed_from: str | None = None) -> str:
    fii = []
    if s.get("fii_fut") is not None:
        fii.append(f"FII index futures net {s['fii_fut']:+.2f} ({s['fii_fut_chg5']:+.2f} in 5 days)")
    if s.get("fii_cash_5d_cr") is not None:
        fii.append(f"FII cash 5 days ₹{s['fii_cash_5d_cr']:+,.0f} cr")
    base = (f"NIFTY vs Nasdaq 60 days {s['rel60_pct']:+.1f}%, correlation {s['corr60']:+.2f} "
            f"(normal about +0.30)" + (" · " + " · ".join(fii) if fii else ""))
    head = {"ON": f"ROTATION ON ({s['direction']})", "UNWIND": f"ROTATION UNWIND RISK ({s['direction']})",
            "OFF": "Rotation off"}[s["state"]]
    if changed_from:
        head += f" · CHANGED from {changed_from}"
    tail = {"ON": " India is moving on its own: US moves have passed into India's open about half as much.",
            "UNWIND": (f" {s['unwind_signals']} of the unwind signs (correlation returning, Nasdaq catching up, "
                       f"FII selling). Expect US moves to matter again; be careful with size."),
            "OFF": ""}[s["state"]]
    return f"{head}: {base}.{tail}"


def tag(s: dict | None) -> str | None:
    """Compact form for the paper log, e.g. 'ON:into India'."""
    return f"{s['state']}:{s['direction']}" if s else None


def flow_side(tagged: str | None, direction: str | None) -> str:
    """'with the flow' / 'against the flow' / 'unwind risk' / 'no rotation' for a logged idea."""
    if not tagged:
        return "unknown"
    st, _, way = tagged.partition(":")
    if st == "OFF":
        return "no rotation"
    if st == "UNWIND":
        return "unwind risk"
    if direction not in ("bullish", "bearish"):
        return "neutral trade"
    up = way == "into India"
    return "with the flow" if (direction == "bullish") == up else "against the flow"


def note(s: dict | None, direction: str | None) -> str:
    """Short note for a pick message, else ''."""
    if not s or s["state"] == "OFF":
        return ""
    if s["state"] == "UNWIND":
        return "rotation unwind risk: US moves may matter again"
    against = (s["direction"] == "into India" and direction == "bearish") or \
              (s["direction"] == "out of India" and direction == "bullish")
    return f"rotation {s['direction']}" + (": this trade bets against the flow" if against else "")
