"""Order flow: a rejected order is reported as not placed, and risk limits block approval."""
import unittest

try:
    from kite.order_manager import OrderManager, OrderStatus
except Exception:
    from tests.test_resilience import _ensure_kiteconnect
    _ensure_kiteconnect()
    from kite.order_manager import OrderManager, OrderStatus

IP_ERROR = "No IPs configured for this app. Add allowed IPs on the Kite developer console."


class FakeKite:
    VARIETY_REGULAR = "regular"

    def __init__(self, reject=True):
        self.reject, self.calls = reject, []

    def place_order(self, **kw):
        self.calls.append(kw)
        if self.reject:
            raise Exception(IP_ERROR)
        return f"OID{len(self.calls)}"

    def orders(self):
        return []

    def quote(self, keys):
        return {k: {"last_price": 850.0, "depth": {"buy": [{"price": 849.0}], "sell": [{"price": 851.0}]}}
                for k in keys}

    def order_history(self, oid):
        kw = self.calls[int(oid.replace("OID", "")) - 1]       # like Kite: what filled, at what price
        return [{"status": "COMPLETE", "filled_quantity": kw["quantity"], "average_price": kw.get("price") or 0}]


class FakeRisk:
    def __init__(self, valid=True, checklist=True):
        self.valid, self.checklist = valid, checklist

    def run_checklist(self, **kw):
        items = [{"rule": "Entry after 11:00 AM IST", "passed": self.checklist}]
        return {"passed": self.checklist, "items": items}

    def validate_trade(self, **kw):
        return {"valid": self.valid, "issues": [] if self.valid else ["Risk ₹12,000 exceeds per-trade limit ₹10,000"]}

    def can_trade(self):
        return {"allowed": True, "reason": "", "risk_state": {"open_positions": 0, "daily_pnl": 0}}


class FakeJournal:
    def log_trade(self, entry):
        return 1


LEGS = [{"tradingsymbol": "BANKNIFTY26DEC63000PE", "exchange": "NFO", "transaction_type": "SELL", "quantity": 60, "price": 898.95},
        {"tradingsymbol": "BANKNIFTY26DEC62800PE", "exchange": "NFO", "transaction_type": "BUY", "quantity": 60, "price": 821.8}]


def make(kite, risk):
    om = OrderManager(kite, risk, FakeJournal())
    p = om.create_proposal(underlying="BANKNIFTY", strategy="credit_spread", legs=LEGS, direction="bullish",
                           lot_size=30, num_lots=2, max_risk_inr=7371)
    return om, p


class OrderFlowTests(unittest.TestCase):
    def test_rejected_order_is_not_reported_as_placed(self):
        kite = FakeKite(reject=True)
        om, p = make(kite, FakeRisk())
        res = om.execute_proposal(p.proposal_id)
        self.assertFalse(res["success"])
        self.assertEqual(res["status"], "failed")
        self.assertIn("No IPs configured", res["error"])
        self.assertEqual(len(kite.calls), 1)                      # only the buy leg was tried
        self.assertEqual(kite.calls[0]["transaction_type"], "BUY")  # no naked short sent

    def test_risk_limit_blocks_approval(self):
        kite = FakeKite(reject=False)
        om, p = make(kite, FakeRisk(valid=False))
        self.assertEqual(p.status, OrderStatus.FAILED)
        self.assertIn("Blocked by risk limits", p.error)
        res = om.execute_proposal(p.proposal_id)
        self.assertFalse(res["success"])
        self.assertIn("exceeds per-trade limit", res["error"])
        self.assertEqual(kite.calls, [])                          # nothing sent to Kite

    def test_checklist_failure_is_a_warning_not_a_block(self):
        om, p = make(FakeKite(reject=False), FakeRisk(checklist=False))
        self.assertEqual(p.status, OrderStatus.PENDING)
        self.assertIn("Checklist warnings: Entry after 11:00 AM IST", p.error)
        self.assertFalse(p.checklist_passed)

    def test_clean_proposal_has_no_error_and_real_max_loss(self):
        om, p = make(FakeKite(reject=False), FakeRisk())
        self.assertEqual(p.status, OrderStatus.PENDING)
        self.assertFalse(p.error)
        self.assertEqual(p.max_risk_inr, 7371)
        self.assertTrue(p.checklist_passed)

    def test_successful_placement(self):
        kite = FakeKite(reject=False)
        om, p = make(kite, FakeRisk())
        res = om.execute_proposal(p.proposal_id)
        self.assertTrue(res["success"])
        self.assertEqual(res["status"], "placed")
        self.assertEqual([c["transaction_type"] for c in kite.calls], ["BUY", "SELL"])


class TelegramTextTests(unittest.TestCase):
    def test_messages(self):
        try:
            from scanner import telegram_ops as tg
        except Exception:
            from tests.test_resilience import _ensure_kiteconnect
            _ensure_kiteconnect()
            from scanner import telegram_ops as tg
        om, p = make(FakeKite(reject=False), FakeRisk(checklist=False))
        text = tg._proposal_text(p.to_dict(), "Bullish side: 7 of 8 checks passed")
        self.assertIn("Max loss ₹7,371", text)
        self.assertIn("Checklist warnings", text)


if __name__ == "__main__":
    unittest.main()
