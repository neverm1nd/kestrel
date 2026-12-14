"""
Core data models for the Systematic Trading System.
Every component speaks through these types.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional


# ── Enums ────────────────────────────────────────────────────────


class MarketRegime(enum.Enum):
    LOW_VOL = "low_volatility"
    NORMAL_VOL = "normal_volatility"
    HIGH_VOL = "high_volatility"
    EXTREME_VOL = "extreme_volatility"


class StrategyName(enum.Enum):
    SHORT_STRANGLE = "short_strangle"
    IRON_CONDOR = "iron_condor"
    CREDIT_SPREAD = "credit_spread"
    CALENDAR_SPREAD = "calendar_spread"
    LONG_STRADDLE = "long_straddle"
    DEBIT_SPREAD = "debit_spread"
    RATIO_SPREAD = "ratio_spread"


class TradeDirection(enum.Enum):
    BULLISH = "bullish"
    BEARISH = "bearish"
    NEUTRAL = "neutral"


class TradeStatus(enum.Enum):
    PLANNED = "planned"            # In the plan, not yet entered
    CHECKLIST_PASSED = "passed"    # Passed all entry checks
    CHECKLIST_FAILED = "failed"    # Failed one or more checks
    ENTERED = "entered"            # Position is live
    PARTIAL_EXIT = "partial_exit"  # Some legs closed
    EXITED = "exited"              # Fully closed
    EXPIRED = "expired"            # Let expire (worthless ideally)


class ExitReason(enum.Enum):
    PROFIT_TARGET = "profit_target"
    STOP_LOSS = "stop_loss"
    TIME_STOP = "time_stop"
    ADJUSTMENT = "adjustment"
    MANUAL = "manual"
    EXPIRY = "expiry"
    DAILY_LIMIT = "daily_limit"
    WEEKLY_LIMIT = "weekly_limit"


class Emotion(enum.Enum):
    """Track emotional state at entry and exit — key to behavioral analysis."""
    CALM = "calm"
    CONFIDENT = "confident"
    ANXIOUS = "anxious"
    FOMO = "fomo"
    REVENGE = "revenge"
    GREEDY = "greedy"
    FEARFUL = "fearful"
    BORED = "bored"
    FRUSTRATED = "frustrated"


# ── Market Data ──────────────────────────────────────────────────


@dataclass
class RegimeSnapshot:
    """Current market regime assessment."""
    timestamp: datetime
    india_vix: float
    regime: MarketRegime
    nifty_spot: float
    banknifty_spot: float
    nifty_change_pct: float
    adx_14: float = 0.0           # Trend strength
    rsi_14: float = 50.0
    pcr_oi: float = 1.0           # Put-Call ratio by OI
    max_pain: float = 0.0
    upcoming_events: list[str] = field(default_factory=list)
    regime_notes: str = ""


@dataclass
class OptionLeg:
    """Single leg of an options position."""
    tradingsymbol: str
    instrument_token: int
    exchange: str = "NFO"
    option_type: str = ""          # "CE" or "PE"
    strike: float = 0.0
    expiry: str = ""
    lots: int = 1
    lot_size: int = 1
    entry_price: float = 0.0
    exit_price: float = 0.0
    current_price: float = 0.0
    transaction_type: str = ""     # "BUY" or "SELL"
    # Greeks at entry
    delta: float = 0.0
    iv: float = 0.0
    theta: float = 0.0


# ── Trade Journal Entry ─────────────────────────────────────────


@dataclass
class TradeEntry:
    """
    Complete trade journal entry. This is the atomic unit of your
    trading history. EVERY trade gets one of these. No exceptions.
    """
    # Identification
    id: str = ""                   # UUID
    trade_date: str = ""           # YYYY-MM-DD
    timestamp_entry: str = ""
    timestamp_exit: str = ""

    # What
    underlying: str = ""           # "NIFTY", "BANKNIFTY", etc.
    strategy: str = ""             # From StrategyName enum
    direction: str = "neutral"     # bullish / bearish / neutral
    legs: list[dict] = field(default_factory=list)  # Serialized OptionLeg

    # Context — WHY did you take this trade?
    regime_at_entry: str = ""      # Market regime
    vix_at_entry: float = 0.0
    spot_at_entry: float = 0.0
    setup_reason: str = ""         # "Short strangle per playbook, VIX at 14"
    checklist_result: str = ""     # "PASSED" or which items failed

    # Risk — BEFORE entry
    max_risk_inr: float = 0.0     # Maximum possible loss
    planned_stop_loss: float = 0.0
    planned_target: float = 0.0
    risk_reward_ratio: float = 0.0
    capital_at_risk_pct: float = 0.0

    # Execution
    status: str = "planned"
    premium_collected: float = 0.0  # Net credit (for selling strategies)
    premium_paid: float = 0.0      # Net debit (for buying strategies)
    margin_used: float = 0.0
    brokerage: float = 0.0

    # Result
    pnl_gross: float = 0.0        # Before charges
    pnl_net: float = 0.0          # After brokerage + taxes
    pnl_pct: float = 0.0          # % return on risk
    exit_reason: str = ""          # From ExitReason enum
    holding_period_days: int = 0

    # Behavioral — THE MOST IMPORTANT FIELDS
    emotion_at_entry: str = "calm"
    emotion_at_exit: str = "calm"
    followed_plan: bool = True     # Did you follow your own rules?
    plan_violation: str = ""       # What rule did you break?
    lesson_learned: str = ""       # One sentence takeaway

    # Scores
    execution_score: int = 0       # 1-10: how well you executed
    notes: str = ""
    daytrend_snapshot: str = ""  # JSON: Day Trend bias, factor votes and weights at entry


# ── Risk State ───────────────────────────────────────────────────


@dataclass
class RiskState:
    """Current risk exposure across all positions."""
    timestamp: datetime = field(default_factory=datetime.now)
    # Daily
    daily_pnl: float = 0.0
    daily_trades_count: int = 0
    daily_limit_hit: bool = False
    # Weekly
    weekly_pnl: float = 0.0
    weekly_limit_hit: bool = False
    # Monthly
    monthly_pnl: float = 0.0
    monthly_limit_hit: bool = False
    # Positions
    open_positions: int = 0
    total_margin_used: float = 0.0
    capital_in_use_pct: float = 0.0
    # Drawdown
    peak_capital: float = 0.0
    current_capital: float = 0.0
    drawdown_pct: float = 0.0
    max_drawdown_pct: float = 0.0


# ── Performance Metrics ─────────────────────────────────────────


@dataclass
class PerformanceMetrics:
    """Aggregated performance statistics."""
    period: str = ""               # "daily", "weekly", "monthly", "all"
    start_date: str = ""
    end_date: str = ""
    # Counts
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    breakeven_trades: int = 0
    # Win rate
    win_rate_pct: float = 0.0
    # P&L
    total_pnl: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    largest_win: float = 0.0
    largest_loss: float = 0.0
    # Ratios
    profit_factor: float = 0.0    # Gross profit / Gross loss
    risk_reward_avg: float = 0.0
    expectancy: float = 0.0       # (win_rate × avg_win) - (loss_rate × avg_loss)
    expectancy_per_rupee: float = 0.0  # Expectancy / avg risk
    # Drawdown
    max_drawdown_pct: float = 0.0
    max_drawdown_inr: float = 0.0
    # Costs and execution (estimated charges; slippage in Rs per trade, positive = cost)
    total_charges: float = 0.0
    avg_entry_slippage_inr: float = 0.0
    avg_exit_slippage_inr: float = 0.0
    measured_exit_trades: int = 0
    # Streaks
    max_win_streak: int = 0
    max_loss_streak: int = 0
    current_streak: int = 0
    # Behavioral
    plan_adherence_pct: float = 0.0  # % of trades that followed plan
    # Strategy breakdown
    strategy_breakdown: dict = field(default_factory=dict)


# ── Checklist ────────────────────────────────────────────────────


@dataclass
class ChecklistResult:
    """Result of running the entry checklist."""
    passed: bool
    items: list[dict] = field(default_factory=list)
    # Each item: {"rule": "...", "passed": True/False, "reason": "..."}
    blocked_reason: str = ""       # If failed, why
    timestamp: datetime = field(default_factory=datetime.now)


@dataclass
class PreMarketReport:
    """Morning scan output."""
    date: str
    timestamp: str
    regime: RegimeSnapshot
    # Global cues
    sgx_nifty: float = 0.0
    us_futures_change_pct: float = 0.0
    asia_sentiment: str = ""       # "positive", "negative", "mixed"
    # Calendar
    events_today: list[str] = field(default_factory=list)
    events_this_week: list[str] = field(default_factory=list)
    # Open positions summary
    open_positions_pnl: float = 0.0
    positions_needing_action: list[str] = field(default_factory=list)
    # Suggested setups
    suggested_strategies: list[str] = field(default_factory=list)
    suggested_setups: list[dict] = field(default_factory=list)
    # Risk status
    risk_state: RiskState = field(default_factory=RiskState)
    # Notes
    morning_bias: str = ""         # "bullish", "bearish", "neutral"
    notes: str = ""
