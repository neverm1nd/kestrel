"""
Trade Journal — SQLite-backed journal that records every trade.

"A trader without a journal is a gambler."

Every trade entry captures:
- WHAT you traded (instrument, strategy, strikes)
- WHY you traded (regime, setup reason, checklist)
- HOW MUCH you risked (before entry)
- WHAT HAPPENED (P&L, exit reason)
- HOW YOU FELT (emotion, plan adherence, lesson)
"""

from __future__ import annotations

import json
import logging
import sqlite3
from core.db import connect as db_connect
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from core.models import TradeEntry, PerformanceMetrics
from core import daytrend_store

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "data" / "journal.db"

NEW_COLUMNS = {
    "charges_inr": "REAL DEFAULT 0",            # estimated brokerage, STT, exchange, SEBI, stamp, GST
    "entry_slippage_inr": "REAL DEFAULT 0",     # fill vs the proposal price, Rs (positive = cost)
    "exit_slippage_inr": "REAL DEFAULT 0",      # exit fill vs the exit reference mid, Rs (positive = cost)
    "dte_at_entry": "INTEGER DEFAULT -1",       # days to expiry when the trade was placed
    "proposal_entry_price": "REAL DEFAULT 0",   # net premium per unit at the proposal (credit +, debit -)
    "iv_rv_at_entry": "REAL",                   # IV minus 30-day realised vol at entry (null if unknown)
    "source": "TEXT DEFAULT 'kestrel'",         # 'kestrel' (placed from a proposal) or 'manual' (placed in Kite)
}


class TradeJournal:
    """
    Persistent trade journal with performance analytics.

    Usage:
        journal = TradeJournal()

        # Log a trade
        entry = TradeEntry(
            underlying="NIFTY", strategy="short_strangle",
            emotion_at_entry="calm", followed_plan=True, ...
        )
        journal.log_trade(entry)

        # Get performance
        metrics = journal.get_performance("monthly")
    """

    def __init__(self, db_path: str | None = None) -> None:
        self._db = Path(db_path) if db_path else DB_PATH
        self._db.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = db_connect(self._db)
        conn.row_factory = sqlite3.Row
        return conn

    def _migrate_old_schema(self) -> None:
        """An older risk-manager table (id..data, 13 columns) could exist first and block every insert.
        Empty: replace it. Not empty: keep it as trades_legacy and start the full table."""
        conn = self._conn()
        try:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(trades)")]
            if cols and "legs" not in cols:
                n = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
                if n:
                    conn.execute("ALTER TABLE trades RENAME TO trades_legacy")
                    logger.warning(f"Old trades table kept as trades_legacy ({n} rows)")
                else:
                    conn.execute("DROP TABLE trades")
                    logger.warning("Replaced an empty old-format trades table")
                conn.commit()
        finally:
            conn.close()

    def _init_db(self) -> None:
        self._migrate_old_schema()
        conn = self._conn()
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS trades (
                id TEXT PRIMARY KEY,
                trade_date TEXT NOT NULL,
                underlying TEXT NOT NULL,
                strategy TEXT NOT NULL,
                direction TEXT DEFAULT 'neutral',
                status TEXT DEFAULT 'planned',

                -- Context
                regime_at_entry TEXT,
                vix_at_entry REAL DEFAULT 0,
                spot_at_entry REAL DEFAULT 0,
                setup_reason TEXT DEFAULT '',
                checklist_result TEXT DEFAULT '',

                -- Risk
                max_risk_inr REAL DEFAULT 0,
                planned_stop_loss REAL DEFAULT 0,
                planned_target REAL DEFAULT 0,
                risk_reward_ratio REAL DEFAULT 0,
                capital_at_risk_pct REAL DEFAULT 0,

                -- Execution
                premium_collected REAL DEFAULT 0,
                premium_paid REAL DEFAULT 0,
                margin_used REAL DEFAULT 0,
                brokerage REAL DEFAULT 0,

                -- Result
                pnl_gross REAL DEFAULT 0,
                pnl_net REAL DEFAULT 0,
                pnl_pct REAL DEFAULT 0,
                exit_reason TEXT DEFAULT '',
                holding_period_days INTEGER DEFAULT 0,

                -- Behavioral
                emotion_at_entry TEXT DEFAULT 'calm',
                emotion_at_exit TEXT DEFAULT 'calm',
                followed_plan INTEGER DEFAULT 1,
                plan_violation TEXT DEFAULT '',
                lesson_learned TEXT DEFAULT '',
                execution_score INTEGER DEFAULT 0,

                -- Metadata
                legs TEXT DEFAULT '[]',
                notes TEXT DEFAULT '',
                entry_ts TEXT,
                exit_ts TEXT,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(trade_date);
            CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
            CREATE INDEX IF NOT EXISTS idx_trades_strategy ON trades(strategy);
            CREATE INDEX IF NOT EXISTS idx_trades_underlying ON trades(underlying);
        """)
        # Additive migration: the Day Trend snapshot column, added to existing journals.
        cols = [r[1] for r in conn.execute("PRAGMA table_info(trades)")]
        if "daytrend_snapshot" not in cols:
            conn.execute("ALTER TABLE trades ADD COLUMN daytrend_snapshot TEXT DEFAULT ''")
        # Costs, slippage and the entry snapshot used by Analytics (added to existing journals).
        for name, decl in NEW_COLUMNS.items():
            if name not in cols:
                conn.execute(f"ALTER TABLE trades ADD COLUMN {name} {decl}")
        conn.commit()
        conn.close()

    # ── CRUD Operations ──────────────────────────────────────────

    def log_trade(self, entry: TradeEntry) -> str:
        """Log a new trade. Returns the trade ID."""
        if not entry.id:
            entry.id = str(uuid.uuid4())[:8]
        if not entry.trade_date:
            entry.trade_date = datetime.now().strftime("%Y-%m-%d")

        conn = self._conn()
        conn.execute("""
            INSERT INTO trades (
                id, trade_date, underlying, strategy, direction, status,
                regime_at_entry, vix_at_entry, spot_at_entry, setup_reason, checklist_result,
                max_risk_inr, planned_stop_loss, planned_target, risk_reward_ratio, capital_at_risk_pct,
                premium_collected, premium_paid, margin_used, brokerage,
                pnl_gross, pnl_net, pnl_pct, exit_reason, holding_period_days,
                emotion_at_entry, emotion_at_exit, followed_plan, plan_violation, lesson_learned,
                execution_score, legs, notes, entry_ts, exit_ts, daytrend_snapshot
            ) VALUES (
                ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?
            )
        """, (
            entry.id, entry.trade_date, entry.underlying, entry.strategy,
            entry.direction, entry.status,
            entry.regime_at_entry, entry.vix_at_entry, entry.spot_at_entry,
            entry.setup_reason, entry.checklist_result,
            entry.max_risk_inr, entry.planned_stop_loss, entry.planned_target,
            entry.risk_reward_ratio, entry.capital_at_risk_pct,
            entry.premium_collected, entry.premium_paid, entry.margin_used, entry.brokerage,
            entry.pnl_gross, entry.pnl_net, entry.pnl_pct, entry.exit_reason,
            entry.holding_period_days,
            entry.emotion_at_entry, entry.emotion_at_exit,
            1 if entry.followed_plan else 0,
            entry.plan_violation, entry.lesson_learned,
            entry.execution_score, json.dumps(entry.legs), entry.notes,
            entry.timestamp_entry, entry.timestamp_exit,
            entry.daytrend_snapshot or daytrend_store.at(entry.timestamp_entry or datetime.now().isoformat()),
        ))
        conn.commit()
        conn.close()
        logger.info(f"Logged trade {entry.id}: {entry.strategy} on {entry.underlying}")
        return entry.id

    def ensure_snapshot(self, trade_id: str) -> None:
        """Fill in the Day Trend snapshot for a trade that does not have one (e.g. before it closes)."""
        conn = self._conn()
        row = conn.execute("SELECT entry_ts, daytrend_snapshot FROM trades WHERE id = ?", (trade_id,)).fetchone()
        conn.close()
        if row and not row["daytrend_snapshot"]:
            snap = daytrend_store.at(row["entry_ts"])
            if snap:
                conn = self._conn()
                conn.execute("UPDATE trades SET daytrend_snapshot = ? WHERE id = ?", (snap, trade_id))
                conn.commit()
                conn.close()

    def attribution(self) -> dict:
        """Closed trades that have a Day Trend snapshot, grouped by bias bucket and by each factor's vote.
        Win rate is the share of trades with pnl_net > 0. Expectancy is the average pnl_net in rupees.
        A factor group holds the trades taken while that factor voted that way, whatever the trade's direction."""
        conn = self._conn()
        rows = conn.execute(
            "SELECT pnl_net, daytrend_snapshot FROM trades WHERE status = 'exited' AND daytrend_snapshot != ''"
        ).fetchall()
        conn.close()

        def stats(pnls: list[float]) -> dict:
            n = len(pnls)
            if n == 0:
                return {"n": 0, "win_rate": None, "expectancy": None}
            return {"n": n, "win_rate": round(sum(1 for p in pnls if p > 0) / n * 100, 1),
                    "expectancy": round(sum(pnls) / n, 2)}

        def bucket(score: float) -> str:
            if score < -0.25:
                return "below -0.25"
            if score > 0.25:
                return "above +0.25"
            return "-0.25 to +0.25"

        buckets: dict[str, list[float]] = {"below -0.25": [], "-0.25 to +0.25": [], "above +0.25": []}
        factors: dict[str, dict] = {}
        used = 0
        for r in rows:
            try:
                snap = json.loads(r["daytrend_snapshot"])
                score = snap.get("score")
            except (TypeError, json.JSONDecodeError, AttributeError):
                continue
            if not isinstance(score, (int, float)):
                continue
            used += 1
            pnl = float(r["pnl_net"] or 0)
            buckets[bucket(score)].append(pnl)
            for f in snap.get("factors") or []:
                vote = f.get("vote")
                if vote is None or not f.get("weight"):
                    continue
                label = "bullish" if vote > 0 else "bearish" if vote < 0 else "neutral"
                g = factors.setdefault(f["key"], {"name": f.get("name", f["key"]),
                                                  "bullish": [], "neutral": [], "bearish": []})
                g[label].append(pnl)

        return {
            "trades": used,
            "buckets": {k: stats(v) for k, v in buckets.items()},
            "factors": {k: {"name": v["name"], **{lbl: stats(v[lbl]) for lbl in ("bullish", "neutral", "bearish")}}
                        for k, v in factors.items()},
        }

    def update_trade(self, trade_id: str, **fields) -> bool:
        """Update specific fields of a trade."""
        allowed = {
            "status", "pnl_gross", "pnl_net", "pnl_pct", "exit_reason",
            "exit_ts", "emotion_at_exit", "followed_plan", "plan_violation",
            "lesson_learned", "execution_score", "notes", "holding_period_days",
            "brokerage", "margin_used",
            "charges_inr", "entry_slippage_inr", "exit_slippage_inr", "dte_at_entry",
            "proposal_entry_price", "iv_rv_at_entry", "source", "daytrend_snapshot",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return False

        if "followed_plan" in updates:
            updates["followed_plan"] = 1 if updates["followed_plan"] else 0

        updates["updated_at"] = datetime.now().isoformat()

        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [trade_id]

        conn = self._conn()
        conn.execute(f"UPDATE trades SET {set_clause} WHERE id = ?", values)
        conn.commit()
        conn.close()
        return True

    def get_trade(self, trade_id: str) -> dict | None:
        """Get a single trade by ID."""
        conn = self._conn()
        row = conn.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    def get_trades(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        strategy: str | None = None,
        underlying: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """Query trades with filters."""
        conditions = []
        params = []

        if start_date:
            conditions.append("trade_date >= ?")
            params.append(start_date)
        if end_date:
            conditions.append("trade_date <= ?")
            params.append(end_date)
        if strategy:
            conditions.append("strategy = ?")
            params.append(strategy)
        if underlying:
            conditions.append("underlying = ?")
            params.append(underlying)
        if status:
            conditions.append("status = ?")
            params.append(status)

        where = " AND ".join(conditions) if conditions else "1=1"
        query = f"SELECT * FROM trades WHERE {where} ORDER BY trade_date DESC, entry_ts DESC LIMIT ?"
        params.append(limit)

        conn = self._conn()
        rows = conn.execute(query, params).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    def get_open_trades(self) -> list[dict]:
        """Get all currently open positions."""
        return self.get_trades(status="entered")

    # ── Performance Analytics ────────────────────────────────────

    def get_performance(self, period: str = "all") -> PerformanceMetrics:
        """
        Calculate performance metrics for a period.
        period: "daily", "weekly", "monthly", "all"
        """
        now = datetime.now()
        if period == "daily":
            start = now.strftime("%Y-%m-%d")
        elif period == "weekly":
            start = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")
        elif period == "monthly":
            start = now.replace(day=1).strftime("%Y-%m-%d")
        else:
            start = "2000-01-01"

        trades = self.get_trades(
            start_date=start,
            status="exited",
            limit=10000,
        )
        # Also include expired trades
        expired = self.get_trades(
            start_date=start,
            status="expired",
            limit=10000,
        )
        trades.extend(expired)

        if not trades:
            return PerformanceMetrics(period=period, start_date=start, end_date=now.strftime("%Y-%m-%d"))

        metrics = PerformanceMetrics(
            period=period,
            start_date=start,
            end_date=now.strftime("%Y-%m-%d"),
            total_trades=len(trades),
        )

        wins = [t for t in trades if t["pnl_net"] > 0]
        losses = [t for t in trades if t["pnl_net"] < 0]
        breakevens = [t for t in trades if t["pnl_net"] == 0]

        metrics.winning_trades = len(wins)
        metrics.losing_trades = len(losses)
        metrics.breakeven_trades = len(breakevens)
        metrics.win_rate_pct = (len(wins) / len(trades)) * 100 if trades else 0

        # P&L
        metrics.total_pnl = sum(t["pnl_net"] for t in trades)
        metrics.avg_win = sum(t["pnl_net"] for t in wins) / len(wins) if wins else 0
        metrics.avg_loss = sum(t["pnl_net"] for t in losses) / len(losses) if losses else 0
        metrics.largest_win = max((t["pnl_net"] for t in wins), default=0)
        metrics.largest_loss = min((t["pnl_net"] for t in losses), default=0)

        # Profit factor
        gross_profit = sum(t["pnl_net"] for t in wins)
        gross_loss = abs(sum(t["pnl_net"] for t in losses))
        # None (not infinity) when there are no losses: JSON cannot carry infinity.
        metrics.profit_factor = round(gross_profit / gross_loss, 3) if gross_loss > 0 else None

        # Expectancy
        win_rate = metrics.win_rate_pct / 100
        loss_rate = 1 - win_rate
        metrics.expectancy = (win_rate * metrics.avg_win) + (loss_rate * metrics.avg_loss)

        avg_risk = sum(t["max_risk_inr"] for t in trades) / len(trades) if trades else 1
        metrics.expectancy_per_rupee = metrics.expectancy / avg_risk if avg_risk > 0 else 0

        # Costs and execution
        metrics.total_charges = round(sum(float(t.get("charges_inr") or 0) for t in trades), 2)
        entries = [float(t.get("entry_slippage_inr") or 0) for t in trades if t.get("entry_slippage_inr")]
        metrics.avg_entry_slippage_inr = round(sum(entries) / len(entries), 2) if entries else 0.0
        exits = [float(t["exit_slippage_inr"]) for t in trades if t.get("exit_slippage_inr")]
        metrics.avg_exit_slippage_inr = round(sum(exits) / len(exits), 2) if exits else 0.0
        metrics.measured_exit_trades = len(exits)

        # Drawdown
        self._calculate_drawdown(trades, metrics)

        # Streaks
        self._calculate_streaks(trades, metrics)

        # Plan adherence
        followed = sum(1 for t in trades if t["followed_plan"])
        metrics.plan_adherence_pct = (followed / len(trades)) * 100 if trades else 0

        # Strategy breakdown
        strategies = set(t["strategy"] for t in trades)
        for s in strategies:
            s_trades = [t for t in trades if t["strategy"] == s]
            s_wins = [t for t in s_trades if t["pnl_net"] > 0]
            metrics.strategy_breakdown[s] = {
                "count": len(s_trades),
                "win_rate": (len(s_wins) / len(s_trades)) * 100 if s_trades else 0,
                "total_pnl": sum(t["pnl_net"] for t in s_trades),
                "avg_pnl": sum(t["pnl_net"] for t in s_trades) / len(s_trades),
            }

        return metrics

    def _calculate_drawdown(self, trades: list[dict], metrics: PerformanceMetrics) -> None:
        """Calculate max drawdown from trade history."""
        sorted_trades = sorted(trades, key=lambda t: t.get("exit_ts", "") or t["trade_date"])
        cumulative = 0.0
        peak = 0.0
        max_dd = 0.0

        for t in sorted_trades:
            cumulative += t["pnl_net"]
            if cumulative > peak:
                peak = cumulative
            dd = peak - cumulative
            if dd > max_dd:
                max_dd = dd

        metrics.max_drawdown_inr = max_dd
        capital = 500000  # From config
        metrics.max_drawdown_pct = (max_dd / capital) * 100

    def _calculate_streaks(self, trades: list[dict], metrics: PerformanceMetrics) -> None:
        """Calculate win/loss streaks."""
        sorted_trades = sorted(trades, key=lambda t: t.get("exit_ts", "") or t["trade_date"])

        current = 0
        max_win = 0
        max_loss = 0

        for t in sorted_trades:
            if t["pnl_net"] > 0:
                current = current + 1 if current > 0 else 1
                max_win = max(max_win, current)
            elif t["pnl_net"] < 0:
                current = current - 1 if current < 0 else -1
                max_loss = min(max_loss, current)
            else:
                current = 0

        metrics.max_win_streak = max_win
        metrics.max_loss_streak = abs(max_loss)
        metrics.current_streak = current

    # ── Behavioral Analysis ──────────────────────────────────────

    def get_emotion_analysis(self, start_date: str | None = None) -> dict:
        """Analyze emotional patterns and their impact on P&L."""
        trades = self.get_trades(start_date=start_date, limit=10000)
        closed = [t for t in trades if t["status"] in ("exited", "expired")]

        if not closed:
            return {"message": "No closed trades to analyze"}

        # P&L by entry emotion
        emotion_pnl: dict[str, list] = {}
        for t in closed:
            em = t["emotion_at_entry"]
            if em not in emotion_pnl:
                emotion_pnl[em] = []
            emotion_pnl[em].append(t["pnl_net"])

        emotion_stats = {}
        for em, pnls in emotion_pnl.items():
            wins = [p for p in pnls if p > 0]
            emotion_stats[em] = {
                "count": len(pnls),
                "total_pnl": sum(pnls),
                "avg_pnl": sum(pnls) / len(pnls),
                "win_rate": (len(wins) / len(pnls)) * 100,
            }

        # Plan violation analysis
        violations = [t for t in closed if not t["followed_plan"]]
        violation_pnl = sum(t["pnl_net"] for t in violations)

        # Best and worst emotional states for trading
        sorted_emotions = sorted(
            emotion_stats.items(),
            key=lambda x: x[1]["avg_pnl"],
            reverse=True,
        )

        return {
            "emotion_breakdown": emotion_stats,
            "best_emotion": sorted_emotions[0] if sorted_emotions else None,
            "worst_emotion": sorted_emotions[-1] if sorted_emotions else None,
            "plan_violations": {
                "count": len(violations),
                "pnl_impact": violation_pnl,
                "pct_of_trades": (len(violations) / len(closed)) * 100,
                "common_violations": self._top_violations(violations),
            },
            "lessons": self._recent_lessons(closed),
        }

    def _top_violations(self, violations: list[dict], top_n: int = 5) -> list[dict]:
        """Find most common plan violations."""
        counts: dict[str, int] = {}
        for t in violations:
            v = t.get("plan_violation", "")
            if v:
                counts[v] = counts.get(v, 0) + 1
        sorted_v = sorted(counts.items(), key=lambda x: x[1], reverse=True)
        return [{"violation": v, "count": c} for v, c in sorted_v[:top_n]]

    def _recent_lessons(self, trades: list[dict], n: int = 10) -> list[str]:
        """Get recent lesson_learned entries."""
        lessons = []
        for t in sorted(trades, key=lambda x: x["trade_date"], reverse=True):
            if t.get("lesson_learned"):
                lessons.append(t["lesson_learned"])
            if len(lessons) >= n:
                break
        return lessons

    # ── Daily Summary ────────────────────────────────────────────

    def get_daily_summary(self, date_str: str | None = None) -> dict:
        """Get summary for a specific day."""
        d = date_str or datetime.now().strftime("%Y-%m-%d")
        trades = self.get_trades(start_date=d, end_date=d, limit=100)

        if not trades:
            return {"date": d, "trades": 0, "message": "No trades"}

        closed = [t for t in trades if t["status"] in ("exited", "expired")]
        open_trades = [t for t in trades if t["status"] == "entered"]

        return {
            "date": d,
            "total_trades": len(trades),
            "open_trades": len(open_trades),
            "closed_trades": len(closed),
            "pnl_realized": sum(t["pnl_net"] for t in closed),
            "pnl_unrealized": sum(t.get("pnl_gross", 0) for t in open_trades),
            "wins": sum(1 for t in closed if t["pnl_net"] > 0),
            "losses": sum(1 for t in closed if t["pnl_net"] < 0),
            "followed_plan": sum(1 for t in trades if t["followed_plan"]),
            "plan_violations": [
                t["plan_violation"] for t in trades
                if not t["followed_plan"] and t.get("plan_violation")
            ],
            "emotions_today": list(set(t["emotion_at_entry"] for t in trades)),
            "strategies_used": list(set(t["strategy"] for t in trades)),
        }

    # ── Export ────────────────────────────────────────────────────

    def export_csv(self, filepath: str, start_date: str | None = None) -> str:
        """Export trades to CSV for external analysis."""
        import csv

        trades = self.get_trades(start_date=start_date, limit=100000)
        if not trades:
            return "No trades to export"

        keys = trades[0].keys()
        with open(filepath, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=keys)
            writer.writeheader()
            writer.writerows(trades)

        return f"Exported {len(trades)} trades to {filepath}"
