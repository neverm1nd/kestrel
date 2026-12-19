"""
Risk Manager — The gatekeeper of your capital.

No trade enters without passing through here.
No position stays open beyond its limits.
This module enforces every rule in your trading plan.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from core.db import connect as db_connect
from datetime import datetime, timedelta
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "data" / "journal.db"
CONFIG_PATH = Path(__file__).parent.parent / "config" / "trading_plan.yaml"
LOCK_FILE = Path(__file__).parent.parent / "data" / "trading_lock.json"
OVERRIDE_FILE = Path(__file__).parent.parent / "data" / "risk_override.json"
LOCK_LOG = Path(__file__).parent.parent / "data" / "risk_events.log"
PAUSE_FILE = Path(__file__).parent.parent / "data" / "drawdown_pause.json"
STAND_ASIDE_EVENTS = ("budget", "election")   # days that swung 2-6x normal (research/day_type.py)



def _inr_signed(v: float) -> str:
    from core.kite_funds import inr_signed
    return inr_signed(v)


class RiskManager:
    """
    Enforces all risk rules from the trading plan.

    Usage:
        rm = RiskManager()

        # Before any trade
        check = rm.can_trade()
        if not check["allowed"]:
            print(f"BLOCKED: {check['reason']}")

        # Check specific trade
        ok = rm.validate_trade(strategy="short_strangle", risk_inr=8000, lots=1)
    """

    def __init__(self, config_path: str | None = None) -> None:
        path = Path(config_path) if config_path else CONFIG_PATH
        with open(path, encoding="utf-8") as f:
            self._config = yaml.safe_load(f)
        self._risk = self._config["risk"]
        self._capital = self._config["account"]["capital_allocated"]
        self.live_pnl_provider = None  # set by the app: returns Kite's day P&L, or None
        self.live_capital_provider = None  # set by the app: returns Kite's available margin, or None
        self._pct = {k: float(v) for k, v in (self._risk.get("loss_limits_pct") or {}).items()}
        self.limit_basis: dict[str, float] = {}
        if OVERRIDE_FILE.exists():
            try:
                ov = json.loads(OVERRIDE_FILE.read_text(encoding="utf-8"))
                if "max_daily_loss_pct" in ov and self._pct:
                    self._pct["daily"] = float(ov["max_daily_loss_pct"])
                elif "max_daily_loss_inr" in ov and not self._pct:
                    self._risk["max_daily_loss_inr"] = float(ov["max_daily_loss_inr"])
            except Exception as e:
                logger.warning(f"Ignoring unreadable risk override: {e}")
        self._init_db()
        self.refresh_limits()

    def _period_starts(self) -> dict[str, str]:
        now = datetime.now()
        return {"daily": now.strftime("%Y-%m-%d"),
                "weekly": (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d"),
                "monthly": now.replace(day=1).strftime("%Y-%m-%d")}

    def refresh_limits(self) -> dict:
        """Loss limits as a % of the account value when each period began (risk.loss_limits_pct), so they
        move with the account. Without a recorded account value, the rupee limits in the plan stay."""
        if not getattr(self, "_pct", None):
            return {}
        from core import account_pnl
        starts = self._period_starts()
        for period, pct in self._pct.items():
            base = account_pnl.base_value(starts.get(period, ""), getattr(self, "value_path", None))
            if base:
                self._risk[f"max_{period}_loss_inr"] = round(pct / 100 * base)
                self.limit_basis[period] = base
        return self.limit_basis

    def _init_db(self) -> None:
        """Ensure journal DB and tables exist."""
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        # One schema for trades: the journal's. (A separate, shorter table here used to win the race at
        # startup and made every journal insert fail.)
        from core.trade_journal import TradeJournal
        TradeJournal(str(DB_PATH))
        conn = db_connect(DB_PATH)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_pnl (
                date TEXT PRIMARY KEY,
                pnl REAL DEFAULT 0,
                trades_count INTEGER DEFAULT 0,
                limit_hit INTEGER DEFAULT 0
            )
        """)
        conn.commit()
        conn.close()

    # ── Core Gate: Can I Trade? ──────────────────────────────────

    # ── Daily loss lock and adjustable limit ─────────────────────

    def _today(self) -> str:
        return datetime.now().strftime("%Y-%m-%d")

    def _log_event(self, event: str, **fields) -> None:
        LOCK_LOG.parent.mkdir(parents=True, exist_ok=True)
        line = {"at": datetime.now().isoformat(timespec="seconds"), "event": event, **fields}
        with open(LOCK_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")

    def _lock_active(self) -> bool:
        try:
            return json.loads(LOCK_FILE.read_text(encoding="utf-8")).get("date") == self._today()
        except Exception:
            return False

    def _engage_lock(self, daily: float, limit: float) -> None:
        if self._lock_active():
            return
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOCK_FILE.write_text(json.dumps({"date": self._today(), "loss": round(daily, 2), "limit": limit}), encoding="utf-8")
        self._log_event("lock_engaged", loss=round(daily, 2), limit=limit)
        logger.warning(f"Daily loss lock engaged: loss {daily:,.0f} vs limit {limit:,.0f}")

    # ── Discipline: cooldown, drawdown pause and size, event days ──

    def _loss_streak_today(self) -> int:
        """Losing trades in a row among those closed today (latest first)."""
        conn = db_connect(DB_PATH)
        rows = conn.execute(
            "SELECT pnl_net FROM trades WHERE status IN ('exited', 'expired') AND substr(exit_ts, 1, 10) = ? "
            "ORDER BY exit_ts DESC", (self._today(),)).fetchall()
        conn.close()
        n = 0
        for (pnl,) in rows:
            if (pnl or 0) < 0:
                n += 1
            else:
                break
        return n

    def _dd_levels(self) -> tuple[float, float, float]:
        """Drawdown levels (% below the account's best): pause, half risk, stop (risk.drawdown_levels_pct)."""
        lv = self._risk.get("drawdown_levels_pct") or {}
        return float(lv.get("pause", 10)), float(lv.get("half", 15)), float(lv.get("stop", 20))

    def _pause_days(self) -> int:
        return int(self._risk.get("drawdown_pause_days", 3))

    def _drawdown_pause(self, dd: float) -> str | None:
        """Drawdown at the pause level: no new trades for the next few trading days, once per drawdown (it
        resets when the drawdown recovers below that level). Returns the date the pause ends, or None."""
        if not self._risk.get("drawdown_pause_10pct", True):
            return None
        try:
            st = json.loads(PAUSE_FILE.read_text(encoding="utf-8"))
        except Exception:
            st = {}
        if dd < self._dd_levels()[0]:
            if st:
                PAUSE_FILE.unlink(missing_ok=True)
            return None
        if not st:
            d, left = datetime.now().date(), self._pause_days()
            while left > 0:
                d += timedelta(days=1)
                if d.weekday() < 5:
                    left -= 1
            st = {"since": self._today(), "until": d.isoformat(), "drawdown_pct": round(dd, 1)}
            PAUSE_FILE.parent.mkdir(parents=True, exist_ok=True)
            PAUSE_FILE.write_text(json.dumps(st), encoding="utf-8")
            self._log_event("drawdown_pause", **st)
        return st["until"] if self._today() < st["until"] else None

    def _stand_aside_today(self) -> list[str]:
        try:
            from core import events
            return [k for k in events.events_for(datetime.now().date()) if k in STAND_ASIDE_EVENTS]
        except Exception as e:
            logger.warning(f"Event calendar unavailable: {e}")
            return []

    def discipline(self, weekly: float | None = None, monthly: float | None = None, dd: float | None = None) -> dict:
        """Discipline rules beyond the loss limits: blocks (reason per rule) and a size factor (1, 0.5)."""
        self.refresh_limits()
        blocks: dict[str, str] = {}
        streak = self._loss_streak_today()
        cool = int(self._risk.get("cooldown_after_losses", 2))
        if cool and streak >= cool:
            blocks["cooldown"] = (f"{streak} losing trades in a row today: cooldown, no new trades until "
                                  "tomorrow (no revenge trading).")
        dd = self._get_drawdown_pct() if dd is None else dd
        until = self._drawdown_pause(dd)
        if until:
            blocks["drawdown_pause"] = f"{dd:.1f}% drawdown: trading paused until {until}."
        events = self._stand_aside_today()
        if events:
            from core.events import describe
            blocks["event"] = f"{describe(events)} today: such days swing 2-6x normal. Standing aside."
        factor, why = 1.0, []
        pause_at, half_at, stop_at = self._dd_levels()
        if dd > pause_at and self._risk.get("drawdown_half_size_15pct", True):
            # smooth: full risk at the pause level, half at the half level, never below a quarter
            factor = max(0.25, min(1.0, 1 - 0.5 * (dd - pause_at) / max(half_at - pause_at, 0.01)))
            why = why + [f"{dd:.1f}% drawdown"]
        weekly = self._get_weekly_pnl() if weekly is None else weekly
        monthly = self._get_monthly_pnl() if monthly is None else monthly
        frac = float(self._risk.get("half_size_at_limit_share", 0.5))
        if weekly <= -frac * self._risk.get("max_weekly_loss_inr", float("inf")):
            factor, why = min(factor, 0.5), why + [f"week ₹{weekly:+,.0f}"]
        if monthly <= -frac * self._risk.get("max_monthly_loss_inr", float("inf")):
            factor, why = min(factor, 0.5), why + [f"month ₹{monthly:+,.0f}"]
        factor = round(factor, 2)
        return {"blocks": blocks, "size_factor": factor,
                "size_reason": (f"risk cut to {factor:.0%}: " + ", ".join(why)) if why else "", "loss_streak": streak,
                "drawdown_pct": dd}

    def sized_lots(self, lots: int) -> tuple[int, str]:
        """Lots after the size step-down (multi-lot trades). Picks apply the factor to the rupee budget
        instead, so a 1-lot trade gets a narrower spread (scanner.trade_quality.size_position)."""
        d = self.discipline()
        if d["size_factor"] >= 1:
            return lots, ""
        return int(lots * d["size_factor"]), d["size_reason"]

    def manual_stop(self) -> None:
        """Lock new entries for today from outside (Telegram /stop). Unlocking stays on the dashboard."""
        LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOCK_FILE.write_text(json.dumps({"date": self._today(), "manual": True}), encoding="utf-8")
        self._log_event("manual_stop")

    def _entry_after(self) -> str:
        """Earliest entry time from the trading plan (risk.entry_after, "HH:MM"), default 11:00."""
        v = str(self._risk.get("entry_after") or "11:00").strip()
        return v if len(v) == 5 and v[2] == ":" else "11:00"

    def set_daily_loss_limit(self, value: float) -> dict:
        value = float(value)
        if not 1000 <= value <= 1_000_000:
            raise ValueError("Daily loss limit must be between ₹1,000 and ₹10,00,000")
        old = self._risk["max_daily_loss_inr"]
        self._risk["max_daily_loss_inr"] = value
        OVERRIDE_FILE.parent.mkdir(parents=True, exist_ok=True)
        rec = {"max_daily_loss_inr": value, "set_at": datetime.now().isoformat(timespec="seconds")}
        base = self.refresh_limits().get("daily") if getattr(self, "_pct", None) else None
        if base:                          # store it as a % of the account so it keeps moving with it
            self._pct["daily"] = value / base * 100
            rec["max_daily_loss_pct"] = round(self._pct["daily"], 4)
            self._risk["max_daily_loss_inr"] = value
        OVERRIDE_FILE.write_text(json.dumps(rec), encoding="utf-8")
        self._log_event("limit_changed", old=old, new=value)
        daily = self._get_daily_pnl()
        if self._lock_active() and daily > -value:
            LOCK_FILE.unlink(missing_ok=True)
            self._log_event("lock_released", daily=round(daily, 2), limit=value)
        return {"limit": value, "previous": old, "daily_pnl": daily, "lock_active": self._lock_active()}

    def can_trade(self) -> dict:
        """
        Master check: should you be trading right now?
        Returns {"allowed": bool, "reason": str, "checks": [...]}
        """
        self.refresh_limits()
        checks = []
        blocked = False
        reason = ""

        # 1. Daily loss limit (realised + unrealised). Once hit, new entries stay locked for the day.
        daily = self._get_daily_pnl()
        max_daily = self._risk["max_daily_loss_inr"]
        loss_hit = daily <= -max_daily
        if loss_hit:
            self._engage_lock(daily, max_daily)
        locked = self._lock_active()
        if loss_hit or locked:
            blocked = True
            reason = (f"Daily loss limit reached: ₹{abs(daily):,.0f} lost (limit ₹{max_daily:,.0f}). "
                      "New entries are locked for today. Exits are still allowed.")
        checks.append({
            "rule": "Daily loss limit",
            "passed": not (loss_hit or locked),
            "value": _inr_signed(daily),
            "limit": _inr_signed(-abs(max_daily)),
        })

        # 2. Daily trade count
        daily_count = self._get_daily_trade_count()
        max_trades = self._risk["max_trades_per_day"]
        if daily_count >= max_trades:
            blocked = True
            reason = reason or f"Max daily trades reached: {daily_count}/{max_trades}"
        checks.append({
            "rule": "Max trades per day",
            "passed": daily_count < max_trades,
            "value": str(daily_count),
            "limit": str(max_trades),
        })

        # 3. Weekly loss limit
        weekly = self._get_weekly_pnl()
        max_weekly = self._risk["max_weekly_loss_inr"]
        if weekly <= -max_weekly:
            blocked = True
            reason = reason or f"Weekly loss limit hit: ₹{abs(weekly):,.0f}"
        checks.append({
            "rule": "Weekly loss limit",
            "passed": weekly > -max_weekly,
            "value": f"₹{weekly:+,.0f}",
            "limit": f"-₹{max_weekly:,.0f}",
        })

        # 4. Monthly loss limit
        monthly = self._get_monthly_pnl()
        max_monthly = self._risk["max_monthly_loss_inr"]
        if monthly <= -max_monthly:
            blocked = True
            reason = reason or f"Monthly loss limit hit: ₹{abs(monthly):,.0f}"
        checks.append({
            "rule": "Monthly loss limit",
            "passed": monthly > -max_monthly,
            "value": f"₹{monthly:+,.0f}",
            "limit": f"-₹{max_monthly:,.0f}",
        })

        # 5. Open positions
        open_pos = self._get_open_positions_count()
        max_pos = self._risk["max_open_positions"]
        if open_pos >= max_pos:
            blocked = True
            reason = reason or f"Max open positions reached: {open_pos}/{max_pos}"
        checks.append({
            "rule": "Max open positions",
            "passed": open_pos < max_pos,
            "value": str(open_pos),
            "limit": str(max_pos),
        })

        # 6. Drawdown circuit breakers
        dd = self._get_drawdown_pct()
        pause_at, half_at, stop_at = self._dd_levels()
        if dd >= stop_at:
            blocked = True
            reason = reason or f"{stop_at:g}% drawdown circuit breaker: {dd:.1f}% drawdown"
        elif dd >= half_at:
            checks.append({
                "rule": f"{half_at:g}% drawdown — half size",
                "passed": True,
                "value": f"{dd:.1f}%",
                "limit": f"{half_at:g}%",
                "warning": "Position sizes should be halved",
            })
        elif dd >= pause_at:
            checks.append({
                "rule": f"{pause_at:g}% drawdown — pause",
                "passed": True,
                "value": f"{dd:.1f}%",
                "limit": f"{pause_at:g}%",
                "warning": f"{self._pause_days()}-day trading pause",
            })

        # 7. Discipline: cooldown after losses, drawdown pause, event days
        disc = self.discipline(weekly, monthly, dd)
        for rule, why in disc["blocks"].items():
            blocked = True
            reason = reason or why
            checks.append({"rule": {"cooldown": "Cooldown after losses", "drawdown_pause": "Drawdown pause",
                                    "event": "Event day: stand aside"}[rule], "passed": False, "value": why,
                           "limit": ""})
        if disc["size_factor"] < 1:
            checks.append({"rule": "Size step-down", "passed": True, "value": disc["size_reason"],
                           "limit": "", "warning": "Risk per trade reduced: narrower spreads only"})

        # 7b. Loss-streak pause: N losing trades in a row pause new proposals for H hours from the last loss.
        streak_until = self.streak_status()
        checks.append({"rule": "Loss-streak pause", "passed": streak_until is None,
                       "value": "paused until " + streak_until.strftime("%d-%b %H:%M") if streak_until else "none",
                       "limit": f"{self._streak_cfg()[0]} losses in a row"})
        if streak_until:
            blocked = True
            reason = reason or (f"Loss-streak pause: {self._streak_cfg()[0]} losing trades in a row. "
                                f"New proposals paused until {streak_until.strftime('%d-%b %H:%M')}.")

        # 8. Market hours: new entries only. Stop-loss, targets and manual exits never pass through this gate.
        now = datetime.now()
        mins = now.hour * 60 + now.minute
        if now.weekday() >= 5:
            blocked = True
            reason = reason or "Markets closed (weekend)"
        elif mins < 9 * 60 + 15:
            blocked = True
            reason = reason or "Pre-market: no new entries before 09:15 IST"
        elif mins < 9 * 60 + 25:
            blocked = True
            reason = reason or "Opening-range lockout 09:15-09:25 IST: new entries open at 09:25"
        elif mins > 15 * 60 + 15 and mins < 15 * 60 + 30:
            blocked = True
            reason = reason or "Late-session cutoff 15:15-15:30 IST: no new entries"
        elif mins >= 15 * 60 + 30:
            blocked = True
            reason = reason or "Markets closed for the day: no new entries"
        elif now.strftime("%H:%M") < self._entry_after():
            checks.append({
                "rule": "No early entries",
                "passed": False,
                "value": now.strftime("%H:%M"),
                "limit": self._entry_after(),
                "warning": f"Trading plan says wait until {self._entry_after()}",
            })

        return {
            "allowed": not blocked,
            "reason": reason if blocked else "All checks passed",
            "checks": checks,
            "risk_state": {
                "daily_pnl": daily,
                "weekly_pnl": weekly,
                "monthly_pnl": monthly,
                "open_positions": open_pos,
                "drawdown_pct": dd,
                "daily_trades": daily_count,
            },
        }

    # ── Validate Specific Trade ──────────────────────────────────

    def validate_trade(
        self,
        strategy: str,
        risk_inr: float,
        lots: int,
        margin_required: float = 0,
        direction: str = "neutral",
    ) -> dict:
        """
        Validate a specific trade against risk rules.
        Returns {"valid": bool, "issues": [...]}
        """
        issues = []

        # Event blackout (24h around high-impact events): short-gamma structures are blocked, and every other
        # position is sized at half.
        from core import event_blackout as eb
        blackout = eb.today_status()
        blocked = eb.strategy_blocked(strategy, blackout)
        if blocked:
            issues.append(blocked)

        # Per-trade risk limit: the same figures the engine sizes to (capital mode and drawdown scaling).
        max_risk_inr = self.max_risk_per_trade_inr() * blackout["size_multiplier"]
        max_risk_pct = self.current_risk_pct() * blackout["size_multiplier"]
        risk_pct = (risk_inr / self.effective_capital()) * 100

        if risk_inr > max_risk_inr:
            issues.append(
                f"Risk ₹{risk_inr:,.0f} exceeds per-trade limit ₹{max_risk_inr:,.0f}"
            )
        if risk_pct > max_risk_pct:
            issues.append(
                f"Risk {risk_pct:.1f}% exceeds {max_risk_pct}% per-trade limit"
            )

        # Lot limit
        max_lots = self._risk["max_lots_per_position"]
        if lots > max_lots:
            issues.append(f"Lots ({lots}) exceed max ({max_lots})")

        # Capital in use
        if margin_required > 0:
            current_margin = self._get_total_margin_used()
            projected = current_margin + margin_required
            max_capital_pct = self._risk["max_capital_in_use_pct"]
            projected_pct = (projected / self._capital) * 100
            if projected_pct > max_capital_pct:
                issues.append(
                    f"Margin usage would be {projected_pct:.0f}% "
                    f"(limit: {max_capital_pct}%)"
                )

        # Direction correlation
        if direction != "neutral":
            same_dir = self._count_same_direction(direction)
            max_same = self._risk["max_same_direction_positions"]
            if same_dir >= max_same:
                issues.append(
                    f"Already {same_dir} {direction} positions "
                    f"(max: {max_same})"
                )

        # Drawdown-based size adjustment
        dd = self._get_drawdown_pct()
        size_warning = ""
        pause_at, half_at, _ = self._dd_levels()
        if dd >= half_at:
            size_warning = f"{half_at:g}%+ drawdown — position size should be halved"
        elif dd >= pause_at:
            size_warning = f"{pause_at:g}%+ drawdown — consider reducing size"

        return {
            "valid": len(issues) == 0,
            "issues": issues,
            "risk_per_trade_inr": risk_inr,
            "risk_per_trade_pct": risk_pct,
            "size_warning": size_warning,
        }

    # ── Entry Checklist ──────────────────────────────────────────

    def run_checklist(
        self,
        regime: str,
        strategy: str,
        vix: float,
        risk_inr: float,
        time_now: datetime | None = None,
        upcoming_events: list[str] | None = None,
        bid_ask_spread_pct: float = 0,
    ) -> dict:
        """
        Run the full entry checklist from the trading plan.
        Returns {"passed": bool, "items": [...], "blocked_reason": str}
        """
        now = time_now or datetime.now()
        events = upcoming_events or []
        items = []

        # 1. Checked VIX / regime
        items.append({
            "rule": "Checked India VIX and determined regime",
            "passed": bool(regime),
            "detail": f"VIX: {vix:.2f}, Regime: {regime}",
        })

        # 2. Strategy from playbook
        valid_strategies = [s.value for s in __import__('core.models', fromlist=['StrategyName']).StrategyName]
        in_playbook = strategy in valid_strategies
        items.append({
            "rule": "Strategy from playbook (not gut feeling)",
            "passed": in_playbook,
            "detail": f"Strategy: {strategy}",
        })

        # 3. Risk within the per-trade percentage (1% normally, 0.5% after a 2% monthly drawdown)
        risk_pct = (risk_inr / self.effective_capital()) * 100
        cur_pct = self.current_risk_pct()
        items.append({
            "rule": f"Risk per trade < {cur_pct:g}% of capital",
            "passed": risk_pct <= cur_pct,
            "detail": f"Risk: {risk_pct:.1f}% (₹{risk_inr:,.0f})",
        })

        # 4. No major events
        has_events = len(events) > 0
        items.append({
            "rule": "No major event in next 2 trading days",
            "passed": not has_events,
            "detail": f"Events: {', '.join(events)}" if events else "No events",
        })

        # 5. Not at max positions
        can = self.can_trade()
        items.append({
            "rule": "Not at max open positions",
            "passed": can["risk_state"]["open_positions"] < self._risk["max_open_positions"],
            "detail": f"Open: {can['risk_state']['open_positions']}/{self._risk['max_open_positions']}",
        })

        # 6. Not at loss limits
        items.append({
            "rule": "Not at daily/weekly/monthly loss limit",
            "passed": can["allowed"] or "loss limit" not in can.get("reason", ""),
            "detail": f"Daily: ₹{can['risk_state']['daily_pnl']:+,.0f}",
        })

        # 7. After the plan's entry time
        after_11 = now.strftime("%H:%M") >= self._entry_after()
        items.append({
            "rule": f"Entry after {self._entry_after()} IST",
            "passed": after_11,
            "detail": f"Current time: {now.strftime('%H:%M')}",
        })

        # 8. Bid-ask spread
        spread_ok = bid_ask_spread_pct < 2.0
        items.append({
            "rule": "Bid-ask spread < 2%",
            "passed": spread_ok,
            "detail": f"Spread: {bid_ask_spread_pct:.1f}%",
        })

        all_passed = all(item["passed"] for item in items)
        blocked = ""
        if not all_passed:
            failed = [i["rule"] for i in items if not i["passed"]]
            blocked = f"Failed: {', '.join(failed)}"

        return {
            "passed": all_passed,
            "items": items,
            "blocked_reason": blocked,
        }

    # ── Position Size Calculator ─────────────────────────────────

    def calculate_position_size(
        self,
        premium_per_lot: float,
        lot_size: int,
        strategy: str,
        vix: float,
    ) -> dict:
        """
        Calculate how many lots to trade based on risk rules.
        """
        if self._risk.get("capital_mode") == "live_kite_margin":
            max_risk = self.max_risk_per_trade_inr()
        else:
            max_risk = min(
                self._risk["max_risk_per_trade_inr"],
                self._capital * self._risk["max_risk_per_trade_pct"] / 100,
            )

        # Event blackout: half size inside the 24h window around high-impact events.
        from core import event_blackout as eb
        max_risk *= eb.today_status()["size_multiplier"]

        # Regime-based size multiplier
        regime_mult = 1.0
        regimes = self._config["regimes"]
        if vix < regimes["low_volatility"]["india_vix_range"][1]:
            regime_mult = regimes["low_volatility"]["position_size_multiplier"]
        elif vix < regimes["normal_volatility"]["india_vix_range"][1]:
            regime_mult = regimes["normal_volatility"]["position_size_multiplier"]
        elif vix < regimes["high_volatility"]["india_vix_range"][1]:
            regime_mult = regimes["high_volatility"]["position_size_multiplier"]
        else:
            regime_mult = regimes["extreme_volatility"]["position_size_multiplier"]

        # Drawdown-based adjustment
        dd = self._get_drawdown_pct()
        dd_mult = 1.0
        pause_at, half_at, _ = self._dd_levels()
        if dd >= half_at:
            dd_mult = 0.5
        elif dd >= pause_at:
            dd_mult = 0.75

        adjusted_max_risk = max_risk * regime_mult * dd_mult
        risk_per_lot = premium_per_lot * lot_size  # For sold options

        if risk_per_lot <= 0:
            return {"lots": 1, "risk_inr": 0, "detail": "Cannot calculate"}

        lots = int(adjusted_max_risk / risk_per_lot)
        lots = max(1, min(lots, self._risk["max_lots_per_position"]))

        return {
            "lots": lots,
            "risk_inr": lots * risk_per_lot,
            "risk_pct": (lots * risk_per_lot / self._capital) * 100,
            "max_risk_allowed": adjusted_max_risk,
            "regime_multiplier": regime_mult,
            "drawdown_multiplier": dd_mult,
        }

    # ── Database Helpers ─────────────────────────────────────────

    def _get_daily_pnl(self) -> float:
        import time
        from core import risk_health
        if self.live_pnl_provider:
            try:
                live = self.live_pnl_provider()
                if live is not None:
                    risk_health.record_ok(time.time())
                    return float(live)
                risk_health.record_fail("Kite not connected")
            except Exception as e:
                risk_health.record_fail(e)
                logger.warning(f"Live P&L unavailable, using journal: {e}")
        today = datetime.now().strftime("%Y-%m-%d")
        conn = db_connect(DB_PATH)
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl_net), 0) FROM trades WHERE trade_date = ?",
            (today,),
        ).fetchone()
        conn.close()
        return row[0] if row else 0

    def _get_daily_trade_count(self) -> int:
        """Trades dated today by the IST trading calendar (not the server clock), so the count resets each morning."""
        from zoneinfo import ZoneInfo
        today = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d")
        conn = db_connect(DB_PATH)
        row = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE trade_date = ? AND status NOT IN ('cancelled', 'planned')",
            (today,),
        ).fetchone()
        conn.close()
        return row[0] if row else 0

    ledger_path = None          # core.account_pnl ledger (tests point this elsewhere)
    value_path = None           # latest account value file

    def _journal_by_day(self, start: str = "", end: str = "9999") -> dict[str, float]:
        conn = db_connect(DB_PATH)
        rows = conn.execute(
            "SELECT substr(exit_ts, 1, 10), COALESCE(SUM(pnl_net), 0) FROM trades WHERE status IN ('exited', 'expired') "
            "AND substr(exit_ts, 1, 10) >= ? AND substr(exit_ts, 1, 10) < ? GROUP BY 1",
            (start, end),
        ).fetchall()
        conn.close()
        return {d: float(v or 0) for d, v in rows if d}

    def daily_pnl_series(self, start: str = "", end: str = "9999") -> dict[str, float]:
        """Closed days' P&L: the whole-account ledger (core.account_pnl) where it has the day, else
        Kestrel's journal (its own trades only)."""
        from core import account_pnl
        out = self._journal_by_day(start, end)
        out.update(account_pnl.between(start or "0000", end, self.ledger_path))
        return dict(sorted(out.items()))

    def _closed_pnl_between(self, start: str, end: str) -> float:
        """P&L of days in [start, end): whole account where recorded, else Kestrel's journal."""
        return sum(self.daily_pnl_series(start, end).values())

    def _get_weekly_pnl(self) -> float:
        """Trades closed earlier this week (by exit date) plus today's P&L (Kite's, when connected)."""
        monday = (datetime.now() - timedelta(days=datetime.now().weekday())).strftime("%Y-%m-%d")
        return self._closed_pnl_between(monday, self._today()) + self._get_daily_pnl()

    # ── Capital, sizing and the loss-streak pause ────────────────

    def effective_capital(self) -> float:
        """Capital the rules size against. In live_kite_margin mode: Kite's available margin, capped at
        max_allocated_capital. If Kite is not connected, the configured capital (the smaller figure)."""
        cfg = float(self._config["account"]["capital_allocated"])
        if self._risk.get("capital_mode") != "live_kite_margin":
            return cfg
        cap = float(self._risk.get("max_allocated_capital", cfg))
        live = None
        if self.live_capital_provider:
            try:
                live = self.live_capital_provider()
            except Exception:
                live = None
        base = live if live and live > 0 else cfg
        return min(base, cap)

    def monthly_drawdown_pct(self) -> float:
        """This month's loss as a percent of capital. Measured against the effective capital; the
        month's starting figure is not stored yet."""
        from scanner import risk_scaling as rs
        return rs.monthly_drawdown_pct(self._get_monthly_pnl(), self.effective_capital())

    def current_risk_pct(self) -> float:
        """Per-trade risk in percent of capital now: base, or scaled after a 2% monthly drawdown. In config
        mode, the configured max_risk_per_trade_pct."""
        if self._risk.get("capital_mode") != "live_kite_margin":
            return float(self._risk["max_risk_per_trade_pct"])
        from scanner import risk_scaling as rs
        return rs.risk_pct(self.monthly_drawdown_pct(),
                           base=float(self._risk.get("base_risk_pct", rs.BASE_RISK_PCT)),
                           scaled=float(self._risk.get("scaled_risk_pct", rs.SCALED_RISK_PCT)),
                           at=float(self._risk.get("drawdown_scale_at_pct", rs.DD_SCALE_AT)))

    def max_risk_per_trade_inr(self) -> float:
        """Max loss per new trade: base_risk_pct of capital, or scaled_risk_pct while the month is down more
        than drawdown_scale_at_pct. In config mode, the fixed INR cap."""
        if self._risk.get("capital_mode") != "live_kite_margin":
            return float(self._risk.get("max_risk_per_trade_inr", 10000))
        return self.effective_capital() * self.current_risk_pct() / 100

    def _streak_cfg(self) -> tuple[int, int]:
        cfg = self._risk.get("loss_streak_pause") or {}
        return int(cfg.get("streak", 3)), int(cfg.get("hours", 24))

    def _closed_trades(self, limit: int = 20) -> list[tuple[datetime, float]]:
        """Recent closed trades from the journal: (exit time, net P&L), newest last."""
        conn = db_connect(DB_PATH)
        try:
            rows = conn.execute(
                "SELECT exit_ts, pnl_net FROM trades WHERE status = 'exited' AND exit_ts IS NOT NULL "
                "AND exit_ts != '' ORDER BY exit_ts DESC LIMIT ?", (limit,)).fetchall()
        finally:
            conn.close()
        out = []
        for ts, pnl in rows:
            try:
                out.append((datetime.fromisoformat(str(ts)), float(pnl or 0)))
            except ValueError:
                continue
        return sorted(out, key=lambda t: t[0])

    def streak_status(self) -> datetime | None:
        """When the loss-streak pause ends, or None if no pause is on."""
        from scanner import risk_scaling as rs
        streak, hours = self._streak_cfg()
        return rs.streak_pause_until(self._closed_trades(), datetime.now(), streak=streak, hours=hours)

    def _get_monthly_pnl(self) -> float:
        first = datetime.now().replace(day=1).strftime("%Y-%m-%d")
        return self._closed_pnl_between(first, self._today()) + self._get_daily_pnl()

    def _get_open_positions_count(self) -> int:
        conn = db_connect(DB_PATH)
        row = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE status IN ('entered', 'partial')",
        ).fetchone()
        conn.close()
        return row[0] if row else 0

    def _get_total_margin_used(self) -> float:
        conn = db_connect(DB_PATH)
        row = conn.execute(
            "SELECT COALESCE(SUM(margin_used), 0) FROM trades WHERE status IN ('entered', 'partial')",
        ).fetchone()
        conn.close()
        return row[0] if row else 0

    def _count_same_direction(self, direction: str) -> int:
        conn = db_connect(DB_PATH)
        row = conn.execute(
            "SELECT COUNT(*) FROM trades WHERE status IN ('entered', 'partial') AND direction = ?",
            (direction,),
        ).fetchone()
        conn.close()
        return row[0] if row else 0

    def _get_drawdown_pct(self) -> float:
        """Current drawdown: how far closed-trade equity is below its best level so far (not the worst
        drawdown ever, which would block trading for good after one bad patch)."""
        from core import account_pnl
        if account_pnl.load(self.ledger_path):
            # whole-account basis: measured against the account's value (Kite funds), not capital_allocated
            pct = account_pnl.drawdown_pct(self.daily_pnl_series(), account_pnl.account_value(self.value_path))
            if pct is not None:
                return pct
        rows = [(v,) for v in self.daily_pnl_series().values()]
        if not rows:
            return 0

        cumulative = 0.0
        peak = 0.0
        for (pnl,) in rows:
            cumulative += pnl or 0
            peak = max(peak, cumulative)
        return ((peak - cumulative) / self._capital) * 100 if self._capital > 0 else 0

    def get_risk_state(self) -> dict:
        """Full risk state summary."""
        self.refresh_limits()
        return {
            "daily_pnl": self._get_daily_pnl(),
            "daily_trades": self._get_daily_trade_count(),
            "weekly_pnl": self._get_weekly_pnl(),
            "monthly_pnl": self._get_monthly_pnl(),
            "open_positions": self._get_open_positions_count(),
            "margin_used": self._get_total_margin_used(),
            "drawdown_pct": self._get_drawdown_pct(),
            "capital": self._capital,
        }
