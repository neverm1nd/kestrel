"""
Position Monitor — Watches open positions and triggers exits.

Runs as a background task while the market is open.
Checks every N seconds for:
1. Stop-loss hit → exit immediately (MARKET order)
2. Profit target hit → exit (LIMIT order)
3. Time-based exit → close before expiry
4. Drawdown circuit breaker → close all positions

All exits log to the journal with the exit reason.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time
from dataclasses import dataclass

from kiteconnect import KiteConnect

logger = logging.getLogger(__name__)

# Market hours (IST)
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)
PRE_CLOSE_EXIT = time(15, 15)  # Exit 15 min before close for safety


@dataclass
class MonitoredPosition:
    """A position being tracked for exit conditions."""
    journal_trade_id: str
    tradingsymbol: str
    exchange: str = "NFO"
    quantity: int = 0          # +ve = long, -ve = short
    entry_price: float = 0.0
    stop_loss: float = 0.0     # Price at which to exit (SL)
    target: float = 0.0        # Price at which to book profit
    expiry: str = ""           # Exit before this date
    strategy: str = ""
    underlying: str = ""


class PositionMonitor:
    """
    Background monitor for open positions.

    Usage:
        monitor = PositionMonitor(kite, order_manager, journal, risk_manager)

        # Add positions to watch
        monitor.add_position(MonitoredPosition(...))

        # Start monitoring (runs in asyncio loop)
        await monitor.start(interval_seconds=10)

        # Stop
        monitor.stop()
    """

    def __init__(self, kite: KiteConnect, order_manager, journal, risk_manager) -> None:
        self._kite = kite
        self._orders = order_manager
        self._journal = journal
        self._risk = risk_manager
        self._positions: dict[str, MonitoredPosition] = {}
        self._running = False
        self._check_interval = 10  # seconds

    def add_position(self, pos: MonitoredPosition) -> None:
        """Add a position to monitor."""
        self._positions[pos.tradingsymbol] = pos
        logger.info(
            f"Monitoring {pos.tradingsymbol}: "
            f"SL={pos.stop_loss}, Target={pos.target}"
        )

    def remove_position(self, tradingsymbol: str) -> None:
        """Stop monitoring a position."""
        self._positions.pop(tradingsymbol, None)
        logger.info(f"Stopped monitoring {tradingsymbol}")

    def get_monitored(self) -> list[dict]:
        """Get all monitored positions."""
        result = []
        for sym, pos in self._positions.items():
            result.append({
                "tradingsymbol": sym,
                "journal_trade_id": pos.journal_trade_id,
                "quantity": pos.quantity,
                "entry_price": pos.entry_price,
                "stop_loss": pos.stop_loss,
                "target": pos.target,
                "strategy": pos.strategy,
                "underlying": pos.underlying,
            })
        return result

    async def start(self, interval: int = 10) -> None:
        """Start the monitoring loop."""
        self._running = True
        self._check_interval = interval
        logger.info(f"Position monitor started (checking every {interval}s)")

        while self._running:
            try:
                if self._is_market_hours():
                    await self._check_all_positions()
                else:
                    logger.debug("Market closed — monitor idle")
            except Exception as e:
                logger.error(f"Monitor error: {e}")

            await asyncio.sleep(self._check_interval)

    def stop(self) -> None:
        """Stop the monitoring loop."""
        self._running = False
        logger.info("Position monitor stopped")

    @property
    def is_running(self) -> bool:
        return self._running

    async def _check_all_positions(self) -> None:
        """Check all monitored positions against exit conditions."""
        if not self._positions:
            return

        # Fetch current prices for all monitored symbols
        symbols = [
            f"{pos.exchange}:{sym}"
            for sym, pos in self._positions.items()
        ]

        try:
            quotes = self._kite.quote(symbols)
        except Exception as e:
            logger.error(f"Failed to fetch quotes: {e}")
            return

        now = datetime.now()
        exits_to_process = []

        for sym, pos in list(self._positions.items()):
            quote_key = f"{pos.exchange}:{sym}"
            quote = quotes.get(quote_key, {})
            ltp = quote.get("last_price", 0)

            if not ltp:
                continue

            exit_reason = None
            exit_price = ltp

            # 1. Stop-loss check (for short positions, SL is when price goes UP)
            if pos.stop_loss > 0:
                if pos.quantity < 0 and ltp >= pos.stop_loss:
                    # Short position — price went up past SL
                    exit_reason = "stop_loss_hit"
                    logger.warning(f"🔴 SL HIT: {sym} at {ltp} (SL was {pos.stop_loss})")
                elif pos.quantity > 0 and ltp <= pos.stop_loss:
                    # Long position — price dropped below SL
                    exit_reason = "stop_loss_hit"
                    logger.warning(f"🔴 SL HIT: {sym} at {ltp} (SL was {pos.stop_loss})")

            # 2. Target check (for short positions, target is when price goes DOWN)
            if pos.target > 0 and not exit_reason:
                if pos.quantity < 0 and ltp <= pos.target:
                    # Short position — price decayed to target
                    exit_reason = "target_hit"
                    logger.info(f"🟢 TARGET: {sym} at {ltp} (target was {pos.target})")
                elif pos.quantity > 0 and ltp >= pos.target:
                    # Long position — price rose to target
                    exit_reason = "target_hit"
                    logger.info(f"🟢 TARGET: {sym} at {ltp} (target was {pos.target})")

            # 3. Time-based exit — close before market close
            if not exit_reason and now.time() >= PRE_CLOSE_EXIT:
                # Only if position is intraday or expiry is today
                today = now.strftime("%Y-%m-%d")
                if pos.expiry == today:
                    exit_reason = "expiry_day_exit"
                    logger.info(f"⏰ EXPIRY EXIT: {sym} (expiry today)")

            # 4. Drawdown circuit breaker
            if not exit_reason:
                risk_state = self._risk.get_risk_state()
                drawdown = risk_state.get("drawdown_pct", 0)
                if drawdown >= 20:
                    exit_reason = "circuit_breaker_20pct"
                    logger.warning(f"🚨 CIRCUIT BREAKER: Drawdown {drawdown}% — closing {sym}")
                elif drawdown >= 15:
                    # Only close if this is a naked/undefined-risk position
                    if pos.strategy in ("short_strangle",):
                        exit_reason = "circuit_breaker_15pct"
                        logger.warning(f"⚠️ CIRCUIT BREAKER 15%: Closing naked {sym}")

            if exit_reason:
                exits_to_process.append((sym, pos, exit_reason, exit_price))

        # Process exits
        for sym, pos, reason, price in exits_to_process:
            await self._execute_exit(sym, pos, reason, price)

    async def _execute_exit(
        self,
        tradingsymbol: str,
        pos: MonitoredPosition,
        reason: str,
        current_price: float,
    ) -> None:
        """Execute an exit order and update journal."""
        # Determine exit order direction (opposite of position)
        exit_type = "BUY" if pos.quantity < 0 else "SELL"
        exit_qty = abs(pos.quantity)

        # Use MARKET for SL/circuit breaker (urgency), LIMIT for target
        order_type = "MARKET" if "stop_loss" in reason or "circuit" in reason else "LIMIT"

        result = self._orders.place_exit_order(
            tradingsymbol=tradingsymbol,
            transaction_type=exit_type,
            quantity=exit_qty,
            price=current_price if order_type == "LIMIT" else 0,
            order_type=order_type,
        )

        if result.get("success"):
            # Calculate P&L
            if pos.quantity < 0:
                # Short: profit = entry - exit
                pnl = (pos.entry_price - current_price) * exit_qty
            else:
                # Long: profit = exit - entry
                pnl = (current_price - pos.entry_price) * exit_qty

            # Update journal
            self._journal.update_trade(
                pos.journal_trade_id,
                status="exited",
                pnl_gross=pnl,
                exit_reason=reason,
                notes=f"Auto-exit: {reason} at {current_price}. Order: {result['order_id']}",
            )

            # Remove from monitor
            self.remove_position(tradingsymbol)

            logger.info(
                f"Exit complete: {tradingsymbol} — {reason} — "
                f"P&L: ₹{pnl:+,.0f}"
            )
        else:
            logger.error(
                f"Exit FAILED for {tradingsymbol}: {result.get('error')}. "
                f"MANUAL EXIT REQUIRED!"
            )

    @staticmethod
    def _is_market_hours() -> bool:
        """Check if Indian market is currently open."""
        now = datetime.now()
        # Skip weekends
        if now.weekday() >= 5:
            return False
        return MARKET_OPEN <= now.time() <= MARKET_CLOSE
