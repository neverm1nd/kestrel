"""
Canonical trading-cost model for NSE/BSE options. One module for the live trade journal (core/journal_sync.py),
the option backtester (research/option_backtest.py) and the forward log (scanner/forward_log.py).

Statutory charges (Zerodha F&O, late 2026; check zerodha.com/charges when they change):
  brokerage: the lower of Rs 20 and 0.03% of the order's value, per executed order;
  STT: 0.15% of the sell-side premium, and 0.15% of the intrinsic value of long options exercised at expiry
       (from 1 Apr 2026; 0.1% / 0.125% before);
  exchange transaction charge: 0.03503% (NFO) or 0.0325% (BFO) of the turnover;
  SEBI: Rs 10 per crore; stamp duty: 0.003% of the buy-side value;
  GST: 18% on brokerage, exchange charges and SEBI fee together.

Spread paid (backtest and forward log only; the journal uses the measured fills instead): each order is assumed
to fill half the bid-ask spread away from the reference price, HALF_SPREAD_PCT of the premium, at least a tick.
These are estimates; the forward log measures the real ones.

The backtest applies today's rates to every year. Old years are charged a little more than they really paid,
a conservative choice.
"""
from __future__ import annotations

BROKERAGE_CAP = 20.0        # Rs per executed order
BROKERAGE_PCT = 0.0003      # of the order's value, whichever is lower
STT_SELL = 0.0015
STT_EXERCISE = 0.0015
EXCHANGE_PCT = {"NFO": 0.0003503, "BFO": 0.000325}
SEBI = 10 / 1e7
STAMP_BUY = 0.00003
GST = 0.18

TICK = 0.05
HALF_SPREAD_PCT = {"NIFTY": 0.005, "BANKNIFTY": 0.0075, "FINNIFTY": 0.02, "MIDCPNIFTY": 0.02, "NIFTYNXT50": 0.04}
STOCK_HALF_SPREAD_PCT = 0.02
# Lot sizes used to turn per-unit prices into rupees per lot. They changed several times since 2016.
LOT_SIZE = {"NIFTY": 75, "BANKNIFTY": 35, "FINNIFTY": 65, "MIDCPNIFTY": 140, "NIFTYNXT50": 25}


def brokerage(orders: int, turnover: float) -> float:
    """Brokerage for n executed orders sharing this turnover: each is the lower of Rs 20 and 0.03% of its value."""
    n = max(int(orders), 0)
    if not n:
        return 0.0
    per_order_value = max(turnover, 0.0) / n
    return n * min(BROKERAGE_CAP, BROKERAGE_PCT * per_order_value)


def _parts(buy_value: float, sell_value: float, orders: int, exchange: str, exercised_value: float) -> dict:
    buy_value, sell_value = abs(float(buy_value or 0)), abs(float(sell_value or 0))
    exercised_value = abs(float(exercised_value or 0))
    turnover = buy_value + sell_value
    parts = {
        "brokerage": brokerage(orders, turnover),
        "stt": STT_SELL * sell_value + STT_EXERCISE * exercised_value,
        "exchange": EXCHANGE_PCT.get(exchange, EXCHANGE_PCT["NFO"]) * turnover,
        "sebi": SEBI * turnover,
        "stamp": STAMP_BUY * buy_value,
    }
    parts["gst"] = GST * (parts["brokerage"] + parts["exchange"] + parts["sebi"])
    return parts


def breakdown(buy_value: float, sell_value: float, orders: int, exchange: str = "NFO",
              exercised_value: float = 0.0) -> dict:
    """Each statutory charge in rupees (rounded to paise), and the total. Values are premium x quantity in rupees."""
    parts = _parts(buy_value, sell_value, orders, exchange, exercised_value)
    out = {k: round(v, 2) for k, v in parts.items()}
    out["total"] = round(sum(parts.values()), 2)
    return out


def charges(buy_value: float, sell_value: float, orders: int, exercised_value: float = 0.0,
            exchange: str = "NFO") -> float:
    """Total statutory charges and brokerage in rupees, unrounded (the backtest sums these)."""
    return sum(_parts(buy_value, sell_value, orders, exchange, exercised_value).values())


def estimate(buy_value: float, sell_value: float, n_orders: int, exchange: str = "NFO") -> dict:
    """The breakdown for one contract's day turnover (the journal's name for it)."""
    return breakdown(buy_value, sell_value, n_orders, exchange)


def half_spread(symbol: str, price: float, mult: float = 1.0) -> float:
    pct = HALF_SPREAD_PCT.get(symbol.upper(), STOCK_HALF_SPREAD_PCT)
    return mult * max(TICK, pct * max(price, 0.0))


def round_trip(symbol: str, legs: list[dict], entry: list[float], exit_: list[float], qty: int,
               settled: bool, slip_mult: float = 1.0, exchange: str = "NFO") -> dict:
    """
    Costs in rupees for one trade (backtest and forward log). legs: [{"side": "B"/"S", ...}]; entry and exit_:
    per-leg prices. settled=True means held to expiry and cash-settled: no exit orders, no exit spread, STT on
    the intrinsic value of long legs that finish in the money (exit_ is then the intrinsic value).
    """
    buy = sell = exercised = slip = 0.0
    orders = len(legs)
    for leg, pin, pout in zip(legs, entry, exit_):
        long = leg["side"] == "B"
        if long:
            buy += pin * qty
        else:
            sell += pin * qty
        slip += half_spread(symbol, pin, slip_mult) * qty
        if settled:
            if long and pout > 0:
                exercised += pout * qty
        else:
            orders += 1
            if long:
                sell += pout * qty
            else:
                buy += pout * qty
            slip += half_spread(symbol, pout, slip_mult) * qty
    fees = charges(buy, sell, orders, exercised, exchange)
    return {"charges": round(fees, 2), "spread": round(slip, 2), "total": round(fees + slip, 2)}


def round_trip_fees(legs: list[dict], exchange: str = "NFO") -> float:
    """Statutory charges and brokerage for opening and then closing every leg at its quoted price (rupees).
    legs: [{"transaction_type": "BUY"/"SELL", "quantity": units, "price": per unit}]. A round trip buys each
    leg once and sells it once, so buy value and sell value are both the total premium turnover, with two orders
    per leg."""
    turnover = sum(float(l["price"]) * int(l["quantity"]) for l in legs)
    return breakdown(turnover, turnover, 2 * len(legs), exchange)["total"]
