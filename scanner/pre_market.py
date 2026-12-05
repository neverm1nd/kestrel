"""
Pre-Market Scanner — Your morning routine, automated.

Runs at 9:00 AM IST before market open. Gives you:
1. Global cues (SGX Nifty, US futures, Asia markets)
2. India VIX → Market regime
3. Economic calendar / events
4. Open positions review
5. Suggested strategies for the day
6. Risk state check
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import yaml

from core.models import (
    MarketRegime,
    PreMarketReport,
    RegimeSnapshot,
    RiskState,
)
from core.risk_manager import RiskManager
from core.trade_journal import TradeJournal
from strategies.strategy_engine import StrategyEngine

logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).parent.parent / "config" / "trading_plan.yaml"


class PreMarketScanner:
    """
    Generates the morning pre-market report.

    In live mode, this fetches data from Kite API.
    In standalone mode, you pass the data manually (for testing/review).

    Usage:
        scanner = PreMarketScanner()

        # Manual mode (for now — until Kite integration)
        report = scanner.generate_report(
            india_vix=14.5,
            nifty_spot=22500,
            banknifty_spot=48000,
            nifty_change_pct=-0.3,
        )

        # Print morning brief
        scanner.print_report(report)
    """

    def __init__(self, config_path: str | None = None) -> None:
        path = Path(config_path) if config_path else CONFIG_PATH
        with open(path, encoding="utf-8") as f:
            self._config = yaml.safe_load(f)

        self.engine = StrategyEngine(str(path))
        self.risk_mgr = RiskManager(str(path))
        self.journal = TradeJournal()

    def generate_report(
        self,
        india_vix: float,
        nifty_spot: float,
        banknifty_spot: float,
        nifty_change_pct: float = 0.0,
        sgx_nifty: float = 0.0,
        us_futures_change_pct: float = 0.0,
        asia_sentiment: str = "neutral",
        events_today: list[str] | None = None,
        events_this_week: list[str] | None = None,
        adx: float = 0.0,
        rsi: float = 50.0,
        pcr_oi: float = 1.0,
        max_pain: float = 0.0,
    ) -> PreMarketReport:
        """Generate the full pre-market report."""

        now = datetime.now()
        events_today = events_today or []
        events_this_week = events_this_week or []

        # 1. Regime classification
        regime = self.engine.classify_regime(india_vix)
        regime_info = self.engine.get_regime_info(regime)

        regime_snap = RegimeSnapshot(
            timestamp=now,
            india_vix=india_vix,
            regime=regime,
            nifty_spot=nifty_spot,
            banknifty_spot=banknifty_spot,
            nifty_change_pct=nifty_change_pct,
            adx_14=adx,
            rsi_14=rsi,
            pcr_oi=pcr_oi,
            max_pain=max_pain,
            upcoming_events=events_today + events_this_week,
        )

        # 2. Open positions
        open_trades = self.journal.get_open_trades()
        open_pnl = sum(t.get("pnl_gross", 0) for t in open_trades)
        needs_action = []
        for t in open_trades:
            # Flag positions near SL or target
            if t.get("planned_stop_loss") and t.get("pnl_gross", 0) <= -t["planned_stop_loss"]:
                needs_action.append(f"{t['underlying']} {t['strategy']} — AT STOP LOSS")
            elif t.get("planned_target") and t.get("pnl_gross", 0) >= t["planned_target"]:
                needs_action.append(f"{t['underlying']} {t['strategy']} — AT TARGET")

        # 3. Suggested strategies
        strategies = self.engine.get_strategies_for_regime(regime)
        suggested = [s["name"] for s in strategies]

        # Filter out strategies if events are upcoming
        if events_today:
            suggested = [s for s in suggested if s not in ("short_strangle",)]
            regime_snap.regime_notes = "Events today — avoid naked selling"

        # 4. Risk state
        risk_state_dict = self.risk_mgr.get_risk_state()
        risk_state = RiskState(
            daily_pnl=risk_state_dict["daily_pnl"],
            daily_trades_count=risk_state_dict["daily_trades"],
            weekly_pnl=risk_state_dict["weekly_pnl"],
            monthly_pnl=risk_state_dict["monthly_pnl"],
            open_positions=risk_state_dict["open_positions"],
            total_margin_used=risk_state_dict["margin_used"],
            drawdown_pct=risk_state_dict["drawdown_pct"],
        )

        # Check if any limits are hit
        can_trade = self.risk_mgr.can_trade()
        if not can_trade["allowed"]:
            regime_snap.regime_notes += f"\n⚠ BLOCKED: {can_trade['reason']}"

        # 5. Determine morning bias
        bias = "neutral"
        if nifty_change_pct > 0.5:
            bias = "bullish"
        elif nifty_change_pct < -0.5:
            bias = "bearish"
        if sgx_nifty > 0 and nifty_spot > 0:
            sgx_gap_pct = ((sgx_nifty - nifty_spot) / nifty_spot) * 100
            if sgx_gap_pct > 0.3:
                bias = "bullish"
            elif sgx_gap_pct < -0.3:
                bias = "bearish"

        # 6. Build setups
        setups = []
        for strat in suggested[:2]:  # Max 2 setups per plan
            setups.append({
                "strategy": strat,
                "underlying": "NIFTY",
                "regime": regime.value,
                "notes": f"Per playbook for {regime.value}",
            })

        return PreMarketReport(
            date=now.strftime("%Y-%m-%d"),
            timestamp=now.isoformat(),
            regime=regime_snap,
            sgx_nifty=sgx_nifty,
            us_futures_change_pct=us_futures_change_pct,
            asia_sentiment=asia_sentiment,
            events_today=events_today,
            events_this_week=events_this_week,
            open_positions_pnl=open_pnl,
            positions_needing_action=needs_action,
            suggested_strategies=suggested,
            suggested_setups=setups,
            risk_state=risk_state,
            morning_bias=bias,
        )

    def print_report(self, report: PreMarketReport) -> str:
        """Format report as readable text."""
        lines = []
        lines.append("=" * 60)
        lines.append(f"  PRE-MARKET REPORT — {report.date}")
        lines.append("=" * 60)

        # Regime
        r = report.regime
        lines.append(f"\n📊 MARKET REGIME: {r.regime.value.upper()}")
        lines.append(f"   India VIX: {r.india_vix:.2f}")
        lines.append(f"   Nifty: {r.nifty_spot:,.0f} ({r.nifty_change_pct:+.2f}%)")
        lines.append(f"   BankNifty: {r.banknifty_spot:,.0f}")
        if r.regime_notes:
            lines.append(f"   Notes: {r.regime_notes}")

        # Global cues
        lines.append(f"\n🌍 GLOBAL CUES:")
        if report.sgx_nifty:
            lines.append(f"   SGX Nifty: {report.sgx_nifty:,.0f}")
        lines.append(f"   US Futures: {report.us_futures_change_pct:+.2f}%")
        lines.append(f"   Asia: {report.asia_sentiment}")

        # Events
        if report.events_today:
            lines.append(f"\n📅 EVENTS TODAY:")
            for e in report.events_today:
                lines.append(f"   ⚠ {e}")
        if report.events_this_week:
            lines.append(f"   This week: {', '.join(report.events_this_week)}")

        # Open positions
        lines.append(f"\n📈 OPEN POSITIONS:")
        lines.append(f"   Count: {report.risk_state.open_positions}")
        lines.append(f"   Unrealized P&L: ₹{report.open_positions_pnl:+,.0f}")
        if report.positions_needing_action:
            for p in report.positions_needing_action:
                lines.append(f"   🔴 {p}")

        # Risk state
        rs = report.risk_state
        lines.append(f"\n🛡️ RISK STATUS:")
        lines.append(f"   Daily P&L: ₹{rs.daily_pnl:+,.0f}")
        lines.append(f"   Weekly P&L: ₹{rs.weekly_pnl:+,.0f}")
        lines.append(f"   Monthly P&L: ₹{rs.monthly_pnl:+,.0f}")
        lines.append(f"   Drawdown: {rs.drawdown_pct:.1f}%")

        # Suggested strategies
        lines.append(f"\n🎯 TODAY'S PLAN:")
        lines.append(f"   Bias: {report.morning_bias.upper()}")
        lines.append(f"   Strategies: {', '.join(report.suggested_strategies)}")
        for s in report.suggested_setups:
            lines.append(f"   → {s['strategy']} on {s['underlying']}")

        lines.append("\n" + "=" * 60)
        lines.append("  Remember: Trade what you see, not what you think.")
        lines.append("=" * 60)

        output = "\n".join(lines)
        logger.info(f"Pre-market report generated for {report.date}")
        return output
