"""
Order Manager — Places trades on Kite with approval workflow.

Flow:
1. Strategy engine proposes a trade setup (strikes, lots, risk)
2. Risk manager validates it (checklist, position size, limits)
3. Order manager creates a PENDING proposal
4. User reviews and APPROVES or REJECTS
5. On approval → places orders on Kite
6. Logs everything to journal

No order is ever placed without explicit user approval.
"""

from __future__ import annotations

import logging
from datetime import datetime
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from enum import Enum

from kiteconnect import KiteConnect

logger = logging.getLogger(__name__)


class OrderStatus(str, Enum):
    PENDING = "pending"           # Awaiting user approval
    APPROVED = "approved"         # User approved, ready to place
    PLACING = "placing"           # Orders being sent to Kite
    PLACED = "placed"             # All legs placed successfully
    PARTIAL = "partial"           # Some legs placed, some failed
    REJECTED = "rejected"         # User rejected
    FAILED = "failed"             # Kite rejected the order
    CANCELLED = "cancelled"       # User cancelled after placement


@dataclass
class OrderLeg:
    """Single leg of a multi-leg option trade."""
    tradingsymbol: str
    exchange: str = "NFO"
    transaction_type: str = "SELL"    # BUY or SELL
    quantity: int = 0
    order_type: str = "LIMIT"        # LIMIT or MARKET
    price: float = 0.0
    trigger_price: float = 0.0
    product: str = "NRML"            # NRML for F&O overnight
    tag: str = ""                     # For tracking

    # Filled by Kite after placement
    order_id: str = ""
    kite_status: str = ""
    filled_quantity: int = 0
    average_price: float = 0.0


@dataclass
class TradeProposal:
    """
    A proposed trade awaiting user approval.

    Contains all legs, risk analysis, and checklist results.
    """
    proposal_id: str = ""
    timestamp: str = ""
    status: OrderStatus = OrderStatus.PENDING

    # Trade details
    underlying: str = ""
    strategy: str = ""
    regime: str = ""
    direction: str = "neutral"
    expiry: str = ""

    # Legs
    legs: list[OrderLeg] = field(default_factory=list)

    # Risk analysis
    max_risk_inr: float = 0.0
    max_profit_inr: float = 0.0
    margin_required: float = 0.0
    premium_collected: float = 0.0
    premium_paid: float = 0.0
    breakeven_upper: float = 0.0
    breakeven_lower: float = 0.0
    lot_size: int = 25
    num_lots: int = 1

    # Checklist
    checklist_passed: bool = False
    checklist_details: dict = field(default_factory=dict)

    # Setup reasoning
    setup_reason: str = ""
    spot_at_entry: float = 0.0
    vix_at_entry: float = 0.0

    # After execution
    journal_trade_id: str = ""
    error: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        return d


class OrderManager:
    """
    Manages the propose → approve → execute → journal pipeline.

    Usage:
        om = OrderManager(kite, risk_mgr, journal)

        # 1. Create proposal from strategy engine output
        proposal = om.create_proposal(setup)

        # 2. User reviews (via API/dashboard)
        # GET /api/proposals → shows pending proposals

        # 3. User approves
        result = om.execute_proposal(proposal_id)

        # 4. Or rejects
        om.reject_proposal(proposal_id, reason="VIX spiking")
    """

    def __init__(self, kite: KiteConnect, risk_manager, trade_journal) -> None:
        self._kite = kite
        self._risk = risk_manager
        self._journal = trade_journal
        self._proposals: dict[str, TradeProposal] = {}
        self._exec_lock = threading.Lock()  # one approval runs the risk check and placement at a time

    def create_proposal(
        self,
        underlying: str,
        strategy: str,
        legs: list[dict],
        regime: str = "",
        direction: str = "neutral",
        expiry: str = "",
        spot: float = 0.0,
        vix: float = 0.0,
        setup_reason: str = "",
        lot_size: int = 25,
        max_risk_inr: float | None = None,
        num_lots: int = 1,
    ) -> TradeProposal:
        """
        Create a trade proposal for user approval.

        Args:
            legs: List of dicts with keys:
                tradingsymbol, transaction_type, quantity, price, exchange
        """
        proposal_id = str(uuid.uuid4())[:8]

        # Build order legs
        order_legs = []
        total_premium_collected = 0.0
        total_premium_paid = 0.0

        for leg in legs:
            ol = OrderLeg(
                tradingsymbol=leg["tradingsymbol"],
                exchange=leg.get("exchange", "NFO"),
                transaction_type=leg["transaction_type"],
                quantity=leg.get("quantity", lot_size * num_lots),
                order_type=leg.get("order_type", "LIMIT"),
                price=leg.get("price", 0),
                product=leg.get("product", "NRML"),
                tag=f"STS-{proposal_id}",
            )
            order_legs.append(ol)

            if ol.transaction_type == "SELL":
                total_premium_collected += ol.price * ol.quantity
            else:
                total_premium_paid += ol.price * ol.quantity

        # Calculate risk
        net_premium = total_premium_collected - total_premium_paid
        if max_risk_inr is not None:
            max_risk = float(max_risk_inr)
        else:
            max_risk = self._calculate_max_risk(strategy, order_legs, spot, lot_size, num_lots)

        # Run checklist
        checklist = self._risk.run_checklist(
            regime=regime,
            strategy=strategy,
            vix=vix,
            risk_inr=max_risk,
        )

        # Validate trade
        validation = self._risk.validate_trade(
            strategy=strategy,
            risk_inr=max_risk,
            lots=num_lots,
            margin_required=0,  # Will be checked on placement
            direction=direction,
        )

        proposal = TradeProposal(
            proposal_id=proposal_id,
            timestamp=datetime.now().isoformat(),
            status=OrderStatus.PENDING,
            underlying=underlying,
            strategy=strategy,
            regime=regime,
            direction=direction,
            expiry=expiry,
            legs=order_legs,
            max_risk_inr=max_risk,
            max_profit_inr=net_premium,
            premium_collected=total_premium_collected,
            premium_paid=total_premium_paid,
            lot_size=lot_size,
            num_lots=num_lots,
            checklist_passed=checklist.get("passed", False),
            checklist_details=checklist,
            setup_reason=setup_reason,
            spot_at_entry=spot,
            vix_at_entry=vix,
        )

        # Risk limits are a hard block: a proposal that breaks them cannot be approved.
        if not validation.get("valid", False):
            issues = validation.get("issues") or ["risk check returned no details"]
            proposal.status = OrderStatus.FAILED
            proposal.error = "Blocked by risk limits: " + "; ".join(issues)
            logger.warning(f"Proposal {proposal_id} {proposal.error}")

        # Checklist failures are shown with the proposal as warnings; they do not block it.
        if not checklist.get("passed", False):
            failed = [i["rule"] for i in checklist.get("items", []) if not i.get("passed")]
            if failed:
                warn = "Checklist warnings: " + ", ".join(failed)
                proposal.error = f"{proposal.error} | {warn}" if proposal.error else warn
                logger.info(f"Proposal {proposal_id} {warn}")

        self._proposals[proposal_id] = proposal
        logger.info(
            f"Proposal {proposal_id}: {strategy} on {underlying} "
            f"({num_lots} lots, risk ₹{max_risk:,.0f})"
        )
        return proposal

    def get_proposals(self, status: str | None = None) -> list[dict]:
        """Get all proposals, optionally filtered by status."""
        proposals = list(self._proposals.values())
        if status:
            proposals = [p for p in proposals if p.status.value == status]
        return [p.to_dict() for p in sorted(proposals, key=lambda p: p.timestamp, reverse=True)]

    def get_proposal(self, proposal_id: str) -> TradeProposal | None:
        return self._proposals.get(proposal_id)

    def execute_proposal(self, proposal_id: str, emotion: str = "calm") -> dict:
        with self._exec_lock:
            return self._execute_locked(proposal_id, emotion)

    # ── Safe multi-leg placement ─────────────────────────────────

    DUPLICATE_WINDOW_SEC = 60

    def _find_recent_order(self, tradingsymbol, transaction_type, quantity, tag,
                           window_sec: int | None = None):
        """Find the same order in today's order book, placed moments ago and not rejected or cancelled."""
        window = self.DUPLICATE_WINDOW_SEC if window_sec is None else window_sec
        try:
            orders = self._kite.orders() or []
        except Exception as e:
            logger.warning(f"Could not read order book for duplicate check: {e}")
            return None
        now = datetime.now()
        for o in orders:
            if o.get("status") in ("REJECTED", "CANCELLED"):
                continue
            if (o.get("tradingsymbol") == tradingsymbol
                    and o.get("transaction_type") == transaction_type
                    and int(o.get("quantity") or 0) == int(quantity)
                    and (o.get("tag") or "") == (tag or "")):
                ts = o.get("order_timestamp")
                if isinstance(ts, datetime) and (now - ts.replace(tzinfo=None)).total_seconds() <= window:
                    return str(o.get("order_id"))
        return None

    def _place_one(self, leg) -> bool:
        try:
            order_id = self._kite.place_order(
                variety=self._kite.VARIETY_REGULAR,
                exchange=leg.exchange,
                tradingsymbol=leg.tradingsymbol,
                transaction_type=leg.transaction_type,
                quantity=leg.quantity,
                order_type=leg.order_type,
                price=leg.price if leg.order_type == "LIMIT" else None,
                product=leg.product,
                tag=leg.tag,
            )
            leg.order_id = str(order_id)
            leg.kite_status = "OPEN"
            return True
        except Exception as e:
            recovered = self._find_recent_order(leg.tradingsymbol, leg.transaction_type, leg.quantity, leg.tag)
            if recovered:
                leg.order_id = recovered
                leg.kite_status = "OPEN"
                logger.warning(f"{leg.tradingsymbol} reached Kite despite error ({e}); using order {recovered}, not retrying")
                return True
            leg.kite_status = "FAILED"
            leg.kite_error = str(e)
            logger.error(f"Failed to place {leg.tradingsymbol}: {e}")
            return False

    def _wait_filled(self, order_id: str, timeout: int = 15) -> str:
        """Poll Kite until the order completes, is rejected or cancelled, or the timeout passes."""
        status = "UNKNOWN"
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                hist = self._kite.order_history(order_id)
                status = hist[-1]["status"] if hist else "UNKNOWN"
            except Exception:
                status = "UNKNOWN"
            if status in ("COMPLETE", "REJECTED", "CANCELLED"):
                return status
            time.sleep(1)
        return status

    def _cancel_quiet(self, order_id: str) -> None:
        try:
            self._kite.cancel_order(variety=self._kite.VARIETY_REGULAR, order_id=order_id)
        except Exception as e:
            logger.warning(f"Cancel failed for {order_id}: {e}")

    def _unwind(self, legs) -> None:
        """Close any buy legs that already filled, at market, when the spread can't be completed."""
        for leg in legs:
            if leg.kite_status != "COMPLETE":
                continue
            try:
                self._kite.place_order(
                    variety=self._kite.VARIETY_REGULAR, exchange=leg.exchange,
                    tradingsymbol=leg.tradingsymbol, transaction_type="SELL",
                    quantity=leg.quantity, order_type="MARKET", product=leg.product, tag="UNWIND",
                )
                logger.error(f"UNWIND: sold {leg.quantity} {leg.tradingsymbol} at market")
            except Exception as e:
                logger.error(f"UNWIND FAILED for {leg.tradingsymbol}: {e}. Close it manually.")

    def _place_legs_safely(self, proposal, placed: list, failed: list) -> None:
        """
        Buy legs first, each confirmed filled before the next step. Short legs go only after every
        buy is filled, so a failed hedge never leaves a naked short. A failure after a fill unwinds it.
        """
        buys = [l for l in proposal.legs if l.transaction_type == "BUY"]
        sells = [l for l in proposal.legs if l.transaction_type == "SELL"]

        def record(leg):
            placed.append({"tradingsymbol": leg.tradingsymbol, "order_id": leg.order_id,
                           "type": leg.transaction_type, "quantity": leg.quantity, "price": leg.price})

        for leg in buys:
            if not self._place_one(leg):
                failed.append({"tradingsymbol": leg.tradingsymbol,
                               "error": f"Kite rejected the buy leg ({getattr(leg, 'kite_error', 'no reason given')}); no sells placed"})
                return
            status = self._wait_filled(leg.order_id)
            leg.kite_status = status
            if status != "COMPLETE":
                self._cancel_quiet(leg.order_id)
                failed.append({"tradingsymbol": leg.tradingsymbol,
                               "error": f"buy leg {status}, no sells placed"})
                return
            record(leg)

        for leg in sells:
            if not self._place_one(leg):
                failed.append({"tradingsymbol": leg.tradingsymbol,
                               "error": f"Kite rejected the sell leg ({getattr(leg, 'kite_error', 'no reason given')}); buys unwound"})
                self._unwind(buys)
                return
            status = self._wait_filled(leg.order_id)
            leg.kite_status = status
            if status != "COMPLETE":
                self._cancel_quiet(leg.order_id)
                failed.append({"tradingsymbol": leg.tradingsymbol,
                               "error": f"sell leg {status}, buys unwound"})
                self._unwind(buys)
                return
            record(leg)

    def _execute_locked(self, proposal_id: str, emotion: str = "calm") -> dict:
        """
        Execute an approved proposal — place orders on Kite.

        Args:
            proposal_id: The proposal to execute.
            emotion: User's emotional state at entry (for journaling).

        Returns:
            Execution result with order IDs.
        """
        proposal = self._proposals.get(proposal_id)
        if not proposal:
            return {"success": False, "error": "Proposal not found"}

        if proposal.status != OrderStatus.PENDING:
            if proposal.error and proposal.error.startswith("Blocked by risk limits"):
                return {"success": False, "error": proposal.error.split(" | ")[0]}
            return {"success": False, "error": f"Proposal is {proposal.status.value}, not pending"}

        # Final risk check right before execution
        can_trade = self._risk.can_trade()
        if not can_trade["allowed"]:
            proposal.status = OrderStatus.FAILED
            proposal.error = f"Blocked at execution: {can_trade['reason']}"
            return {"success": False, "error": proposal.error}

        proposal.status = OrderStatus.PLACING
        placed_orders = []
        failed_orders = []

        self._place_legs_safely(proposal, placed_orders, failed_orders)

        # Update proposal status
        if failed_orders and not placed_orders:
            proposal.status = OrderStatus.FAILED
            proposal.error = f"All legs failed: {failed_orders[0]['error']}"
        elif failed_orders:
            proposal.status = OrderStatus.PARTIAL
            proposal.error = f"{len(failed_orders)} of {len(proposal.legs)} legs failed"
        else:
            proposal.status = OrderStatus.PLACED

        # Log to journal
        if placed_orders:
            from core.models import TradeEntry
            entry = TradeEntry(
                trade_date=datetime.now().strftime("%Y-%m-%d"),
                timestamp_entry=datetime.now().isoformat(),
                underlying=proposal.underlying,
                strategy=proposal.strategy,
                direction=proposal.direction,
                regime_at_entry=proposal.regime,
                vix_at_entry=proposal.vix_at_entry,
                spot_at_entry=proposal.spot_at_entry,
                setup_reason=proposal.setup_reason,
                max_risk_inr=proposal.max_risk_inr,
                premium_collected=proposal.premium_collected / (proposal.lot_size * proposal.num_lots) if proposal.lot_size else 0,
                premium_paid=proposal.premium_paid / (proposal.lot_size * proposal.num_lots) if proposal.lot_size else 0,
                margin_used=proposal.margin_required,
                emotion_at_entry=emotion,
                legs=[asdict(l) for l in proposal.legs],
                status="entered" if not failed_orders else "partial",
                notes=f"Proposal {proposal_id}. Orders: {[o['order_id'] for o in placed_orders]}",
            )

            if proposal.max_profit_inr and proposal.max_risk_inr:
                entry.risk_reward_ratio = proposal.max_profit_inr / proposal.max_risk_inr

            trade_id = self._journal.log_trade(entry)
            proposal.journal_trade_id = trade_id

        return {
            # success only when at least one order reached Kite
            "success": proposal.status in (OrderStatus.PLACED, OrderStatus.PARTIAL),
            "error": proposal.error if proposal.status != OrderStatus.PLACED else "",
            "proposal_id": proposal_id,
            "status": proposal.status.value,
            "placed": placed_orders,
            "failed": failed_orders,
            "journal_trade_id": proposal.journal_trade_id,
        }

    def reject_proposal(self, proposal_id: str, reason: str = "") -> dict:
        """Reject a proposal — no orders placed."""
        proposal = self._proposals.get(proposal_id)
        if not proposal:
            return {"success": False, "error": "Proposal not found"}

        proposal.status = OrderStatus.REJECTED
        proposal.error = reason or "User rejected"
        logger.info(f"Proposal {proposal_id} rejected: {reason}")
        return {"success": True, "proposal_id": proposal_id, "status": "rejected"}

    def cancel_orders(self, proposal_id: str) -> dict:
        """Cancel all open orders for a proposal."""
        proposal = self._proposals.get(proposal_id)
        if not proposal:
            return {"success": False, "error": "Proposal not found"}

        cancelled = []
        failed = []

        for leg in proposal.legs:
            if leg.order_id and leg.kite_status not in ("CANCELLED", "COMPLETE", "FAILED"):
                try:
                    self._kite.cancel_order(
                        variety=self._kite.VARIETY_REGULAR,
                        order_id=leg.order_id,
                    )
                    leg.kite_status = "CANCELLED"
                    cancelled.append(leg.order_id)
                except Exception as e:
                    failed.append({"order_id": leg.order_id, "error": str(e)})

        if cancelled:
            proposal.status = OrderStatus.CANCELLED
            # Update journal
            if proposal.journal_trade_id:
                self._journal.update_trade(
                    proposal.journal_trade_id,
                    status="cancelled",
                    exit_reason="user_cancelled",
                    notes=f"Orders cancelled: {cancelled}",
                )

        return {
            "success": True,
            "cancelled": cancelled,
            "failed": failed,
        }

    def sync_order_status(self, proposal_id: str) -> dict:
        """Sync order status from Kite for a proposal."""
        proposal = self._proposals.get(proposal_id)
        if not proposal:
            return {"error": "Proposal not found"}

        orders = self._kite.orders()
        order_map = {str(o["order_id"]): o for o in orders}

        for leg in proposal.legs:
            if leg.order_id and leg.order_id in order_map:
                kite_order = order_map[leg.order_id]
                leg.kite_status = kite_order.get("status", "")
                leg.filled_quantity = kite_order.get("filled_quantity", 0)
                leg.average_price = kite_order.get("average_price", 0)

        return proposal.to_dict()

    # ── Exit Orders ─────────────────────────────────────────────

    def place_exit_order(
        self,
        tradingsymbol: str,
        transaction_type: str,
        quantity: int,
        price: float = 0.0,
        order_type: str = "MARKET",
        exchange: str = "NFO",
        tag: str = "STS-EXIT",
    ) -> dict:
        """
        Place an exit order for an existing position.
        Default MARKET order for quick exits (SL hit, target hit).
        """
        dup = self._find_recent_order(tradingsymbol, transaction_type, quantity, tag)
        if dup:
            logger.warning(f"Duplicate exit blocked: {transaction_type} {tradingsymbol} already sent as {dup}")
            return {"success": True, "order_id": dup, "duplicate": True}
        try:
            order_id = self._kite.place_order(
                variety=self._kite.VARIETY_REGULAR,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                transaction_type=transaction_type,
                quantity=quantity,
                order_type=order_type,
                price=price if order_type == "LIMIT" else None,
                product="NRML",
                tag=tag,
            )
            logger.info(f"Exit order placed: {transaction_type} {tradingsymbol} (ID: {order_id})")
            return {"success": True, "order_id": str(order_id)}
        except Exception as e:
            recovered = self._find_recent_order(tradingsymbol, transaction_type, quantity, tag)
            if recovered:
                logger.warning(f"Exit order reached Kite despite error ({e}); using order {recovered}")
                return {"success": True, "order_id": recovered, "recovered": True}
            logger.error(f"Exit order failed: {e}")
            return {"success": False, "error": str(e)}

    # ── Helpers ─────────────────────────────────────────────────

    def _calculate_max_risk(
        self,
        strategy: str,
        legs: list[OrderLeg],
        spot: float,
        lot_size: int,
        num_lots: int,
    ) -> float:
        """Calculate maximum risk for a strategy."""
        sell_legs = [l for l in legs if l.transaction_type == "SELL"]
        buy_legs = [l for l in legs if l.transaction_type == "BUY"]

        total_sell_premium = sum(l.price * l.quantity for l in sell_legs)
        total_buy_premium = sum(l.price * l.quantity for l in buy_legs)
        net_credit = total_sell_premium - total_buy_premium

        if strategy in ("iron_condor", "credit_spread"):
            # Defined risk = spread width × lots − net credit
            if len(sell_legs) >= 1 and len(buy_legs) >= 1:
                # Find spread width from strike difference
                sell_strikes = set()
                buy_strikes = set()
                for l in sell_legs:
                    # Extract strike from tradingsymbol — rough heuristic
                    sell_strikes.add(l.price)
                for l in buy_legs:
                    buy_strikes.add(l.price)
                # Use a default spread width if we can't determine
                spread_width = 100 * lot_size * num_lots  # Default ₹100 width
                return max(spread_width - net_credit, 0)

        elif strategy == "short_strangle":
            # Undefined risk — use stop loss as max risk
            # Default: 2× premium collected
            return net_credit * 2

        elif strategy == "calendar_spread":
            # Max risk = net debit
            return total_buy_premium - total_sell_premium

        # Fallback: 2% of capital
        return 10000.0
