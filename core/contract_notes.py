"""Zerodha contract notes -> daily realised P&L for the whole account.

Each note (equity/F&O or commodity, one per segment per day) is a PDF locked with the account holder's PAN,
read from ZERODHA_PAN in .env (never printed or stored elsewhere). From each note:
  trades   contract, B/S, quantity, WAP (average price before brokerage), segment
  charges  "Pay in/Pay out obligation" minus "Net amount receivable/(payable)": brokerage, STT/CTT, exchange,
           SEBI, stamp duty and GST, exactly as billed
P&L is realised P&L (as on Zerodha's P&L report): a position's profit is booked on the day it is closed,
same-day buys and sells matched first, then oldest lots first (FIFO). Expiries appear in the notes as
zero-price (or settlement-price) trades, so expired options close normally. Charges count on the day paid.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTES = ROOT / "data" / "contract_notes"
# contract, exchange, side, quantity, WAP (2 dp), brokerage/unit (4 dp), WAP after brokerage (4 dp),
# closing rate (2 dp, futures only), net total (4 dp)
ROW = re.compile(r"([A-Z0-9&][A-Z0-9&\-]*?)\s*-(?:\s*/\s*-)?\s*(NSE|BSE|MCX)\s+(B|S|BF|CF)\s+(\d+)\s+(\d+\.\d{2})\s+"
                 r"(\d+\.\d{4})\s+(\d+\.\d{4})\s+(?:(\d+\.\d{2})\s+)?([−-]?\d+\.\d{4})")
# cash equity: ISIN, exchange, buy qty/WAP/brokerage/WAP after/value, sell qty/WAP/brokerage/WAP after/value,
# net quantity, net obligation
EQ_ROW = re.compile(r"(IN[A-Z0-9]{10})\s+(NSE|BSE)\s+(\d+)\s+(\d+\.\d{4})\s+\d+\.\d{4}\s+\d+\.\d{4}\s+[\d.]+\s+"
                    r"(\d+)\s+(\d+\.\d{4})\s+\d+\.\d{4}\s+\d+\.\d{4}\s+[\d.]+\s+-?\d+\s+[−-]?[\d.]+")
MONEY = r"\(?(-?[\d,]+\.\d+)\)?"


def _money(s: str) -> float:
    neg = s.strip().startswith("(")
    v = float(s.strip("() ").replace(",", ""))
    return -v if neg else v


def pan() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("ZERODHA_PAN="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("ZERODHA_PAN is not set in .env")


def note_text(path: Path, password: str) -> str:
    from pypdf import PdfReader
    r = PdfReader(str(path))
    if r.is_encrypted and not r.decrypt(password):
        raise ValueError(f"{path.name}: wrong password")
    return "\n".join(p.extract_text() or "" for p in r.pages)


@dataclass
class Note:
    day: date
    account: str
    segment: str                      # "fo" (NSE/BSE: F&O and any stock trades) or "mcx"
    trades: list = field(default_factory=list)   # (contract, side, qty, wap)
    obligation: float = 0.0
    net: float = 0.0

    @property
    def charges(self) -> float:
        return round(self.obligation - self.net, 2)


def parse(text: str) -> Note:
    day = datetime.strptime(re.search(r"Trade Date:\s*(\d{2}/\d{2}/\d{4})", text).group(1), "%d/%m/%Y").date()
    acct = re.search(r"UCC:\s*(\w+)", text).group(1)
    start = text.find("following transactions:")
    end = text.find("Pay in/Pay out obligation")
    body = re.sub(r"\s+", " ", text[start:end])
    trades = []
    for m in ROW.finditer(body):
        contract, exch, side, qty, wap = m.group(1), m.group(2), m.group(3), int(m.group(4)), float(m.group(5))
        total = float(m.group(9).replace("−", "-"))
        # BF/CF lines mark carried futures to the closing rate; they are not trades. The PDF text can show
        # them as a bare "B"/"S", so they are also recognised by sign: a real buy pays (total <= 0), a real
        # sell receives (total >= 0).
        if side not in ("B", "S") or (side == "B" and total > 0) or (side == "S" and total < 0):
            continue
        trades.append((f"{contract}:{exch}", side, qty, wap))
    for m in EQ_ROW.finditer(body):                 # intraday or delivery stock trades (cash segment)
        isin, exch = m.group(1), m.group(2)
        if int(m.group(3)):
            trades.append((f"{isin}:EQ", "B", int(m.group(3)), float(m.group(4))))
        if int(m.group(5)):
            trades.append((f"{isin}:EQ", "S", int(m.group(5)), float(m.group(6))))
    seg = "mcx" if " MCX " in body or "MCX-Commodity" in text else "fo"
    tail = text[end:]
    ob = re.search(r"Pay in/Pay out obligation \(₹\)\s+(.*)", tail).group(1).split()
    net = re.search(r"Net amount receivable/\(payable by client\) \(₹\)\s+(.*)", tail).group(1).split()
    return Note(day, acct, seg, trades, _money(ob[-1]), _money(net[-1]))


def realise(notes: list[Note]) -> tuple[dict, dict, list[str]]:
    """Returns (day -> {fo, mcx, charges_fo, charges_mcx}, open positions, warnings)."""
    lots: dict[str, list[list[float]]] = defaultdict(list)       # contract -> [[signed qty, price], ...]
    days: dict[date, dict] = defaultdict(lambda: {"fo": 0.0, "mcx": 0.0, "charges_fo": 0.0, "charges_mcx": 0.0})
    warn: list[str] = []
    for n in sorted(notes, key=lambda n: (n.day, n.segment)):
        d = days[n.day]
        d[f"charges_{n.segment}"] += n.charges
        by: dict[str, dict] = defaultdict(lambda: {"B": [0, 0.0], "S": [0, 0.0]})
        for c, side, q, p in n.trades:
            by[c][side][0] += q
            by[c][side][1] += q * p
        for c, s in by.items():
            bq, sq = s["B"][0], s["S"][0]
            bp = s["B"][1] / bq if bq else 0.0
            sp = s["S"][1] / sq if sq else 0.0
            same = min(bq, sq)                                   # intraday round trips first
            pnl = same * (sp - bp)
            rest = (bq - same, bp) if bq > sq else (-(sq - same), sp)
            q, price = rest
            book = lots[c]
            while q and book and (book[0][0] > 0) != (q > 0):    # closes an older opposite lot (FIFO)
                take = min(abs(q), abs(book[0][0]))
                old_q, old_p = book[0]
                pnl += take * (price - old_p) if old_q > 0 else take * (old_p - price)
                book[0][0] += -take if old_q > 0 else take
                q += -take if q > 0 else take
                if not book[0][0]:
                    book.pop(0)
            if q:
                book.append([q, price])
            d[n.segment] += pnl
    open_pos = {c: b for c, b in lots.items() if b}
    for c, b in open_pos.items():
        warn.append(f"open at the last note: {c} {sum(x[0] for x in b):+g}")
    return dict(days), open_pos, warn


def load_all(folder: Path | None = None, account: str | None = None) -> list[Note]:
    pw = pan()
    out = []
    for f in sorted((folder or NOTES).glob("*.pdf")):
        n = parse(note_text(f, pw))
        if account is None or n.account == account:
            out.append(n)
    return out


def to_ledger(days: dict, path: Path | None = None) -> int:
    from core import account_pnl
    stored = 0
    for d, v in sorted(days.items()):
        charges = round(v["charges_fo"] + v["charges_mcx"], 2)
        gross = round(v["fo"] + v["mcx"], 2)
        stored += account_pnl.put(d.isoformat(), {
            "net": round(gross - charges, 2), "gross": gross, "charges": charges,
            "fo": round(v["fo"] - v["charges_fo"], 2), "mcx": round(v["mcx"] - v["charges_mcx"], 2),
            "source": "contract_note"}, path)
    return stored
