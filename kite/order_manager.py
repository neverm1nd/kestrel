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

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict, replace as dc_replace
from datetime import datetime
from enum import Enum

from kiteconnect import KiteConnect

logger = logging.getLogger(__name__)



# Kestrel's own entries are intraday (MIS) since 2026-12-07: every NSE/BSE option position is closed by 15:15
# and MCX options 15 minutes before the MCX close (scanner/eod_squareoff.py), and Zerodha squares off any MIS
# position left after that. Exits always use the product of the position being closed (kite/safe_exit.py).
ENTRY_PRODUCT = "MIS"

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
    product: str = "MIS"             # intraday: Kestrel's trades are closed the same day (see ENTRY_PRODUCT)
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
    est_fees: float = 0.0
    net_max_profit: float = 0.0
    conviction_tier: str = ""
    risk_pct: float = 0.0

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

    def __init__(self, kite: KiteConnect, risk_manager, trade_journal, state_file: str | Path | None = None) -> None:
        self._kite = kite
        self._risk = risk_manager
        self._journal = trade_journal
        self._proposals: dict[str, TradeProposal] = {}
        self._exec_lock = threading.Lock()  # one approval runs the risk check and placement at a time
        self._state_file = Path(state_file) if state_file else None   # proposals survive a restart
        self._load()

    # ── Persistence ─────────────────────────────────────────────

    KEEP_OPEN_DAYS = 45          # placed trades are kept this long (covers monthly expiries)
    KEEP_OTHER_HOURS = 24

    def _save(self) -> None:
        if not self._state_file:
            return
        try:
            now = datetime.now()
            keep = {}
            for pid, p in self._proposals.items():
                age = now - datetime.fromisoformat(p.timestamp) if p.timestamp else timedelta(0)
                live = p.status in (OrderStatus.PLACED, OrderStatus.PARTIAL)
                if age <= (timedelta(days=self.KEEP_OPEN_DAYS) if live else timedelta(hours=self.KEEP_OTHER_HOURS)):
                    keep[pid] = p.to_dict()
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(keep, default=str), encoding="utf-8")
            tmp.replace(self._state_file)
        except Exception as e:
            logger.warning(f"Could not save proposals: {e}")

    def _load(self) -> None:
        if not self._state_file or not self._state_file.exists():
            return
        try:
            raw = json.loads(self._state_file.read_text(encoding="utf-8"))
            leg_fields = set(OrderLeg.__dataclass_fields__)
            prop_fields = set(TradeProposal.__dataclass_fields__)
            for pid, d in raw.items():
                legs = [OrderLeg(**{k: v for k, v in l.items() if k in leg_fields}) for l in d.get("legs", [])]
                p = TradeProposal(**{k: v for k, v in d.items() if k in prop_fields and k not in ("legs", "status")})
                p.legs = legs
                p.status = OrderStatus(d.get("status", "pending"))
                if p.status in (OrderStatus.PLACING, OrderStatus.APPROVED):
                    p.status = OrderStatus.PARTIAL       # interrupted mid-placement: treat as open, check Kite
                    p.error = (p.error + " | " if p.error else "") + "Kestrel restarted during placement"
                self._proposals[pid] = p
            logger.info(f"Loaded {len(self._proposals)} saved proposal(s)")
        except Exception as e:
            logger.warning(f"Could not load saved proposals: {e}")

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
        est_fees: float = 0.0,
        net_max_profit: float = 0.0,
        conviction_tier: str = "",
        risk_pct: float = 0.0,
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
                product=leg.get("product", ENTRY_PRODUCT),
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
            est_fees=est_fees, net_max_profit=net_max_profit, conviction_tier=conviction_tier, risk_pct=risk_pct,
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
        self._save()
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

    def refresh_proposal(self, proposal_id: str, spot: float) -> bool:
        """Re-base a pending proposal on a fresh spot and restart its approval clock."""
        p = self._proposals.get(proposal_id)
        if p is None:
            return False
        p.spot_at_entry = spot
        p.timestamp = datetime.now().isoformat(timespec="seconds")
        self._save()
        return True

    def execute_proposal(self, proposal_id: str, emotion: str = "calm") -> dict:
        with self._exec_lock:
            try:
                return self._execute_locked(proposal_id, emotion)
            finally:
                self._save()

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
        kwargs = dict(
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
        if leg.order_type == "MARKET":
            # Kite requires market protection on API market orders. -1 = automatic protection set by the exchange rules.
            kwargs["market_protection"] = -1
        try:
            order_id = self._kite.place_order(**kwargs)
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

    def _settle(self, leg) -> None:
        """After an order ends (or is cancelled), record what actually filled: quantity and average price."""
        try:
            hist = self._kite.order_history(leg.order_id) or []
            last = hist[-1] if hist else {}
            if last.get("status") == "COMPLETE":
                leg.filled_quantity = int(last.get("filled_quantity") or leg.quantity)
            else:
                leg.filled_quantity = int(last.get("filled_quantity") or 0)
            leg.average_price = float(last.get("average_price") or 0) or leg.average_price
        except Exception as e:
            logger.warning(f"Could not read fills for {leg.order_id}: {e}")
            if leg.kite_status == "COMPLETE":
                leg.filled_quantity = leg.quantity

    def _cancel_quiet(self, order_id: str) -> None:
        try:
            self._kite.cancel_order(variety=self._kite.VARIETY_REGULAR, order_id=order_id)
        except Exception as e:
            logger.warning(f"Cancel failed for {order_id}: {e}")

    def _unwind(self, legs) -> str:
        """
        The spread could not be completed: close everything that filled, including partial fills, shorts
        bought back first (confirmed) and then longs sold. Exact filled quantities, not net positions,
        because Kite's positions may not show a fill from a second ago.
        """
        from kite.safe_exit import close_legs
        filled = [{"tradingsymbol": l.tradingsymbol, "exchange": l.exchange,
                   "transaction_type": l.transaction_type, "quantity": l.filled_quantity, "product": l.product}
                  for l in legs if l.filled_quantity > 0]
        if not filled:
            return "nothing had filled"
        res = close_legs(self._kite, self, filled, tag="UNWIND", use_net=False)
        (logger.warning if res["ok"] else logger.error)(f"UNWIND: {res['message']}")
        return res["message"]

    # Entry execution in two phases (spreads: there is no combined spread order on NSE/BSE):
    #  1. WORK the long (hedge) legs: a limit at the mid, moved towards the ask every WORK_WAIT_SEC, never
    #     above its cap. Not filled by the last step: cancelled, nothing else is sent, nothing is lost.
    #  2. TAKE the short legs once every long is filled: limits stepped through the book to the circuit
    #     limit (like a market order, with protection), never below their floor. A short that cannot be
    #     filled within its floor: everything filled is unwound (shorts bought back first).
    # Cap and floor: the proposal's price plus/minus ENTRY_SLACK_SHARE of the trade's max loss, split over
    # the legs, so slippage can add at most about 10% to the planned max risk.
    WORK_STEPS = (0.0, 0.34, 0.67, 1.0)       # share of the way from mid to the ask, per step
    WORK_WAIT_SEC = 5
    ENTRY_SLACK_SHARE = 0.10

    def _slack(self, proposal, leg) -> float:
        qty = max(int(leg.quantity), 1)
        if not proposal.max_risk_inr:
            return 0.0
        return self.ENTRY_SLACK_SHARE * (proposal.max_risk_inr / qty) / max(len(proposal.legs), 1)

    def _work_buy(self, leg, cap: float) -> str:
        """Phase 1: work one long leg from the mid towards the ask, capped. Returns the final status."""
        from kite.safe_exit import round_tick
        key = f"{leg.exchange}:{leg.tradingsymbol}"
        try:
            q = (self._kite.quote([key]) or {}).get(key) or {}
        except Exception:
            q = {}
        d = q.get("depth") or {}
        bid = ((d.get("buy") or [{}])[0]).get("price") or 0
        ask = ((d.get("sell") or [{}])[0]).get("price") or 0
        if bid > 0 and ask >= bid:
            mid = (bid + ask) / 2
            prices = []
            for f in self.WORK_STEPS:
                p = min(round_tick(mid + f * (ask - mid), True), round_tick(cap, False))
                if not prices or p > prices[-1]:
                    prices.append(p)
        else:
            prices = [min(leg.price, round_tick(cap, False))]      # no book: one try at the planned price
        leg.order_type, leg.price = "LIMIT", prices[0]
        if not self._place_one(leg):
            return "FAILED"
        status = self._wait_filled(leg.order_id, timeout=self.WORK_WAIT_SEC)
        for p in prices[1:]:
            if status == "COMPLETE":
                break
            try:
                self._kite.modify_order(variety=self._kite.VARIETY_REGULAR, order_id=leg.order_id, price=p)
                leg.price = p
            except Exception as e:
                logger.warning(f"Could not reprice {leg.tradingsymbol}: {e}")
            status = self._wait_filled(leg.order_id, timeout=self.WORK_WAIT_SEC)
        if status != "COMPLETE":
            self._cancel_quiet(leg.order_id)
            status = self._wait_filled(leg.order_id, timeout=5)   # settle: cancelled, or filled meanwhile
        leg.kite_status = status
        self._settle(leg)
        return status

    def _take_sell(self, leg, floor: float) -> bool:
        """Phase 2: fill one short leg with stepped limits, never below the floor. True if fully filled."""
        from kite.safe_exit import close_one
        r = close_one(self._kite, self, leg.tradingsymbol, leg.exchange, "SELL", int(leg.quantity),
                      leg.tag, product=leg.product, worst=floor)
        leg.order_id = r.get("order_id") or leg.order_id
        leg.filled_quantity = r["filled"]
        leg.average_price = r["avg"] or leg.average_price
        leg.kite_status = "COMPLETE" if r["filled"] >= int(leg.quantity) else ("PARTIAL" if r["filled"] else "FAILED")
        leg.kite_error = r.get("error") or ""
        return leg.kite_status == "COMPLETE"

    def _place_sliced(self, proposal, placed: list, failed: list, freeze: int) -> None:
        """
        Orders above the NSE freeze quantity go as paired child batches: for each batch, the hedge (BUY)
        children are filled first, then the short (SELL) children of the same batch. The open margin is
        therefore one batch's hedge-and-short at a time, not the whole spread. Every child that filled is
        unwound if a later child fails, using the exact filled quantities.
        """
        from scanner import order_rules as rules
        buys = [l for l in proposal.legs if l.transaction_type == "BUY"]
        sells = [l for l in proposal.legs if l.transaction_type == "SELL"]
        planned = {id(l): l.price for l in proposal.legs}
        chunks = {id(l): rules.slice_batches(int(l.quantity), freeze) for l in proposal.legs}
        children: list = []
        n = max(len(c) for c in chunks.values())
        for k in range(n):
            for group, is_buy in ((buys, True), (sells, False)):
                for leg in group:
                    if k >= len(chunks[id(leg)]):
                        continue
                    child = dc_replace(leg, quantity=chunks[id(leg)][k], order_id="",
                                       filled_quantity=0, average_price=0.0, kite_status="")
                    children.append(child)
                    if is_buy:
                        status = self._work_buy(child, planned[id(leg)] + self._slack(proposal, leg))
                        ok = status == "COMPLETE"
                        why = f"hedge batch {k + 1} not filled up to its price cap ({status})"
                    else:
                        ok = self._take_sell(child, planned[id(leg)] - self._slack(proposal, leg))
                        why = (f"short batch {k + 1} filled {child.filled_quantity} of {child.quantity} "
                               "within its price floor")
                    if not ok:
                        note = self._unwind(children)
                        failed.append({"tradingsymbol": leg.tradingsymbol, "error": f"{why}; unwind: {note}"})
                        return
                    placed.append({"tradingsymbol": child.tradingsymbol, "order_id": child.order_id,
                                   "type": child.transaction_type, "quantity": child.quantity,
                                   "price": child.price})
        # Roll the children up onto the parent legs for the journal and the proposal record.
        for leg in proposal.legs:
            mine = [c for c in children if c.tradingsymbol == leg.tradingsymbol and c.transaction_type == leg.transaction_type]
            qty = sum(c.filled_quantity for c in mine)
            leg.filled_quantity = qty
            leg.average_price = (sum(c.filled_quantity * c.average_price for c in mine) / qty) if qty else 0.0

    def _journal_entry_snapshot(self, proposal) -> None:
        """DTE, the proposal's net premium per unit, and IV minus realised vol at entry, for Analytics.
        Never raises: the orders are live, and a missing snapshot must not hide that."""
        try:
            from datetime import date as _date
            dte = None
            if proposal.expiry:
                dte = (_date.fromisoformat(str(proposal.expiry)[:10]) - _date.today()).days
            per_unit = None
            if proposal.lot_size and proposal.num_lots:
                units = proposal.lot_size * proposal.num_lots
                per_unit = round((proposal.premium_collected - proposal.premium_paid) / units, 2)
            iv_rv = None
            try:
                from scanner import volatility_edge as ve
                iv_rv = ve.vol_edge().get("iv_rv_spread")
            except Exception as e:
                logger.warning(f"IV-RV at entry not read for {proposal.proposal_id}: {e}")
            self._journal.update_trade(proposal.journal_trade_id, dte_at_entry=dte if dte is not None else -1,
                                       proposal_entry_price=per_unit or 0.0, iv_rv_at_entry=iv_rv)
        except Exception as e:
            logger.error(f"Journal entry snapshot failed for {proposal.proposal_id}: {e}")

    def _place_legs_safely(self, proposal, placed: list, failed: list) -> None:
        """
        Longs (the hedge) first, worked from the mid; shorts only after every long is filled, taken with
        stepped limits, so a failed hedge never leaves a naked short. A failure after a fill unwinds it.
        Orders above the NSE freeze quantity are sliced into paired batches (see _place_sliced).
        """
        from scanner import order_rules as rules
        freeze = rules.freeze_qty(proposal.underlying)
        if freeze and any(int(l.quantity) > freeze for l in proposal.legs):
            self._place_sliced(proposal, placed, failed, freeze)
            return
        buys = [l for l in proposal.legs if l.transaction_type == "BUY"]
        sells = [l for l in proposal.legs if l.transaction_type == "SELL"]

        def record(leg):
            placed.append({"tradingsymbol": leg.tradingsymbol, "order_id": leg.order_id,
                           "type": leg.transaction_type, "quantity": leg.quantity, "price": leg.price})

        def fail(leg, why):
            note = self._unwind(proposal.legs)
            failed.append({"tradingsymbol": leg.tradingsymbol, "error": f"{why}; unwind: {note}"})

        planned = {id(l): l.price for l in proposal.legs}
        for leg in buys:
            status = self._work_buy(leg, planned[id(leg)] + self._slack(proposal, leg))
            if status == "FAILED" and not leg.order_id:
                fail(leg, f"Kite rejected the buy leg ({getattr(leg, 'kite_error', 'no reason given')})")
                return
            if status != "COMPLETE":
                fail(leg, f"buy leg not filled up to its price cap ({status})"
                     + (f", {leg.filled_quantity} filled" if leg.filled_quantity else ""))
                return
            record(leg)
        for leg in sells:
            if not self._take_sell(leg, planned[id(leg)] - self._slack(proposal, leg)):
                fail(leg, f"sell leg filled {leg.filled_quantity} of {leg.quantity} within its price floor"
                     + (f" ({leg.kite_error})" if leg.kite_error else ""))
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

            try:
                proposal.journal_trade_id = self._journal.log_trade(entry)
                self._journal_entry_snapshot(proposal)
            except Exception as e:      # orders are live: never let the journal hide that
                logger.error(f"Journal write failed for {proposal_id}: {e}")
                proposal.error = (proposal.error + " | " if proposal.error else "") + f"journal not written: {e}"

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
        self._save()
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
            self._save()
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
        product: str = "NRML",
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
                product=product,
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

        if strategy in ("iron_condor", "credit_spread", "directional_credit"):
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

        elif strategy in ("calendar_spread", "debit_spread"):
            # Max risk = net debit paid (a long option's premium is at risk in full, the short leg reduces it)
            return total_buy_premium - total_sell_premium

        # Fallback: 2% of capital
        return 10000.0
