"""
Exit and order-safety rules for open option positions. Pure functions: no Kite calls, no clocks.

Config: the `exits` section of config/trading_plan.yaml. Defaults below match that file.

- classify / hard_stop_loss / hard_stop_breached: the per-strategy hard stop.
- gamma_tier: the 0-1 DTE guard. Tier 1 warns; tier 2 is an exit trigger.
- square_off_due: which NRML and MIS positions are closed at the square-off, and when.
- kill_switch_breached: the day loss that closes everything.
- spread_guard: blocks an approval while the option book is too wide.

Whether a trigger alerts or exits is decided by the caller, using auto_execute_exits. Kill-switch and
square-off always execute.
"""
from __future__ import annotations

from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "config" / "trading_plan.yaml"

DEFAULTS = {
    "auto_execute_exits": False,
    "kill_switch_daily_loss_inr": 51491,
    "hard_stop": {"credit_pct_2plus_dte": 100, "credit_pct_0_1_dte": 75, "debit_pct": 40},
    "squareoff": {"mis_time": "15:12", "nrml_expiry_day_time": "15:15"},
    "gamma_guard": {"tier1_spot_pct": 0.20, "tier2_spot_pct": 0.15, "tier2_short_delta": 0.40},
    "max_spread": {"pct_of_mid": 1.5, "abs_inr": 2.50, "abs_below_price": 150},
}


def load_config() -> dict:
    """The exits section of the trading plan, with defaults for anything missing."""
    import copy
    cfg = copy.deepcopy(DEFAULTS)
    try:
        import yaml
        raw = (yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}).get("exits") or {}
    except Exception:
        return cfg
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg


def hhmm_min(text: str) -> int:
    h, m = str(text).split(":")
    return int(h) * 60 + int(m)


# ── Hard stop ───────────────────────────────────────────────────

def classify(legs: list[dict]) -> dict:
    """A position's premium at entry. Shorts received premium, longs paid it. Net credit is a credit strategy;
    net debit is a debit strategy. legs: {quantity (signed), average_price}."""
    net = 0.0
    for leg in legs:
        q = int(leg.get("quantity") or 0)
        px = float(leg.get("average_price") or 0)
        net += -q * px                      # shorts (q < 0) add credit, longs (q > 0) subtract
    return {"kind": "credit" if net > 0 else "debit", "premium": round(abs(net), 2)}


def hard_stop_loss(kind: str, premium: float, dte: int, cfg: dict | None = None) -> float:
    """Loss in rupees that triggers the hard stop. Credit: a share of the credit received, tighter on 0-1 DTE.
    Debit: a share of the debit paid."""
    hs = (cfg or load_config())["hard_stop"]
    if kind == "credit":
        pct = hs["credit_pct_0_1_dte"] if dte <= 1 else hs["credit_pct_2plus_dte"]
    else:
        pct = hs["debit_pct"]
    return round(premium * pct / 100.0, 2)


def hard_stop_breached(mtm: float, kind: str, premium: float, dte: int, cfg: dict | None = None) -> bool:
    return mtm <= -hard_stop_loss(kind, premium, dte, cfg) and premium > 0


# ── Gamma guard (0 and 1 DTE only) ──────────────────────────────

def gamma_tier(spot: float, shorts: list[dict], dte: int, cfg: dict | None = None) -> tuple[int, str]:
    """shorts: {strike, delta} for each short leg. Returns (tier, reason). 0 = nothing, 1 = warning,
    2 = exit trigger (within tier2 distance of a short strike, or a short |delta| at or above the limit)."""
    if dte > 1 or not shorts or not spot:
        return 0, ""
    g = (cfg or load_config())["gamma_guard"]
    dist = min(abs(spot - float(s["strike"])) / spot * 100.0 for s in shorts)
    worst_delta = max((abs(float(s["delta"])) for s in shorts if s.get("delta") is not None), default=0.0)
    if dist <= g["tier2_spot_pct"] or worst_delta >= g["tier2_short_delta"]:
        bits = [f"spot {dist:.2f}% from a short strike"] if dist <= g["tier2_spot_pct"] else []
        if worst_delta >= g["tier2_short_delta"]:
            bits.append(f"short |delta| {worst_delta:.2f}")
        return 2, "; ".join(bits)
    if dist <= g["tier1_spot_pct"]:
        return 1, f"spot {dist:.2f}% from a short strike"
    return 0, ""


# ── Square-off ──────────────────────────────────────────────────

def square_off_due(product: str, expires_today: bool, now_min: int, cfg: dict | None = None) -> bool:
    """MIS: closed at the MIS time. NRML: closed at the NRML time, and only if it expires today.
    NRML with 1 or more days left is never closed here."""
    sq = (cfg or load_config())["squareoff"]
    if product == "MIS":
        return now_min >= hhmm_min(sq["mis_time"])
    if product == "NRML" and expires_today:
        return now_min >= hhmm_min(sq["nrml_expiry_day_time"])
    return False


# ── Kill switch ─────────────────────────────────────────────────

def kill_switch_breached(day_pnl: float | None, limit: float | None = None, cfg: dict | None = None) -> bool:
    """True when the day's P&L has lost at least the limit. None (no reading) never triggers."""
    if day_pnl is None:
        return False
    lim = limit if limit is not None else (cfg or load_config())["kill_switch_daily_loss_inr"]
    return lim > 0 and day_pnl <= -abs(lim)


# ── Max-spread guard ────────────────────────────────────────────

def spread_guard(bid: float, ask: float, price: float | None = None, cfg: dict | None = None) -> tuple[bool, str]:
    """(ok, reason). Blocks when the book is not two-sided, when the spread is over pct_of_mid of the mid,
    or, for options under abs_below_price, when the spread is over abs_inr."""
    if not bid or not ask or ask < bid:
        return False, "no two-sided quote"
    mg = (cfg or load_config())["max_spread"]
    mid = (bid + ask) / 2
    spread = ask - bid
    pct = spread / mid * 100.0
    if pct > mg["pct_of_mid"]:
        return False, f"spread {pct:.2f}% of mid is above {mg['pct_of_mid']}%"
    ref = price if price is not None else mid
    if ref < mg["abs_below_price"] and spread > mg["abs_inr"]:
        return False, (f"spread ₹{spread:.2f} is above ₹{mg['abs_inr']:.2f} for an option under "
                       f"₹{mg['abs_below_price']}")
    return True, ""
