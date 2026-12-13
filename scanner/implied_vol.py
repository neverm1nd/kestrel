"""Black-Scholes price, vega and implied volatility. Pure maths, no market data.

Used to get an index's own IV from its ATM option price. Rates are simple: r is the risk-free rate, and
for index options the dividend yield is taken as 0.
"""
import math


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(S: float, K: float, T: float, sigma: float, r: float = 0.065, call: bool = True) -> float:
    if T <= 0 or sigma <= 0:
        return max(0.0, (S - K) if call else (K - S))
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    if call:
        return S * _norm_cdf(d1) - K * math.exp(-r * T) * _norm_cdf(d2)
    return K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)


def implied_vol(price: float, S: float, K: float, T: float, r: float = 0.065, call: bool = True,
                lo: float = 0.01, hi: float = 3.0, tol: float = 1e-6) -> float | None:
    """Annualised IV as a fraction (0.15 = 15%). None if the price is outside the no-arbitrage bounds."""
    if price <= 0 or T <= 0 or S <= 0 or K <= 0:
        return None
    intrinsic = max(0.0, (S - K) if call else (K - S))
    if price < intrinsic - 1e-9 or price >= S:
        return None
    f_lo = bs_price(S, K, T, lo, r, call) - price
    f_hi = bs_price(S, K, T, hi, r, call) - price
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        f_mid = bs_price(S, K, T, mid, r, call) - price
        if abs(f_mid) < tol:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return 0.5 * (lo + hi)
