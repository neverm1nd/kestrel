"""
Market Regime Detector — Classifies the current market environment.

Uses India VIX as the primary signal, with optional confirmation from
ADX (trend strength), RSI, and Put-Call Ratio.
"""

from __future__ import annotations

import logging
from datetime import datetime

from core.models import MarketRegime, RegimeSnapshot

logger = logging.getLogger(__name__)


class RegimeDetector:
    """
    Detects market regime from VIX and secondary indicators.

    Usage:
        detector = RegimeDetector()

        snapshot = detector.analyze(
            india_vix=15.5,
            nifty_spot=22500,
            banknifty_spot=48000,
            nifty_change_pct=-0.3,
        )

        print(snapshot.regime)  # MarketRegime.NORMAL_VOL
    """

    # VIX thresholds
    VIX_LOW = 13
    VIX_NORMAL = 18
    VIX_HIGH = 25

    def analyze(
        self,
        india_vix: float,
        nifty_spot: float,
        banknifty_spot: float,
        nifty_change_pct: float = 0.0,
        adx_14: float = 0.0,
        rsi_14: float = 50.0,
        pcr_oi: float = 1.0,
        max_pain: float = 0.0,
        upcoming_events: list[str] | None = None,
    ) -> RegimeSnapshot:
        """
        Analyze current market conditions and classify regime.
        """
        regime = self._classify(india_vix)
        notes = self._generate_notes(regime, india_vix, adx_14, rsi_14, pcr_oi, nifty_change_pct)

        return RegimeSnapshot(
            timestamp=datetime.now(),
            india_vix=india_vix,
            regime=regime,
            nifty_spot=nifty_spot,
            banknifty_spot=banknifty_spot,
            nifty_change_pct=nifty_change_pct,
            adx_14=adx_14,
            rsi_14=rsi_14,
            pcr_oi=pcr_oi,
            max_pain=max_pain,
            upcoming_events=upcoming_events or [],
            regime_notes=notes,
        )

    def _classify(self, vix: float) -> MarketRegime:
        if vix < self.VIX_LOW:
            return MarketRegime.LOW_VOL
        elif vix < self.VIX_NORMAL:
            return MarketRegime.NORMAL_VOL
        elif vix < self.VIX_HIGH:
            return MarketRegime.HIGH_VOL
        else:
            return MarketRegime.EXTREME_VOL

    def _generate_notes(
        self,
        regime: MarketRegime,
        vix: float,
        adx: float,
        rsi: float,
        pcr: float,
        change_pct: float,
    ) -> str:
        """Generate actionable notes based on indicators."""
        notes = []

        # VIX trend context
        if regime == MarketRegime.LOW_VOL:
            notes.append("Low VIX — premium selling sweet spot, but premiums are thin")
            if vix < 10:
                notes.append("VIX extremely low — mean reversion risk, consider hedges")
        elif regime == MarketRegime.NORMAL_VOL:
            notes.append("Normal VIX — bread and butter zone for option selling")
        elif regime == MarketRegime.HIGH_VOL:
            notes.append("High VIX — rich premiums but wide moves. Use defined-risk only")
        else:
            notes.append("EXTREME VIX — crisis mode. NO naked selling. Hedged positions only")

        # ADX (trend strength)
        if adx > 0:
            if adx > 25:
                notes.append(f"ADX {adx:.0f} — strong trend, avoid strangles")
            elif adx < 20:
                notes.append(f"ADX {adx:.0f} — range-bound, good for strangles/condors")

        # RSI
        if rsi > 70:
            notes.append(f"RSI {rsi:.0f} — overbought, bearish bias")
        elif rsi < 30:
            notes.append(f"RSI {rsi:.0f} — oversold, bullish bias")

        # PCR
        if pcr > 1.3:
            notes.append(f"PCR {pcr:.2f} — heavy put writing, support building")
        elif pcr < 0.7:
            notes.append(f"PCR {pcr:.2f} — heavy call writing, resistance building")

        # Intraday change
        if abs(change_pct) > 1:
            direction = "up" if change_pct > 0 else "down"
            notes.append(f"Nifty {direction} {abs(change_pct):.1f}% — big move day")

        return "; ".join(notes)

    def get_strategy_filter(self, regime: MarketRegime) -> dict:
        """What to do and NOT do in each regime."""
        filters = {
            MarketRegime.LOW_VOL: {
                "do": [
                    "Iron condors with tight wings",
                    "Short strangles (ATM-ish, small size)",
                    "Calendar spreads (sell near, buy far)",
                ],
                "dont": [
                    "Don't buy options (theta eats you alive)",
                    "Don't use wide strikes (premiums too thin)",
                    "Don't increase size just because it feels safe",
                ],
            },
            MarketRegime.NORMAL_VOL: {
                "do": [
                    "Short strangles (1SD strikes)",
                    "Iron condors",
                    "Credit spreads on directional bias",
                ],
                "dont": [
                    "Don't hold through major events",
                    "Don't skip the entry checklist",
                ],
            },
            MarketRegime.HIGH_VOL: {
                "do": [
                    "Iron condors (wider wings for safety)",
                    "Credit spreads (defined risk)",
                    "Ratio spreads",
                ],
                "dont": [
                    "NO naked short options",
                    "Don't use full position size",
                    "Don't hold overnight without hedges",
                ],
            },
            MarketRegime.EXTREME_VOL: {
                "do": [
                    "Long straddles/strangles (buy vol)",
                    "Debit spreads (ride the move)",
                    "Stay mostly in cash",
                ],
                "dont": [
                    "ABSOLUTELY NO naked selling",
                    "Don't fight the trend",
                    "Don't try to 'pick the bottom'",
                    "Don't use more than 30% of capital",
                ],
            },
        }
        return filters.get(regime, {})
