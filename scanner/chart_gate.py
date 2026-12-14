"""
Chart gate for automated proposals and technical exits. Uses the 5- and 15-minute readings from
scanner/chart_indicators.py.

Entries (scanner/trade_engine.py, suggest):
  DEBIT / DIRECTIONAL (tag DEBIT): 15m and 5m Supertrend both agree with the checklist side, ADX(14) > 22,
      price confirms the trend on VWAP or the ORB breakout, and DTE >= 2.
  DIRECTIONAL CREDIT (tag DIRECTIONAL_CREDIT): trend agrees, IV - RV > 0, and DTE 0-1.
  Chop (any entry): 15m and 5m Supertrend conflict while ADX < 18 and IV percentile < 35. No entry.
  A tag that needs the charts (DEBIT, DIRECTIONAL_CREDIT) is refused when the charts cannot be read.

Exits (scanner/exit_monitor.py), for open directional positions only:
  tech_st15: the 15m Supertrend is against the position.
  tech_vwap5: the last completed 5m candle closed across VWAP against the position.
These alert once per position per day. They auto-exit only when exits.auto_execute_exits is true.
"""
from __future__ import annotations

import logging
from datetime import datetime

from scanner import chart_indicators as ci
from scanner import playbook

logger = logging.getLogger(__name__)

ADX_DEBIT = 22.0          # strictly above
ADX_CHOP = 18.0           # strictly below
IVP_CHOP = 35.0           # strictly below
DEBIT_MIN_DTE = playbook.DEBIT_MIN_DTE
CREDIT_MAX_DTE = 1
DIRECTIONAL_STRATEGIES = ("directional_credit", "debit_spread")
TECH_KEYS = ("tech_st15", "tech_vwap5")


def facts_for(kite, symbol: str, now: datetime) -> dict:
    """Chart snapshot plus the IV percentile from volatility_edge (indexes only). {error} when unreadable."""
    try:
        facts = ci.snapshot(kite, symbol, now)
    except Exception as e:
        logger.warning(f"Chart facts not read for {symbol}: {e}")
        return {"symbol": symbol.upper(), "error": f"Not read: {e}"}
    if facts.get("error"):
        return facts
    try:
        from scanner import volatility_edge
        facts["ivp"] = volatility_edge.vol_edge().get("ivp")
    except Exception as e:
        logger.warning(f"IV percentile not read for {symbol}: {e}")
        facts["ivp"] = None
    return facts


def chop_reason(facts: dict, ivp: float | None = None) -> str | None:
    """The reason to block every new entry in low-IV chop, or None. Needs a chart reading and an IV percentile."""
    if facts.get("error"):
        return None
    ivp = facts.get("ivp") if ivp is None else ivp
    adx = facts.get("adx")
    if facts.get("aligned") or adx is None or ivp is None:
        return None
    if adx < ADX_CHOP and ivp < IVP_CHOP:
        return (f"Chop: 15m and 5m Supertrend conflict with ADX {adx:.1f} under {ADX_CHOP:g} and IV percentile "
                f"{ivp:.0f} under {IVP_CHOP:g}. No new entries.")
    return None


def tag_reason(tag: str | None, facts: dict, side: str) -> str | None:
    """The reason to refuse a DEBIT or DIRECTIONAL_CREDIT entry, or None. side is the checklist side: bull or bear."""
    if tag not in (playbook.DEBIT, playbook.DIRECTIONAL_CREDIT):
        return None
    if facts.get("error"):
        return f"No chart reading ({facts['error']}). {tag} needs the 5- and 15-minute charts."
    bull = side == "bull"
    reasons = []
    want = ci.BULLISH if bull else ci.BEARISH
    if not facts.get("aligned") or facts.get("st15_trend") != want:
        reasons.append("15m and 5m Supertrend are not both " + ("bullish" if bull else "bearish"))
    dte = facts.get("dte")
    if tag == playbook.DEBIT:
        adx = facts.get("adx")
        if adx is None or adx <= ADX_DEBIT:
            reasons.append(f"ADX {'n/a' if adx is None else f'{adx:.1f}'} not above {ADX_DEBIT:g}")
        ltp, vwap = facts.get("ltp"), facts.get("vwap")
        vwap_ok = ltp is not None and vwap is not None and ((ltp > vwap) if bull else (ltp < vwap))
        orb_ok = facts.get("orb_status") == ("BREAKOUT_UP" if bull else "BREAKDOWN")
        if not (vwap_ok or orb_ok):
            reasons.append("price does not confirm VWAP or the ORB breakout")
        if dte is None or dte < DEBIT_MIN_DTE:
            reasons.append(f"DTE {'n/a' if dte is None else dte} under {DEBIT_MIN_DTE}")
    else:
        if dte is None or dte > CREDIT_MAX_DTE:
            reasons.append(f"DTE {'n/a' if dte is None else dte} not in 0-{CREDIT_MAX_DTE}")
        iv_rv = facts.get("iv_rv")
        if iv_rv is None or iv_rv <= 0:
            reasons.append("IV - RV is not above 0")
    if reasons:
        return f"{tag} gate: " + "; ".join(reasons)
    return None


def exit_flags(facts: dict, direction: str) -> list[tuple[str, str]]:
    """Technical exit alerts for an open position with this direction (bullish or bearish)."""
    if facts.get("error"):
        return []
    bull = direction == "bullish"
    out = []
    adverse = ci.BEARISH if bull else ci.BULLISH
    if facts.get("st15_trend") == adverse:
        out.append(("tech_st15", f"15m Supertrend is {adverse.lower()}, against the {direction} position"))
    adverse_cross = "DOWN" if bull else "UP"
    if facts.get("cross5") == adverse_cross:
        side = "below" if bull else "above"
        out.append(("tech_vwap5", f"5m candle closed {side} VWAP, against the {direction} position"))
    return out
