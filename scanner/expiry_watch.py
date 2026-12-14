"""Days-to-expiry awareness and the gamma / expiry alert.

DTE comes from the nearest live expiry in Kite's instrument list, so it needs Kite logged in.
The alert uses the latest stored NIFTY reading (taken every 5 minutes in market hours): spot against max
pain and the highest call and put OI strikes. Reads only; nothing is placed.
"""
from datetime import datetime

from scanner.options_chain import now_ist, today_ist

UNDERLYINGS = ["NIFTY", "BANKNIFTY", "SENSEX"]
PIN_FROM = (12, 30)     # 0 and 1 DTE: max pain and OI walls matter most from this time (IST)
NEAR_MP_PCT = 0.3       # spot within this % of max pain raises the alert
ALERT_UNDERLYING = "NIFTY"


def pinning_now(dte: int | None, n: datetime) -> bool:
    """0 or 1 DTE, at or after 12:30 IST."""
    return dte is not None and dte <= 1 and (n.hour, n.minute) >= PIN_FROM


def dte_status(kite) -> list[dict]:
    """Nearest expiry and days to it for each underlying. Without Kite, dte is None."""
    from scanner.pro_tools import _nearest_expiry
    n = now_ist()
    out = []
    for name in UNDERLYINGS:
        expiry = None
        if kite is not None:
            try:
                expiry = _nearest_expiry(kite, name)
            except Exception:
                expiry = None
        dte = (expiry - today_ist()).days if expiry else None
        out.append({
            "underlying": name,
            "expiry": expiry.isoformat() if expiry else None,
            "dte": dte,
            "expiry_day": dte == 0,
            "pinning": pinning_now(dte, n),
        })
    return out


def gamma_alert(latest: dict | None) -> dict:
    """Alert when NIFTY spot is within 0.3% of max pain, or beyond the highest call or put OI strike."""
    base = {"active": False, "reasons": [], "dist_max_pain_pct": None, "call_wall": None, "put_wall": None,
            "as_of": None}
    if not latest or latest.get("spot") is None:
        return base
    spot = latest["spot"]
    mp = latest.get("max_pain")
    cw, pw = latest.get("call_wall"), latest.get("put_wall")
    reasons = []
    dist = None
    # Every figure comes from the same stored chain reading, and the copy says when it was taken.
    when = str(latest.get("ts") or "")[11:16] or "latest"
    if mp:
        dist = round((spot - mp) / mp * 100, 2)
        if abs(dist) <= NEAR_MP_PCT:
            reasons.append(f"spot {spot:,.0f} is {dist:+.2f}% from max pain {mp:,.0f} ({when})")
    if cw and spot > cw:
        reasons.append(f"spot {spot:,.0f} is above the call wall {cw:,.0f} ({when})")
    if pw and spot < pw:
        reasons.append(f"spot {spot:,.0f} is below the put wall {pw:,.0f} ({when})")
    return {**base, "active": bool(reasons), "reasons": reasons, "dist_max_pain_pct": dist,
            "call_wall": cw, "put_wall": pw, "as_of": latest.get("ts")}
