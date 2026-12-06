"""
Round-trip trading costs for NSE options: Zerodha charges plus an estimate of the bid-ask spread paid.
Used by the option backtester and the forward log, so their P&L is after costs.

Charges (Zerodha, late 2026; check zerodha.com/charges if they change):
  brokerage ₹20 per executed order; STT 0.15% of premium on sells and 0.15% of the intrinsic value of
  long options exercised at expiry (both since 1 Apr 2026, Budget 2026-27; 0.1% / 0.125% from Oct 2024); NSE transaction charge 0.03503% of premium;
  SEBI ₹10 per crore; stamp duty 0.003% of premium on buys; GST 18% on brokerage + exchange + SEBI.
The backtest applies today's rates to every year. STT was lower before Apr 2026 (and again before Oct 2024), so old years
are charged a little more than they really paid: a conservative choice.

Spread paid: daily bhavcopy data has no bid/ask, so each order is assumed to fill half the spread away
from the close: HALF_SPREAD_PCT of the premium, at least one tick. NIFTY and BANKNIFTY options are tight;
the smaller indices and stocks are much wider. These are estimates; the forward log measures real ones.
"""
from __future__ import annotations

BROKERAGE_PER_ORDER = 20.0
STT_SELL = 0.0015      # 0.15% of premium on sells from 1 Apr 2026 (Budget 2026-27; was 0.1% from Oct 2024)
STT_EXERCISE = 0.0015  # 0.15% on exercised ITM options from 1 Apr 2026 (was 0.125%)
EXCHANGE_TXN = 0.0003503
SEBI = 10 / 1e7
STAMP_BUY = 0.00003
GST = 0.18

TICK = 0.05
HALF_SPREAD_PCT = {"NIFTY": 0.005, "BANKNIFTY": 0.0075, "FINNIFTY": 0.02, "MIDCPNIFTY": 0.02, "NIFTYNXT50": 0.04}
STOCK_HALF_SPREAD_PCT = 0.02

# Lot sizes used to turn per-unit prices into rupees per lot (brokerage is per order, so it weighs more on
# small lots). Current sizes; they changed several times since 2016, which shifts results only slightly.
LOT_SIZE = {"NIFTY": 75, "BANKNIFTY": 35, "FINNIFTY": 65, "MIDCPNIFTY": 140, "NIFTYNXT50": 25}


def charges(buy_value: float, sell_value: float, orders: int, exercised_value: float = 0.0) -> float:
    """Rupees of statutory charges and brokerage. Values are premium x quantity in rupees."""
    brokerage = BROKERAGE_PER_ORDER * orders
    turnover = buy_value + sell_value
    txn = EXCHANGE_TXN * turnover
    sebi = SEBI * turnover
    return (brokerage + STT_SELL * sell_value + STT_EXERCISE * exercised_value + txn + sebi
            + STAMP_BUY * buy_value + GST * (brokerage + txn + sebi))


def half_spread(symbol: str, price: float, mult: float = 1.0) -> float:
    pct = HALF_SPREAD_PCT.get(symbol.upper(), STOCK_HALF_SPREAD_PCT)
    return mult * max(TICK, pct * max(price, 0.0))


def round_trip(symbol: str, legs: list[dict], entry: list[float], exit_: list[float], qty: int,
               settled: bool, slip_mult: float = 1.0) -> dict:
    """
    Costs in rupees for one trade. legs: [{"side": "B"/"S", ...}]; entry and exit_: per-leg prices.
    settled=True means held to expiry and cash-settled: no exit orders, no exit spread, STT on the
    intrinsic value of long legs that finish in the money (exit_ is then the intrinsic value).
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
    fees = charges(buy, sell, orders, exercised)
    return {"charges": round(fees, 2), "spread": round(slip, 2), "total": round(fees + slip, 2)}
