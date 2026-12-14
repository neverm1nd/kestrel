"""
Live Market Data Service — Fetches real-time data from Kite Connect.

Provides:
- India VIX (real-time)
- Spot prices (Nifty, BankNifty, Sensex)
- Full option chains with greeks
- Instrument lookup and caching

Replaces manual data input in the pre-market scanner.
"""

from __future__ import annotations
from core.retry import retry_call

import logging
import math
from datetime import datetime, timedelta
from functools import lru_cache

from kiteconnect import KiteConnect

logger = logging.getLogger(__name__)

# NSE instrument tokens for key indices
INSTRUMENT_TOKENS = {
    "NIFTY": "NSE:NIFTY 50",
    "BANKNIFTY": "NSE:NIFTY BANK",
    "SENSEX": "BSE:SENSEX",
    "INDIA_VIX": "NSE:INDIA VIX",
}

# Lot sizes (as of 2024 — update if SEBI changes)
LOT_SIZES = {
    "NIFTY": 25,
    "BANKNIFTY": 15,
    "SENSEX": 10,
    "FINNIFTY": 25,
    "MIDCPNIFTY": 50,
}


class MarketDataService:
    """
    Fetches live market data from Kite Connect.

    Usage:
        from kite.auth import KiteAuth
        auth = KiteAuth()
        # ... authenticate ...

        mds = MarketDataService(auth.get_kite())

        # Get everything for pre-market
        snapshot = mds.get_market_snapshot()

        # Get option chain for strike selection
        chain = mds.get_option_chain("NIFTY", expiry="2024-12-26")
    """

    def __init__(self, kite: KiteConnect) -> None:
        self._kite = kite
        self._instruments: list[dict] | None = None
        self._instruments_loaded_date: str = ""

    # ── Core Data ───────────────────────────────────────────────

    def get_market_snapshot(self) -> dict:
        """
        Get complete market snapshot for pre-market scanner.

        Returns everything the PreMarketScanner needs:
        - VIX, spot prices, change %
        """
        symbols = list(INSTRUMENT_TOKENS.values())
        quotes = retry_call(self._kite.quote, symbols)

        def _extract(key: str) -> dict:
            q = quotes.get(key, {})
            ohlc = q.get("ohlc", {})
            last = q.get("last_price", 0)
            prev_close = ohlc.get("close", last)
            change_pct = ((last - prev_close) / prev_close * 100) if prev_close else 0
            return {
                "last_price": last,
                "change_pct": round(change_pct, 2),
                "open": ohlc.get("open", 0),
                "high": ohlc.get("high", 0),
                "low": ohlc.get("low", 0),
                "close": prev_close,
                "volume": q.get("volume", 0),
            }

        nifty = _extract(INSTRUMENT_TOKENS["NIFTY"])
        banknifty = _extract(INSTRUMENT_TOKENS["BANKNIFTY"])
        vix = _extract(INSTRUMENT_TOKENS["INDIA_VIX"])

        return {
            "timestamp": datetime.now().isoformat(),
            "india_vix": vix["last_price"],
            "nifty_spot": nifty["last_price"],
            "nifty_change_pct": nifty["change_pct"],
            "nifty_open": nifty["open"],
            "nifty_high": nifty["high"],
            "nifty_low": nifty["low"],
            "banknifty_spot": banknifty["last_price"],
            "banknifty_change_pct": banknifty["change_pct"],
        }

    def get_ltp(self, underlying: str) -> float:
        """Get last traded price for an index."""
        symbol = INSTRUMENT_TOKENS.get(underlying.upper())
        if not symbol:
            raise ValueError(f"Unknown underlying: {underlying}")
        data = self._kite.ltp(symbol)
        return data[symbol]["last_price"]

    # ── Option Chain ────────────────────────────────────────────

    def get_option_chain(
        self,
        underlying: str = "NIFTY",
        expiry: str | None = None,
    ) -> dict:
        """
        Get the full option chain for an underlying.

        Args:
            underlying: NIFTY, BANKNIFTY, etc.
            expiry: Specific expiry date (YYYY-MM-DD). If None, uses nearest weekly.

        Returns:
            {
                "underlying": "NIFTY",
                "spot": 22500.0,
                "expiry": "2024-12-26",
                "lot_size": 25,
                "strikes": {
                    22400: {"CE": {...}, "PE": {...}},
                    22450: {"CE": {...}, "PE": {...}},
                    ...
                }
            }
        """
        instruments = self._get_instruments()
        spot = self.get_ltp(underlying)
        ul = underlying.upper()

        # Filter instruments for this underlying
        exchange = "NFO" if ul != "SENSEX" else "BFO"
        option_instruments = [
            i for i in instruments
            if i["exchange"] == exchange
            and i["name"] == ul
            and i["instrument_type"] in ("CE", "PE")
        ]

        if not option_instruments:
            raise ValueError(f"No options found for {ul} on {exchange}")

        # Get available expiries
        expiries = sorted(set(
            i["expiry"].strftime("%Y-%m-%d")
            for i in option_instruments
            if i.get("expiry")
        ))

        if expiry and expiry in expiries:
            target_expiry = expiry
        else:
            # Use nearest expiry
            today = datetime.now().strftime("%Y-%m-%d")
            future_expiries = [e for e in expiries if e >= today]
            if not future_expiries:
                raise ValueError(f"No future expiries found for {ul}")
            target_expiry = future_expiries[0]

        # Filter for target expiry
        expiry_date = datetime.strptime(target_expiry, "%Y-%m-%d").date()
        chain_instruments = [
            i for i in option_instruments
            if i.get("expiry") and (
                i["expiry"].date() if isinstance(i["expiry"], datetime) else i["expiry"]
            ) == expiry_date
        ]

        if not chain_instruments:
            raise ValueError(f"No options for {ul} expiry {target_expiry}")

        # Fetch quotes for all strikes near spot (±10% range)
        lower = spot * 0.90
        upper = spot * 1.10
        nearby = [
            i for i in chain_instruments
            if lower <= i["strike"] <= upper
        ]

        # Build trading symbols and fetch quotes in batches
        strikes = {}
        batch_size = 50  # Kite API limit per call

        for batch_start in range(0, len(nearby), batch_size):
            batch = nearby[batch_start:batch_start + batch_size]
            symbols = [f"{i['exchange']}:{i['tradingsymbol']}" for i in batch]

            if not symbols:
                continue

            quotes = self._kite.quote(symbols)

            for inst in batch:
                sym = f"{inst['exchange']}:{inst['tradingsymbol']}"
                q = quotes.get(sym, {})
                strike = inst["strike"]
                opt_type = inst["instrument_type"]  # CE or PE

                if strike not in strikes:
                    strikes[strike] = {}

                ohlc = q.get("ohlc", {})
                oi = q.get("oi", 0)
                volume = q.get("volume", 0)
                ltp = q.get("last_price", 0)
                prev_close = ohlc.get("close", 0)

                # Calculate approximate delta using Black-Scholes approximation
                dte = (expiry_date - datetime.now().date()).days
                delta = self._approx_delta(spot, strike, opt_type, dte)

                strikes[strike][opt_type] = {
                    "tradingsymbol": inst["tradingsymbol"],
                    "instrument_token": inst["instrument_token"],
                    "strike": strike,
                    "type": opt_type,
                    "ltp": ltp,
                    "prev_close": prev_close,
                    "oi": oi,
                    "volume": volume,
                    "bid": q.get("depth", {}).get("buy", [{}])[0].get("price", 0),
                    "ask": q.get("depth", {}).get("sell", [{}])[0].get("price", 0),
                    "delta": delta,
                    "lot_size": LOT_SIZES.get(ul, 25),
                }

        return {
            "underlying": ul,
            "spot": spot,
            "expiry": target_expiry,
            "dte": (expiry_date - datetime.now().date()).days,
            "lot_size": LOT_SIZES.get(ul, 25),
            "available_expiries": expiries[:8],
            "strikes": dict(sorted(strikes.items())),
        }

    def get_nearest_expiry(self, underlying: str = "NIFTY") -> str:
        """Get the nearest expiry date for an underlying."""
        instruments = self._get_instruments()
        ul = underlying.upper()
        exchange = "NFO" if ul != "SENSEX" else "BFO"

        expiries = sorted(set(
            i["expiry"].strftime("%Y-%m-%d")
            for i in instruments
            if i["exchange"] == exchange
            and i["name"] == ul
            and i["instrument_type"] in ("CE", "PE")
            and i.get("expiry")
        ))

        today = datetime.now().strftime("%Y-%m-%d")
        future = [e for e in expiries if e >= today]
        return future[0] if future else ""

    # ── Positions & Orders ──────────────────────────────────────

    def get_positions(self) -> dict:
        """Get current positions from Kite."""
        positions = self._kite.positions()
        return {
            "day": positions.get("day", []),
            "net": positions.get("net", []),
        }

    def get_orders(self) -> list[dict]:
        """Get today's orders from Kite."""
        return self._kite.orders()

    def get_margins(self) -> dict:
        """Get account margins."""
        return self._kite.margins()

    # ── Helpers ─────────────────────────────────────────────────

    def _get_instruments(self) -> list[dict]:
        """Load and cache instruments for the day."""
        today = datetime.now().strftime("%Y-%m-%d")
        if self._instruments and self._instruments_loaded_date == today:
            return self._instruments

        logger.info("Loading instruments from Kite (once per day)...")
        # Load NFO (Nifty/BankNifty options) and BFO (Sensex options)
        self._instruments = (
            self._kite.instruments("NFO") +
            self._kite.instruments("BFO")
        )
        self._instruments_loaded_date = today
        logger.info(f"Loaded {len(self._instruments)} instruments")
        return self._instruments

    @staticmethod
    def _approx_delta(
        spot: float,
        strike: float,
        opt_type: str,
        dte: int,
        vix: float = 15.0,
    ) -> float:
        """
        Approximate option delta using simplified Black-Scholes.
        Not exact, but good enough for strike selection filtering.
        """
        if dte <= 0:
            # At expiry
            if opt_type == "CE":
                return 1.0 if spot > strike else 0.0
            else:
                return -1.0 if spot < strike else 0.0

        T = dte / 365.0
        sigma = vix / 100.0
        r = 0.07  # Risk-free rate approx

        try:
            d1 = (math.log(spot / strike) + (r + 0.5 * sigma**2) * T) / (sigma * math.sqrt(T))
            # Approximate N(d1) using logistic function
            delta_ce = 1 / (1 + math.exp(-1.7 * d1))

            if opt_type == "CE":
                return round(delta_ce, 3)
            else:
                return round(delta_ce - 1, 3)  # Put delta is negative
        except (ValueError, ZeroDivisionError):
            return 0.5 if opt_type == "CE" else -0.5

    @staticmethod
    def get_lot_size(underlying: str) -> int:
        """Get lot size for an underlying."""
        return LOT_SIZES.get(underlying.upper(), 25)


def get_candles(kite, token: int, start, end, interval: str) -> list[dict]:
    """Historical OHLCV candles for one instrument. interval is a Kite interval: "5minute", "15minute", ...
    Returns [] when Kite has no data. Retries transient failures; raises if they persist."""
    return retry_call(kite.historical_data, token, start, end, interval) or []
