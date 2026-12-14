"""
Expiry date and days-to-expiry (DTE) for an open option position.

The instrument table from Kite (options_chain._instruments, cached per IST day) gives each contract's exact
expiry. The symbol is parsed only when that table is unavailable or does not list the contract:

  weekly   NIFTY26D1525000CE   YY, month code (1-9, O=Oct, N=Nov, D=Dec), DD. Exact.
  monthly  NIFTY26DEC25000CE   YY, month name. The day is not in the symbol, so the earlier of the last
                               Tuesday and last Thursday is used. That is the safe direction: a position
                               is only ever treated as expiring sooner, so it is closed sooner, not held.
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta

logger = logging.getLogger(__name__)

_WEEKLY = re.compile(r"^([A-Z&]+)(\d{2})([1-9OND])(\d{2})(\d+)(CE|PE)$")
_MONTHLY = re.compile(r"^([A-Z&]+)(\d{2})(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)(\d+)(CE|PE)$")
_MONTH_CODE = {str(i): i for i in range(1, 10)} | {"O": 10, "N": 11, "D": 12}
_MONTH_NAME = {n: i for i, n in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], start=1)}

_map_cache: dict = {"day": None, "map": None}


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Last date in the month with this weekday (Mon=0 ... Sun=6)."""
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    d = nxt - timedelta(days=1)
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    return d


def expiry_from_symbol(symbol: str) -> date | None:
    """The expiry encoded in a Zerodha option symbol, or None if the symbol is not in a known format."""
    sym = str(symbol or "").upper()
    m = _WEEKLY.match(sym)
    if m:
        _, yy, mc, dd, _, _ = m.groups()
        try:
            return date(2000 + int(yy), _MONTH_CODE[mc], int(dd))
        except ValueError:
            return None
    m = _MONTHLY.match(sym)
    if m:
        _, yy, mon, _, _ = m.groups()
        year, month = 2000 + int(yy), _MONTH_NAME[mon]
        # Tuesday = 1, Thursday = 3. The earlier one is the conservative guess.
        return min(_last_weekday(year, month, 1), _last_weekday(year, month, 3))
    return None


def _instrument_expiries(kite) -> dict[str, date]:
    """tradingsymbol -> expiry from the cached NFO/BFO instrument table. Raises if the table is unavailable."""
    from datetime import datetime
    from scanner import options_chain as oc
    today = oc.today_ist()
    if _map_cache["day"] == today and _map_cache["map"] is not None:
        return _map_cache["map"]
    rows = oc._instruments(kite)
    if not rows:
        raise RuntimeError("instrument table is empty")
    out = {}
    for r in rows:
        exp = r.get("expiry")
        if isinstance(exp, datetime):
            exp = exp.date()
        if isinstance(exp, date) and r.get("tradingsymbol"):
            out[r["tradingsymbol"]] = exp
    _map_cache.update(day=today, map=out)
    return out


def get_position_expiry(position: dict, kite=None) -> date | None:
    """Expiry of an open position: the instrument table first, the symbol only if that is unavailable."""
    sym = position.get("tradingsymbol", "")
    if kite is not None:
        try:
            exp = _instrument_expiries(kite).get(sym)
            if exp is not None:
                return exp
        except Exception as e:
            logger.warning(f"Instrument table unavailable for expiry of {sym}, parsing the symbol: {e}")
    return expiry_from_symbol(sym)


def get_position_dte(position: dict, today: date | None = None, kite=None) -> int | None:
    """Days to expiry: 0 on expiry day, 1 the day before. None when the expiry cannot be determined."""
    from scanner.options_chain import today_ist
    today = today or today_ist()
    exp = get_position_expiry(position, kite)
    if exp is None:
        return None
    return (exp - today).days
