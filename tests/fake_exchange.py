"""A small simulated Kite for exit tests: orders fill (or not), and net positions follow the fills."""


class Exchange:
    VARIETY_REGULAR = "regular"

    def __init__(self, net=None, book=None, unfilled=(), reject=(), partial=None):
        self.net = dict(net or {})
        self.book = dict(book or {})          # symbol -> (bid, ask)
        self.unfilled = set(unfilled)         # these never fill (rest OPEN until cancelled)
        self.reject = set(reject)             # these are refused at placement
        self.partial = dict(partial or {})    # symbol -> total quantity that can fill; the rest stays open
        self.orders, self.calls, self.cancelled = {}, [], []
        self._partial_side = {}

    # Kite API surface
    def positions(self):
        return {"net": [{"tradingsymbol": s, "quantity": q, "pnl": 0.0, "m2m": 0.0} for s, q in self.net.items()]}

    def quote(self, keys):
        out = {}
        for k in keys:
            sym = k.split(":", 1)[1]
            bid, ask = self.book.get(sym, (10.0, 10.5))
            out[k] = {"last_price": (bid + ask) / 2, "depth": {"buy": [{"price": bid}], "sell": [{"price": ask}]},
                      "upper_circuit_limit": ask * 3, "lower_circuit_limit": 0.05}
        return out

    def order_history(self, oid):
        o = self.orders[oid]
        return [{"status": o["status"], "filled_quantity": o["filled"],
                 "average_price": o["price"] if o["filled"] else 0}]

    def cancel_order(self, variety, order_id):
        o = self.orders[order_id]
        if o["status"] == "OPEN":
            o["status"] = "CANCELLED"
        self.cancelled.append(order_id)

    def orders(self):
        return []

    # used by FakeOM
    def submit(self, sym, side, qty, price):
        self.calls.append((sym, side, qty))
        if sym in self.reject:
            return False, "rejected"
        oid = f"o{len(self.orders) + 1}"
        capped = sym in self.partial and self._partial_side.setdefault(sym, side) == side
        fill = 0 if sym in self.unfilled else min(qty, self.partial[sym] if capped else qty)
        if capped:
            self.partial[sym] -= fill          # total that can fill on the first side traded
        self.orders[oid] = {"status": "COMPLETE" if fill == qty else "OPEN", "filled": fill, "price": price}
        if fill:
            self.net[sym] = self.net.get(sym, 0) + (fill if side == "BUY" else -fill)
        return True, oid


class FakeOM:
    """Order manager stand-in: exit orders go to the simulated exchange."""

    def __init__(self, ex, proposals=None):
        self.ex, self.proposals = ex, proposals or []

    @property
    def calls(self):
        return [(s, side) for s, side, _ in self.ex.calls]

    def get_proposals(self, status=None):
        return self.proposals

    def place_exit_order(self, tradingsymbol, transaction_type, quantity, price=0.0, order_type="MARKET",
                         exchange="NFO", tag=""):
        assert order_type == "LIMIT", "exits must not use MARKET orders"
        ok, r = self.ex.submit(tradingsymbol, transaction_type, quantity, price)
        return {"success": True, "order_id": r} if ok else {"success": False, "error": r}
