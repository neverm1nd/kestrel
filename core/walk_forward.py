"""Walk-forward validation: pass / kill / wait verdict for a structure, from settled trades in time order.

Pure functions. Nothing here reads a database or places an order. The caller passes settled trades,
each with the day it closed, the P&L after charges, and the max loss the trade was sized for.

Rules (docs/expiry-defined-risk.md, section 7, "proposed" values):
- Judge only out-of-sample trades: the trades in each test window, after the window that tuned them.
- Wait until at least MIN_TRADES out-of-sample trades exist.
- Pass: out-of-sample expectancy after costs is positive, and no single loss exceeds the size cap.
- Kill: at MIN_TRADES or more out-of-sample trades, the pass rule still fails.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

MIN_TRADES = 20            # proposed, section 7
TRAIN_DAYS = 60            # proposed window lengths; the owner can change them
TEST_DAYS = 20


@dataclass(frozen=True)
class Trade:
    day: date              # close day
    pnl: float             # P&L after brokerage, STT and other charges, in rupees
    max_loss: float        # the loss the trade was sized for (positive number)


def windows(trades: list[Trade], train_days: int = TRAIN_DAYS, test_days: int = TEST_DAYS):
    """Yield (train_trades, test_trades) pairs, rolling forward by one test window each time."""
    if not trades:
        return
    ordered = sorted(trades, key=lambda t: t.day)
    start = ordered[0].day
    last = ordered[-1].day
    cursor = start + timedelta(days=train_days)
    while cursor <= last:
        train_end = cursor
        test_end = cursor + timedelta(days=test_days)
        train = [t for t in ordered if start <= t.day < train_end]
        test = [t for t in ordered if train_end <= t.day < test_end]
        if test:
            yield train, test
        cursor = test_end


def out_of_sample(trades: list[Trade], train_days: int = TRAIN_DAYS,
                  test_days: int = TEST_DAYS) -> list[Trade]:
    out: list[Trade] = []
    for _, test in windows(trades, train_days, test_days):
        out.extend(test)
    return out


def expectancy(trades: list[Trade]) -> float | None:
    if not trades:
        return None
    return sum(t.pnl for t in trades) / len(trades)


def verdict(trades: list[Trade], size_cap: float, min_trades: int = MIN_TRADES,
            train_days: int = TRAIN_DAYS, test_days: int = TEST_DAYS) -> dict:
    """Return the verdict and the numbers behind it, for the forward log and the owner."""
    oos = out_of_sample(trades, train_days, test_days)
    exp = expectancy(oos)
    worst_loss = max((t.max_loss for t in oos if t.pnl < 0), default=0.0)
    worst_realised = max((-t.pnl for t in oos if t.pnl < 0), default=0.0)
    cap_ok = worst_realised <= size_cap
    passes = exp is not None and exp > 0 and cap_ok

    if len(oos) < min_trades:
        status = "wait"
        why = f"{len(oos)} of {min_trades} out-of-sample trades; no judgement yet"
    elif passes:
        status = "pass"
        why = "positive out-of-sample expectancy after costs, and no loss above the size cap"
    else:
        status = "kill"
        reasons = []
        if exp is None or exp <= 0:
            reasons.append("out-of-sample expectancy after costs is not positive")
        if not cap_ok:
            reasons.append(f"a loss of Rs {worst_realised:,.0f} exceeded the cap of Rs {size_cap:,.0f}")
        why = "; ".join(reasons)

    return {
        "status": status,
        "why": why,
        "out_of_sample_trades": len(oos),
        "expectancy_after_costs": exp,
        "worst_realised_loss": worst_realised,
        "worst_sized_loss": worst_loss,
    }
