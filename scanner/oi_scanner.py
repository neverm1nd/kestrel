"""
Open Interest Scanner — Scans all F&O stocks for OI buildup signals.

Classifies each stock into:
- LONG_BUILDUP:   OI ↑ + Price ↑  → Strong bullish (new longs entering)
- SHORT_BUILDUP:  OI ↑ + Price ↓  → Strong bearish (new shorts entering)
- SHORT_COVERING: OI ↓ + Price ↑  → Weak bullish (shorts exiting)
- LONG_UNWINDING: OI ↓ + Price ↓  → Weak bearish (longs exiting)

Runs every hour from 10:15 to 15:30 IST, stores snapshots for
intraday OI change tracking.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, asdict
from datetime import datetime, time, date
from pathlib import Path
from enum import Enum

logger = logging.getLogger(__name__)

SNAPSHOTS_DIR = Path(__file__).parent.parent / "data" / "oi_snapshots"


class OISignal(str, Enum):
    LONG_BUILDUP = "long_buildup"
    SHORT_BUILDUP = "short_buildup"
    SHORT_COVERING = "short_covering"
    LONG_UNWINDING = "long_unwinding"
    NO_CHANGE = "no_change"


@dataclass
class StockOIData:
    """OI data for a single F&O stock."""
    symbol: str
    tradingsymbol: str           # Futures tradingsymbol
    exchange: str = "NFO"
    lot_size: int = 0
    expiry: str = ""

    # Current data
    ltp: float = 0.0
    prev_close: float = 0.0
    price_change: float = 0.0
    price_change_pct: float = 0.0

    # OI data
    oi: int = 0
    prev_oi: int = 0             # Previous day OI (from first scan or historical)
    oi_change: int = 0
    oi_change_pct: float = 0.0

    # Volume
    volume: int = 0

    # Classification
    signal: str = "no_change"
    signal_strength: float = 0.0  # Combined score of OI change % + price change %

    # Timestamps
    timestamp: str = ""


class OIScanner:
    """
    Scans all F&O stock futures for OI buildup signals.

    Usage:
        scanner = OIScanner(kite)
        results = scanner.scan()   # Full scan
        longs = scanner.get_long_buildup()
        shorts = scanner.get_short_buildup()
    """

    def __init__(self, kite) -> None:
        self._kite = kite
        self._instruments: list[dict] = []
        self._instruments_date: str = ""
        self._last_scan: list[StockOIData] = []
        self._scan_history: list[dict] = []  # Hourly snapshots for today
        self._running = False
        SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)

    # ── Core Scan ──────────────────────────────────────────────

    def scan(self) -> list[StockOIData]:
        """
        Run a full OI scan on all F&O stock futures.

        Returns list of StockOIData sorted by signal strength.
        """
        futures = self._get_stock_futures()
        if not futures:
            logger.warning("No stock futures found")
            return []

        logger.info(f"Scanning {len(futures)} stock futures for OI changes...")
        results = []

        # Fetch quotes in batches of 50 (Kite API limit)
        batch_size = 50
        all_quotes = {}

        for i in range(0, len(futures), batch_size):
            batch = futures[i:i + batch_size]
            symbols = [f"{inst['exchange']}:{inst['tradingsymbol']}" for inst in batch]
            try:
                quotes = self._kite.quote(symbols)
                all_quotes.update(quotes)
            except Exception as e:
                logger.error(f"Quote batch {i // batch_size} failed: {e}")
                continue

        now = datetime.now()
        # Load previous day's OI if available
        prev_oi_map = self._load_previous_day_oi()

        for inst in futures:
            sym_key = f"{inst['exchange']}:{inst['tradingsymbol']}"
            quote = all_quotes.get(sym_key, {})

            if not quote:
                continue

            ltp = quote.get("last_price", 0)
            ohlc = quote.get("ohlc", {})
            prev_close = ohlc.get("close", ltp)
            oi = quote.get("oi", 0)
            volume = quote.get("volume", 0)

            if not ltp or not oi:
                continue

            # Price change
            price_change = ltp - prev_close
            price_change_pct = (price_change / prev_close * 100) if prev_close else 0

            # OI change — compare with previous day or first scan of the day
            stock_name = inst.get("name", inst["tradingsymbol"])
            prev_oi = prev_oi_map.get(stock_name, 0)

            if prev_oi > 0:
                oi_change = oi - prev_oi
                oi_change_pct = (oi_change / prev_oi * 100) if prev_oi else 0
            else:
                # No previous data — use 0 for first scan
                oi_change = 0
                oi_change_pct = 0

            # Classify signal
            signal = self._classify(price_change_pct, oi_change_pct)

            # Signal strength: geometric mean of abs changes
            strength = (abs(oi_change_pct) + abs(price_change_pct)) / 2

            data = StockOIData(
                symbol=stock_name,
                tradingsymbol=inst["tradingsymbol"],
                exchange=inst.get("exchange", "NFO"),
                lot_size=inst.get("lot_size", 0),
                expiry=inst.get("expiry", "").strftime("%Y-%m-%d") if inst.get("expiry") else "",
                ltp=round(ltp, 2),
                prev_close=round(prev_close, 2),
                price_change=round(price_change, 2),
                price_change_pct=round(price_change_pct, 2),
                oi=oi,
                prev_oi=prev_oi,
                oi_change=oi_change,
                oi_change_pct=round(oi_change_pct, 2),
                volume=volume,
                signal=signal.value,
                signal_strength=round(strength, 2),
                timestamp=now.isoformat(),
            )
            results.append(data)

        # Sort by signal strength descending
        results.sort(key=lambda x: x.signal_strength, reverse=True)
        self._last_scan = results

        # Save snapshot
        self._save_snapshot(results)

        logger.info(
            f"OI Scan complete: {len(results)} stocks. "
            f"Long Buildup: {sum(1 for r in results if r.signal == 'long_buildup')}, "
            f"Short Buildup: {sum(1 for r in results if r.signal == 'short_buildup')}"
        )

        return results

    def get_last_scan(self) -> list[dict]:
        """Get last scan results as dicts."""
        return [asdict(r) for r in self._last_scan]

    def get_long_buildup(self, min_strength: float = 1.0) -> list[dict]:
        """Get stocks with long buildup signal, sorted by strength."""
        return [
            asdict(r) for r in self._last_scan
            if r.signal == OISignal.LONG_BUILDUP.value
            and r.signal_strength >= min_strength
        ]

    def get_short_buildup(self, min_strength: float = 1.0) -> list[dict]:
        """Get stocks with short buildup signal, sorted by strength."""
        return [
            asdict(r) for r in self._last_scan
            if r.signal == OISignal.SHORT_BUILDUP.value
            and r.signal_strength >= min_strength
        ]

    def get_short_covering(self) -> list[dict]:
        return [
            asdict(r) for r in self._last_scan
            if r.signal == OISignal.SHORT_COVERING.value
        ]

    def get_long_unwinding(self) -> list[dict]:
        return [
            asdict(r) for r in self._last_scan
            if r.signal == OISignal.LONG_UNWINDING.value
        ]

    def get_summary(self) -> dict:
        """Get scan summary counts."""
        if not self._last_scan:
            return {"scanned": 0, "timestamp": None}

        counts = {}
        for r in self._last_scan:
            counts[r.signal] = counts.get(r.signal, 0) + 1

        return {
            "scanned": len(self._last_scan),
            "timestamp": self._last_scan[0].timestamp if self._last_scan else None,
            "long_buildup": counts.get("long_buildup", 0),
            "short_buildup": counts.get("short_buildup", 0),
            "short_covering": counts.get("short_covering", 0),
            "long_unwinding": counts.get("long_unwinding", 0),
            "no_change": counts.get("no_change", 0),
            "snapshots_today": len(self._scan_history),
        }

    def get_scan_history(self) -> list[dict]:
        """Get all hourly snapshots for today."""
        return self._scan_history

    # ── Background Scanner ─────────────────────────────────────

    async def start_hourly(self, first_scan_time: tuple = (10, 15)) -> None:
        """
        Start hourly scanning from 10:15 to 15:30 IST.
        First scan at 10:15 (45 min after open to let OI settle).
        """
        self._running = True
        logger.info("OI Scanner started — will scan every hour from 10:15 to 15:30")

        while self._running:
            now = datetime.now()
            current_time = now.time()
            is_weekday = now.weekday() < 5

            scan_start = time(first_scan_time[0], first_scan_time[1])
            scan_end = time(15, 30)

            if is_weekday and scan_start <= current_time <= scan_end:
                try:
                    self.scan()
                    consoleLog = (
                        f"Hourly OI scan complete at {now.strftime('%H:%M')} — "
                        f"{len(self._last_scan)} stocks scanned"
                    )
                    logger.info(consoleLog)
                except Exception as e:
                    logger.error(f"Hourly scan failed: {e}")

                # Wait ~1 hour (3600 seconds)
                await asyncio.sleep(3600)
            else:
                # Outside scan hours — check every 5 minutes
                await asyncio.sleep(300)

    def stop_hourly(self) -> None:
        """Stop the hourly scanner."""
        self._running = False
        logger.info("OI Scanner stopped")

    @property
    def is_running(self) -> bool:
        return self._running

    # ── Helpers ─────────────────────────────────────────────────

    @staticmethod
    def _classify(price_change_pct: float, oi_change_pct: float) -> OISignal:
        """Classify OI signal based on price and OI changes."""
        # Need meaningful changes to classify
        if abs(oi_change_pct) < 0.5 and abs(price_change_pct) < 0.3:
            return OISignal.NO_CHANGE

        if oi_change_pct > 0:
            if price_change_pct > 0:
                return OISignal.LONG_BUILDUP
            else:
                return OISignal.SHORT_BUILDUP
        else:
            if price_change_pct > 0:
                return OISignal.SHORT_COVERING
            else:
                return OISignal.LONG_UNWINDING

    def _get_stock_futures(self) -> list[dict]:
        """Get current-month stock futures (not index futures)."""
        today = datetime.now().strftime("%Y-%m-%d")

        if self._instruments and self._instruments_date == today:
            return self._instruments

        logger.info("Loading NFO instruments for OI scanner...")
        all_instruments = self._kite.instruments("NFO")

        # Filter: stock futures, current month (nearest expiry per stock)
        # Exclude index futures (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX)
        index_names = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTY BANK",
                       "NIFTY 50", "NIFTY FIN SERVICE", "NIFTY MID SELECT"}

        futures = [
            i for i in all_instruments
            if i.get("instrument_type") == "FUT"
            and i.get("name", "") not in index_names
            and i.get("segment") == "NFO-FUT"
            and i.get("expiry")
            and i["expiry"].strftime("%Y-%m-%d") >= today
        ]

        # Keep only the nearest expiry for each stock
        nearest = {}
        for f in futures:
            name = f["name"]
            expiry = f["expiry"]
            if name not in nearest or expiry < nearest[name]["expiry"]:
                nearest[name] = f

        self._instruments = list(nearest.values())
        self._instruments_date = today
        logger.info(f"Found {len(self._instruments)} F&O stock futures")
        return self._instruments

    def _load_previous_day_oi(self) -> dict[str, int]:
        """Load previous day's closing OI from saved snapshot."""
        today = date.today()
        # Look for yesterday's last snapshot (or most recent trading day)
        for days_back in range(1, 5):
            prev_date = today.replace(day=today.day - days_back) if today.day > days_back else today
            try:
                from datetime import timedelta
                prev_date = today - timedelta(days=days_back)
                snapshot_file = SNAPSHOTS_DIR / f"oi_{prev_date.strftime('%Y%m%d')}_last.json"
                if snapshot_file.exists():
                    data = json.loads(snapshot_file.read_text(encoding="utf-8"))
                    return {item["symbol"]: item["oi"] for item in data}
            except Exception:
                continue

        # Also check if we have today's first scan as baseline
        today_first = SNAPSHOTS_DIR / f"oi_{today.strftime('%Y%m%d')}_first.json"
        if today_first.exists():
            try:
                data = json.loads(today_first.read_text(encoding="utf-8"))
                return {item["symbol"]: item["oi"] for item in data}
            except Exception:
                pass

        return {}

    def _save_snapshot(self, results: list[StockOIData]) -> None:
        """Save scan snapshot for historical comparison."""
        if not results:
            return

        today = date.today().strftime("%Y%m%d")
        now = datetime.now()
        time_tag = now.strftime("%H%M")

        # Save timestamped snapshot
        data = [asdict(r) for r in results]
        snapshot_file = SNAPSHOTS_DIR / f"oi_{today}_{time_tag}.json"
        snapshot_file.write_text(json.dumps(data, indent=1), encoding="utf-8")

        # Save as "last" (for next day's comparison)
        last_file = SNAPSHOTS_DIR / f"oi_{today}_last.json"
        last_file.write_text(json.dumps(data, indent=1), encoding="utf-8")

        # Save as "first" if no first exists yet
        first_file = SNAPSHOTS_DIR / f"oi_{today}_first.json"
        if not first_file.exists():
            first_file.write_text(json.dumps(data, indent=1), encoding="utf-8")

        # Update scan history for dashboard
        self._scan_history.append({
            "time": now.strftime("%H:%M"),
            "timestamp": now.isoformat(),
            "total": len(results),
            "long_buildup": sum(1 for r in results if r.signal == "long_buildup"),
            "short_buildup": sum(1 for r in results if r.signal == "short_buildup"),
            "short_covering": sum(1 for r in results if r.signal == "short_covering"),
            "long_unwinding": sum(1 for r in results if r.signal == "long_unwinding"),
        })

        logger.info(f"Snapshot saved: {snapshot_file.name}")

    # ── Backtest ────────────────────────────────────────────────

    def spike_scan(self, start_date: str, end_date: str,
                   min_oi_chg_pct: float = 2.0, spike_multiple: float = 3.0,
                   top_n: int = 50) -> dict:
        """
        Find sudden OI spikes on 30-minute bars between start_date and end_date.

        A bar is a spike when OI rises by at least
            max(min_oi_chg_pct, spike_multiple * median absolute bar-to-bar OI move of that stock)
        Bar-to-bar moves are measured within each trading day, so overnight gaps are ignored.
        Returns statistics per 30-minute time slot, spikes per day and the strongest spikes.
        """
        import statistics
        import time as _time
        from datetime import timedelta

        start = datetime.strptime(start_date, "%Y-%m-%d").date()
        end = datetime.strptime(end_date, "%Y-%m-%d").date()
        if end < start:
            return {"error": "end_date is before start_date"}

        futures = self._get_stock_futures()
        if not futures:
            return {"error": "No stock futures found"}

        logger.info(f"OI spike scan {start_date} to {end_date} over {len(futures)} stocks")

        slots: dict[str, dict] = {}
        spikes: list[dict] = []
        days_seen: set[str] = set()
        daily: dict[str, int] = {}
        stocks_scanned = 0
        bars_total = 0
        errors = 0

        for inst in futures:
            try:
                candles = self._kite.historical_data(
                    instrument_token=inst["instrument_token"],
                    from_date=start,
                    to_date=end + timedelta(days=1),
                    interval="30minute",
                    oi=True,
                )
                _time.sleep(0.35)  # stay under Kite's historical-data rate limit
            except Exception as e:
                errors += 1
                if errors <= 3:
                    logger.warning(f"Spike scan error for {inst.get('name', '?')}: {e}")
                continue

            if not candles:
                continue
            stocks_scanned += 1
            symbol = inst.get("name", inst["tradingsymbol"])

            by_day: dict = {}
            for c in candles:
                by_day.setdefault(c["date"].date(), []).append(c)

            changes = []
            for day, bars in by_day.items():
                days_seen.add(day.isoformat())
                bars.sort(key=lambda c: c["date"])
                for prev, cur in zip(bars, bars[1:]):
                    p_oi = prev.get("oi") or 0
                    c_oi = cur.get("oi") or 0
                    if not p_oi or not c_oi or not prev["close"]:
                        continue
                    oi_chg = (c_oi - p_oi) / p_oi * 100
                    px_chg = (cur["close"] - prev["close"]) / prev["close"] * 100
                    changes.append((day, cur, oi_chg, px_chg))

            if not changes:
                continue

            median_abs = statistics.median(abs(ch[2]) for ch in changes)
            cutoff = max(min_oi_chg_pct, spike_multiple * median_abs)

            for day, cur, oi_chg, px_chg in changes:
                slot = cur["date"].strftime("%H:%M")
                bars_total += 1
                s = slots.setdefault(slot, {"bars": 0, "spikes": 0, "up": 0, "down": 0,
                                            "oi_sum": 0.0, "px_sum": 0.0})
                s["bars"] += 1
                if oi_chg < cutoff:
                    continue

                direction = "up" if px_chg >= 0 else "down"
                s["spikes"] += 1
                s[direction] += 1
                s["oi_sum"] += oi_chg
                s["px_sum"] += px_chg
                daily[day.isoformat()] = daily.get(day.isoformat(), 0) + 1
                spikes.append({
                    "symbol": symbol,
                    "date": day.isoformat(),
                    "time": slot,
                    "oi_chg_pct": round(oi_chg, 2),
                    "price_chg_pct": round(px_chg, 2),
                    "oi": cur.get("oi"),
                    "close": round(cur["close"], 2),
                    "signal": self._classify(px_chg, oi_chg).value,
                })

        slot_rows = []
        for t in sorted(slots):
            s = slots[t]
            n = s["spikes"]
            slot_rows.append({
                "time": t,
                "bars": s["bars"],
                "spikes": n,
                "spike_rate_pct": round(n / s["bars"] * 100, 2) if s["bars"] else 0,
                "up": s["up"],
                "down": s["down"],
                "avg_oi_chg_pct": round(s["oi_sum"] / n, 2) if n else 0,
                "avg_price_chg_pct": round(s["px_sum"] / n, 2) if n else 0,
            })

        spikes.sort(key=lambda x: x["oi_chg_pct"], reverse=True)

        return {
            "type": "spike_scan",
            "start_date": start_date,
            "end_date": end_date,
            "interval": "30minute",
            "stocks_scanned": stocks_scanned,
            "errors": errors,
            "bars_evaluated": bars_total,
            "spike_count": len(spikes),
            "settings": {"min_oi_chg_pct": min_oi_chg_pct, "spike_multiple": spike_multiple},
            "slots": slot_rows,
            "daily": [{"date": d, "spikes": daily.get(d, 0)} for d in sorted(days_seen)],
            "top_spikes": spikes[:top_n],
        }

    def backtest(self, signal_date: str, trade_date: str) -> dict:
        """
        Backtest OI signals.

        signal_date: The day we look at OI changes (e.g. Thursday)
        trade_date:  The day we would have traded (e.g. Friday)

        Uses kite.historical_data() with oi=True for daily candles.
        Compares OI from day before signal_date → signal_date for signals,
        then checks trade_date performance.
        """
        from datetime import timedelta

        sig_date = datetime.strptime(signal_date, "%Y-%m-%d").date()
        trd_date = datetime.strptime(trade_date, "%Y-%m-%d").date()

        # We need data from day before signal_date through trade_date
        lookback_start = sig_date - timedelta(days=5)  # Extra buffer for weekends

        futures = self._get_stock_futures()
        if not futures:
            return {"error": "No stock futures found"}

        logger.info(f"Backtesting: signals from {signal_date}, traded on {trade_date}")
        logger.info(f"Scanning {len(futures)} stocks...")

        results = []
        errors = 0

        for inst in futures:
            try:
                token = inst["instrument_token"]
                symbol = inst.get("name", inst["tradingsymbol"])

                # Fetch daily candles with OI
                candles = self._kite.historical_data(
                    instrument_token=token,
                    from_date=lookback_start,
                    to_date=trd_date + timedelta(days=1),
                    interval="day",
                    oi=True,
                )

                if not candles or len(candles) < 2:
                    continue

                # Build date→candle map
                by_date = {}
                for c in candles:
                    d = c["date"].date() if hasattr(c["date"], "date") else c["date"]
                    by_date[d] = c

                # Find signal_date and the trading day before it
                if sig_date not in by_date:
                    continue

                sig_candle = by_date[sig_date]

                # Find previous trading day (the day before signal_date in the data)
                prev_dates = sorted([d for d in by_date if d < sig_date])
                if not prev_dates:
                    continue
                prev_date = prev_dates[-1]
                prev_candle = by_date[prev_date]

                # OI and price changes on signal day
                sig_oi = sig_candle.get("oi", 0) or 0
                prev_oi = prev_candle.get("oi", 0) or 0
                sig_close = sig_candle["close"]
                prev_close = prev_candle["close"]

                if not sig_oi or not prev_oi or not sig_close or not prev_close:
                    continue

                oi_change_pct = ((sig_oi - prev_oi) / prev_oi) * 100
                price_change_pct = ((sig_close - prev_close) / prev_close) * 100

                signal = self._classify(price_change_pct, oi_change_pct)
                strength = (abs(oi_change_pct) + abs(price_change_pct)) / 2

                # Trade day performance
                trd_candle = by_date.get(trd_date)
                if not trd_candle:
                    continue

                trd_open = trd_candle["open"]
                trd_close = trd_candle["close"]
                trd_high = trd_candle["high"]
                trd_low = trd_candle["low"]

                # Long buildup / Short covering → go long (buy open, sell close)
                # Short buildup / Long unwinding → go short (sell open, buy close)
                if signal in (OISignal.LONG_BUILDUP, OISignal.SHORT_COVERING):
                    trade_pnl_pct = ((trd_close - trd_open) / trd_open) * 100
                    max_favorable = ((trd_high - trd_open) / trd_open) * 100
                    max_adverse = ((trd_open - trd_low) / trd_open) * 100
                else:  # SHORT_BUILDUP or LONG_UNWINDING
                    trade_pnl_pct = ((trd_open - trd_close) / trd_open) * 100
                    max_favorable = ((trd_open - trd_low) / trd_open) * 100
                    max_adverse = ((trd_high - trd_open) / trd_open) * 100

                results.append({
                    "symbol": symbol,
                    "tradingsymbol": inst["tradingsymbol"],
                    "lot_size": inst.get("lot_size", 0),
                    "signal": signal.value,
                    "signal_strength": round(strength, 2),
                    # Signal day data
                    "signal_date": signal_date,
                    "sig_close": round(sig_close, 2),
                    "sig_price_chg_pct": round(price_change_pct, 2),
                    "sig_oi": sig_oi,
                    "sig_prev_oi": prev_oi,
                    "sig_oi_chg_pct": round(oi_change_pct, 2),
                    # Trade day data
                    "trade_date": trade_date,
                    "trd_open": round(trd_open, 2),
                    "trd_close": round(trd_close, 2),
                    "trd_high": round(trd_high, 2),
                    "trd_low": round(trd_low, 2),
                    "trade_pnl_pct": round(trade_pnl_pct, 2),
                    "max_favorable_pct": round(max_favorable, 2),
                    "max_adverse_pct": round(max_adverse, 2),
                    "winner": trade_pnl_pct > 0,
                })

            except Exception as e:
                errors += 1
                if errors <= 3:
                    logger.warning(f"Backtest error for {inst.get('name', '?')}: {e}")
                continue

        # Sort by signal strength
        results.sort(key=lambda x: x["signal_strength"], reverse=True)

        # Build summary
        longs = [r for r in results if r["signal"] == "long_buildup"]
        shorts = [r for r in results if r["signal"] == "short_buildup"]
        covers = [r for r in results if r["signal"] == "short_covering"]
        unwinds = [r for r in results if r["signal"] == "long_unwinding"]

        def _stats(group):
            if not group:
                return {"count": 0, "winners": 0, "losers": 0, "win_rate": 0, "avg_pnl_pct": 0, "best": 0, "worst": 0}
            winners = sum(1 for r in group if r["winner"])
            avg = sum(r["trade_pnl_pct"] for r in group) / len(group)
            return {
                "count": len(group),
                "winners": winners,
                "losers": len(group) - winners,
                "win_rate": round(winners / len(group) * 100, 1),
                "avg_pnl_pct": round(avg, 2),
                "best": max(r["trade_pnl_pct"] for r in group),
                "worst": min(r["trade_pnl_pct"] for r in group),
            }

        summary = {
            "signal_date": signal_date,
            "trade_date": trade_date,
            "total_stocks": len(results),
            "errors": errors,
            "long_buildup": _stats(longs),
            "short_buildup": _stats(shorts),
            "short_covering": _stats(covers),
            "long_unwinding": _stats(unwinds),
        }

        return {
            "summary": summary,
            "long_buildup": sorted(longs, key=lambda x: x["trade_pnl_pct"], reverse=True),
            "short_buildup": sorted(shorts, key=lambda x: x["trade_pnl_pct"], reverse=True),
            "short_covering": sorted(covers, key=lambda x: x["trade_pnl_pct"], reverse=True),
            "long_unwinding": sorted(unwinds, key=lambda x: x["trade_pnl_pct"], reverse=True),
        }
