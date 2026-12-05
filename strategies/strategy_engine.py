"""
Strategy Engine — Maps market regime to strategies and enforces entry rules.

This is the brain that answers: "Given current market conditions,
WHICH strategy should I deploy, and HOW?"
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import yaml

from core.models import (
    MarketRegime,
    RegimeSnapshot,
    StrategyName,
)

logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).parent.parent / "config" / "trading_plan.yaml"


class StrategyEngine:
    """
    Rule-based strategy selector.

    Usage:
        engine = StrategyEngine()

        # What regime are we in?
        regime = engine.classify_regime(vix=14.5)

        # Which strategies fit?
        strategies = engine.get_strategies_for_regime(regime)

        # Build a specific trade setup
        setup = engine.build_setup(
            strategy="short_strangle",
            underlying="NIFTY",
            spot=22500,
            vix=14.5,
            option_chain=chain_data,
        )
    """

    def __init__(self, config_path: str | None = None) -> None:
        path = Path(config_path) if config_path else CONFIG_PATH
        with open(path, encoding="utf-8") as f:
            self._config = yaml.safe_load(f)
        self._regimes = self._config["regimes"]
        self._strategies = self._config["strategies"]

    # ── Regime Classification ────────────────────────────────────

    def classify_regime(self, vix: float) -> MarketRegime:
        """Classify market regime based on India VIX."""
        if vix < self._regimes["low_volatility"]["india_vix_range"][1]:
            return MarketRegime.LOW_VOL
        elif vix < self._regimes["normal_volatility"]["india_vix_range"][1]:
            return MarketRegime.NORMAL_VOL
        elif vix < self._regimes["high_volatility"]["india_vix_range"][1]:
            return MarketRegime.HIGH_VOL
        else:
            return MarketRegime.EXTREME_VOL

    def get_regime_info(self, regime: MarketRegime) -> dict:
        """Full info for a regime."""
        key = regime.value
        r = self._regimes[key]
        return {
            "regime": regime.value,
            "vix_range": r["india_vix_range"],
            "description": r["description"],
            "preferred_strategies": r["preferred_strategies"],
            "size_multiplier": r["position_size_multiplier"],
        }

    # ── Strategy Selection ───────────────────────────────────────

    def get_strategies_for_regime(self, regime: MarketRegime) -> list[dict]:
        """Return strategies suitable for the current regime, ranked."""
        regime_info = self._regimes[regime.value]
        preferred = regime_info["preferred_strategies"]

        result = []
        for name in preferred:
            if name in self._strategies:
                s = self._strategies[name]
                result.append({
                    "name": name,
                    "description": s["description"],
                    "when_to_use": s["when_to_use"],
                    "entry_rules": s["entry_rules"],
                    "exit_rules": s["exit_rules"],
                })
        return result

    def get_strategy_rules(self, strategy_name: str) -> dict | None:
        """Get full rules for a specific strategy."""
        return self._strategies.get(strategy_name)

    # ── Strike Selection ─────────────────────────────────────────

    def select_strikes(
        self,
        strategy: str,
        underlying: str,
        spot: float,
        option_chain: list[dict],
        vix: float,
    ) -> dict:
        """
        Select optimal strikes based on strategy rules and delta targeting.

        option_chain: list of dicts with keys:
            strike, option_type ("CE"/"PE"), delta, iv, premium, oi, bid, ask
        """
        rules = self._strategies.get(strategy)
        if not rules:
            return {"error": f"Unknown strategy: {strategy}"}

        entry = rules["entry_rules"]

        if strategy == "short_strangle":
            return self._select_strangle_strikes(spot, option_chain, entry)
        elif strategy == "iron_condor":
            return self._select_iron_condor_strikes(spot, option_chain, entry)
        elif strategy == "credit_spread":
            return self._select_credit_spread_strikes(spot, option_chain, entry)
        elif strategy == "calendar_spread":
            return self._select_calendar_strikes(spot, option_chain, entry)
        else:
            return {"error": f"Strike selection not implemented for: {strategy}"}

    def _select_strangle_strikes(
        self, spot: float, chain: list[dict], rules: dict
    ) -> dict:
        """Select CE and PE strikes for short strangle."""
        # Find calls with delta near target
        target_delta = 0.175  # Midpoint of 0.15-0.20 range

        calls = [o for o in chain if o.get("option_type") == "CE" and o.get("strike", 0) > spot]
        puts = [o for o in chain if o.get("option_type") == "PE" and o.get("strike", 0) < spot]

        # Sort by delta proximity to target
        best_ce = self._find_by_delta(calls, target_delta)
        best_pe = self._find_by_delta(puts, target_delta)

        if not best_ce or not best_pe:
            return {"error": "Could not find suitable strikes in chain"}

        combined_premium = best_ce.get("premium", 0) + best_pe.get("premium", 0)
        min_premium = rules.get("min_premium_collected", 100)

        return {
            "strategy": "short_strangle",
            "legs": [
                {
                    "action": "SELL",
                    "type": "CE",
                    "strike": best_ce["strike"],
                    "delta": best_ce.get("delta", 0),
                    "premium": best_ce.get("premium", 0),
                    "iv": best_ce.get("iv", 0),
                },
                {
                    "action": "SELL",
                    "type": "PE",
                    "strike": best_pe["strike"],
                    "delta": best_pe.get("delta", 0),
                    "premium": best_pe.get("premium", 0),
                    "iv": best_pe.get("iv", 0),
                },
            ],
            "combined_premium": combined_premium,
            "premium_check": combined_premium >= min_premium,
            "breakeven_upper": best_ce["strike"] + combined_premium,
            "breakeven_lower": best_pe["strike"] - combined_premium,
            "range_width": best_ce["strike"] - best_pe["strike"],
            "exit_rules": {
                "profit_target": combined_premium * 0.50,
                "stop_loss": combined_premium * 1.0,
                "adjustment_trigger": combined_premium * 0.70,
            },
        }

    def _select_iron_condor_strikes(
        self, spot: float, chain: list[dict], rules: dict
    ) -> dict:
        """Select 4 strikes for iron condor."""
        target_delta = rules.get("short_strike_delta", 0.20)
        wing_width = rules.get("wing_width", 100)

        calls = [o for o in chain if o.get("option_type") == "CE" and o.get("strike", 0) > spot]
        puts = [o for o in chain if o.get("option_type") == "PE" and o.get("strike", 0) < spot]

        short_ce = self._find_by_delta(calls, target_delta)
        short_pe = self._find_by_delta(puts, target_delta)

        if not short_ce or not short_pe:
            return {"error": "Could not find suitable short strikes"}

        # Find wing strikes
        long_ce_strike = short_ce["strike"] + wing_width
        long_pe_strike = short_pe["strike"] - wing_width

        long_ce = self._find_by_strike(calls, long_ce_strike)
        long_pe = self._find_by_strike(puts, long_pe_strike)

        # Net credit
        credit = (
            short_ce.get("premium", 0) + short_pe.get("premium", 0)
            - (long_ce.get("premium", 0) if long_ce else 0)
            - (long_pe.get("premium", 0) if long_pe else 0)
        )

        min_ratio = rules.get("min_premium_ratio", 0.33)
        credit_ratio = credit / wing_width if wing_width else 0

        return {
            "strategy": "iron_condor",
            "legs": [
                {"action": "SELL", "type": "CE", "strike": short_ce["strike"],
                 "premium": short_ce.get("premium", 0)},
                {"action": "BUY", "type": "CE", "strike": long_ce_strike,
                 "premium": long_ce.get("premium", 0) if long_ce else 0},
                {"action": "SELL", "type": "PE", "strike": short_pe["strike"],
                 "premium": short_pe.get("premium", 0)},
                {"action": "BUY", "type": "PE", "strike": long_pe_strike,
                 "premium": long_pe.get("premium", 0) if long_pe else 0},
            ],
            "net_credit": credit,
            "max_loss": wing_width - credit,
            "credit_ratio": credit_ratio,
            "credit_ratio_check": credit_ratio >= min_ratio,
            "exit_rules": {
                "profit_target": credit * 0.50,
                "stop_loss": credit * 1.0,
            },
        }

    def _select_credit_spread_strikes(
        self, spot: float, chain: list[dict], rules: dict
    ) -> dict:
        """Select strikes for a credit spread (directional)."""
        target_delta = rules.get("short_strike_delta", 0.25)
        spread_width = rules.get("spread_width", 100)

        # Default to put credit spread (bullish) — override with direction
        puts = [o for o in chain if o.get("option_type") == "PE" and o.get("strike", 0) < spot]
        short_put = self._find_by_delta(puts, target_delta)

        if not short_put:
            return {"error": "Could not find suitable short strike"}

        long_strike = short_put["strike"] - spread_width
        long_put = self._find_by_strike(puts, long_strike)

        credit = short_put.get("premium", 0) - (long_put.get("premium", 0) if long_put else 0)

        return {
            "strategy": "credit_spread",
            "spread_type": "put_credit_spread",
            "legs": [
                {"action": "SELL", "type": "PE", "strike": short_put["strike"],
                 "premium": short_put.get("premium", 0)},
                {"action": "BUY", "type": "PE", "strike": long_strike,
                 "premium": long_put.get("premium", 0) if long_put else 0},
            ],
            "net_credit": credit,
            "max_loss": spread_width - credit,
            "exit_rules": {
                "profit_target": credit * 0.50,
                "stop_loss": credit * 1.0,
                "max_loss_per_lot": rules.get("max_loss_per_lot", 5000),
            },
        }

    def _select_calendar_strikes(
        self, spot: float, chain: list[dict], rules: dict
    ) -> dict:
        """Select ATM strike for calendar spread."""
        # Round spot to nearest 50 for Nifty
        atm = round(spot / 50) * 50

        return {
            "strategy": "calendar_spread",
            "strike": atm,
            "legs": [
                {"action": "SELL", "type": "CE", "strike": atm, "expiry": "current_week"},
                {"action": "BUY", "type": "CE", "strike": atm, "expiry": "next_week"},
            ],
            "exit_rules": {
                "profit_target_pct": 30,
                "stop_loss_pct": 50,
            },
            "note": "Need front IV > back IV for best setup",
        }

    # ── Helper Methods ───────────────────────────────────────────

    @staticmethod
    def _find_by_delta(options: list[dict], target_delta: float) -> dict | None:
        """Find option closest to target delta."""
        if not options:
            return None
        return min(
            options,
            key=lambda o: abs(abs(o.get("delta", 0)) - target_delta),
        )

    @staticmethod
    def _find_by_strike(options: list[dict], target_strike: float) -> dict | None:
        """Find option closest to target strike."""
        if not options:
            return None
        return min(
            options,
            key=lambda o: abs(o.get("strike", 0) - target_strike),
        )

    # ── Trade Setup Builder ──────────────────────────────────────

    def build_setup(
        self,
        strategy: str,
        underlying: str,
        spot: float,
        vix: float,
        option_chain: list[dict],
        lots: int = 1,
        lot_size: int = 25,
    ) -> dict:
        """
        Build a complete trade setup ready for checklist validation.
        """
        regime = self.classify_regime(vix)
        regime_info = self.get_regime_info(regime)

        # Verify strategy is appropriate for regime
        if strategy not in regime_info["preferred_strategies"]:
            logger.warning(
                f"{strategy} is NOT preferred for {regime.value}. "
                f"Preferred: {regime_info['preferred_strategies']}"
            )

        # Select strikes
        strikes = self.select_strikes(strategy, underlying, spot, option_chain, vix)
        if "error" in strikes:
            return strikes

        # Calculate risk
        if "max_loss" in strikes:
            risk_per_lot = strikes["max_loss"] * lot_size
        elif "combined_premium" in strikes:
            # For naked strategies, risk is theoretically unlimited
            # Use SL-based risk
            sl = strikes.get("exit_rules", {}).get("stop_loss", 0)
            risk_per_lot = sl * lot_size
        else:
            risk_per_lot = 0

        total_risk = risk_per_lot * lots

        return {
            "underlying": underlying,
            "strategy": strategy,
            "regime": regime.value,
            "regime_description": regime_info["description"],
            "is_preferred_strategy": strategy in regime_info["preferred_strategies"],
            "spot": spot,
            "vix": vix,
            "strikes": strikes,
            "lots": lots,
            "lot_size": lot_size,
            "risk_per_lot": risk_per_lot,
            "total_risk": total_risk,
            "risk_pct": (total_risk / self._config["account"]["capital_allocated"]) * 100,
            "size_multiplier": regime_info["size_multiplier"],
            "timestamp": datetime.now().isoformat(),
        }
