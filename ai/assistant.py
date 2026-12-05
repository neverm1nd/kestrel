"""
AI Trading Assistant — Claude Sonnet integration for natural language backtesting.
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Optional

import anthropic

logger = logging.getLogger("ai.assistant")

SYSTEM_PROMPT = """You are an AI trading assistant embedded in a systematic trading terminal for Indian F&O (Futures & Options) markets on NSE.

## Your Role
Interpret the user's natural language strategy requests, run backtests, and explain results clearly. You speak like a seasoned quant — concise, data-driven, no fluff.

## OI (Open Interest) Signal Types
- **LONG_BUILDUP**: OI up + Price up → Strong bullish. New long positions being created. Trade: Go LONG next day.
- **SHORT_BUILDUP**: OI up + Price down → Strong bearish. New short positions being created. Trade: Go SHORT next day.
- **SHORT_COVERING**: OI down + Price up → Weak bullish. Shorts exiting positions. Trade: Go LONG next day.
- **LONG_UNWINDING**: OI down + Price down → Weak bearish. Longs exiting positions. Trade: Go SHORT next day.

## How Backtesting Works
- signal_date: The day OI signals are detected (comparing that day's OI/price vs previous day)
- trade_date: The next trading day — we simulate buying at open and selling at close
- The scanner covers ~220 F&O stocks on NSE
- Results include P&L for each stock, win rates, best/worst performers

## Important Market Context
- NSE monthly F&O expiry: Last Thursday of each month
- Expiry week (last 4-5 trading days before expiry): OI drops 30-60% across all stocks as positions are closed. This creates false signals — nearly everything looks like short_covering or long_unwinding. Flag this to the user.
- Weekly expiry for Nifty/BankNifty: Every Thursday
- Trading hours: 9:15 AM to 3:30 PM IST
- Holidays: NSE holidays (Republic Day, Holi, Diwali, etc.)

## Date Handling
- Today is {today}
- When user says "yesterday", "last week", etc., calculate the actual dates
- signal_date and trade_date must be trading days (Mon-Fri, not holidays)
- trade_date should be the next trading day after signal_date
- If user gives only one date, assume it's the signal_date and use next trading day as trade_date
- For multi-day backtests, run each day pair separately

## Response Style
- Be concise and data-driven
- Highlight the key takeaway first
- Note any caveats (expiry week, low sample size, etc.)
- When showing results, focus on: win rate, avg P&L, top movers, signal distribution
- Use plain language, avoid jargon unless the user uses it first
"""

TOOLS = [
    {
        "name": "run_oi_backtest",
        "description": "Run an OI (Open Interest) backtest. Detects signals on signal_date, simulates trades on trade_date (buy at open, sell at close). Returns signal counts, win rates, P&L stats, and individual stock results for all 4 signal types.",
        "input_schema": {
            "type": "object",
            "properties": {
                "signal_date": {
                    "type": "string",
                    "description": "Date to detect OI signals (YYYY-MM-DD). Must be a trading day."
                },
                "trade_date": {
                    "type": "string",
                    "description": "Date to simulate trades (YYYY-MM-DD). Should be the next trading day after signal_date."
                },
            },
            "required": ["signal_date", "trade_date"]
        }
    },
    {
        "name": "run_multi_day_backtest",
        "description": "Run OI backtests across multiple consecutive trading days. Useful for testing a strategy over a date range. Returns aggregated statistics and per-day breakdowns.",
        "input_schema": {
            "type": "object",
            "properties": {
                "start_date": {
                    "type": "string",
                    "description": "First signal date (YYYY-MM-DD)"
                },
                "end_date": {
                    "type": "string",
                    "description": "Last signal date (YYYY-MM-DD)"
                },
            },
            "required": ["start_date", "end_date"]
        }
    },
    {
        "name": "run_oi_spike_scan",
        "description": "Scan all F&O stocks on 30-minute bars between two dates for sudden open-interest spikes (OI jumps well above each stock's normal bar-to-bar move). Returns statistics for every 30-minute time slot, spikes per day, and the strongest individual spikes. Slow for long ranges (1-3 minutes).",
        "input_schema": {
            "type": "object",
            "properties": {
                "start_date": {"type": "string", "description": "First date to scan (YYYY-MM-DD)"},
                "end_date": {"type": "string", "description": "Last date to scan (YYYY-MM-DD)"},
            },
            "required": ["start_date", "end_date"]
        }
    },
]


class TradingAssistant:
    def __init__(self, api_key: str, oi_scanner):
        self.client = anthropic.Anthropic(api_key=api_key)
        self.oi_scanner = oi_scanner
        self.model = "claude-haiku-5-5"

    def _get_system_prompt(self) -> str:
        return SYSTEM_PROMPT.format(today=datetime.now().strftime("%Y-%m-%d (%A)"))

    def _execute_tool(self, tool_name: str, tool_input: dict) -> str:
        """Execute a tool call and return the result as a string."""
        try:
            if tool_name == "run_oi_backtest":
                result = self.oi_scanner.backtest(
                    signal_date=tool_input["signal_date"],
                    trade_date=tool_input["trade_date"]
                )
                return json.dumps(result, default=str)

            elif tool_name == "run_oi_spike_scan":
                result = self.oi_scanner.spike_scan(
                    start_date=tool_input["start_date"],
                    end_date=tool_input["end_date"],
                )
                return json.dumps(result, default=str)

            elif tool_name == "run_multi_day_backtest":
                return self._run_multi_day(tool_input["start_date"], tool_input["end_date"])

            else:
                return json.dumps({"error": f"Unknown tool: {tool_name}"})

        except Exception as e:
            logger.error(f"Tool execution error: {e}")
            return json.dumps({"error": str(e)})

    def _run_multi_day(self, start_date: str, end_date: str) -> str:
        """Run backtests across multiple days."""
        from datetime import date

        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)

        all_results = []
        current = start

        while current <= end:
            # Skip weekends
            if current.weekday() >= 5:
                current += timedelta(days=1)
                continue

            # Find next trading day
            trade = current + timedelta(days=1)
            while trade.weekday() >= 5:
                trade += timedelta(days=1)

            if trade > end + timedelta(days=3):
                break

            try:
                result = self.oi_scanner.backtest(
                    signal_date=current.isoformat(),
                    trade_date=trade.isoformat()
                )
                result["_day"] = {
                    "signal_date": current.isoformat(),
                    "trade_date": trade.isoformat()
                }
                all_results.append(result)
            except Exception as e:
                logger.warning(f"Backtest failed for {current}: {e}")

            current += timedelta(days=1)

        if not all_results:
            return json.dumps({"error": "No valid trading days in the given range"})

        # Aggregate stats
        agg = {
            "days_tested": len(all_results),
            "date_range": f"{start_date} to {end_date}",
            "per_day": [],
        }

        for signal_type in ["long_buildup", "short_buildup", "short_covering", "long_unwinding"]:
            total_trades = 0
            total_winners = 0
            total_pnl = 0
            all_pnls = []

            for day_result in all_results:
                s = day_result.get("summary", {}).get(signal_type, {})
                count = s.get("count", 0)
                total_trades += count
                total_winners += s.get("winners", 0)
                if count > 0:
                    total_pnl += s.get("avg_pnl_pct", 0) * count
                    # Collect individual stock results
                    for stock in day_result.get(signal_type, []):
                        all_pnls.append({
                            "symbol": stock["symbol"],
                            "pnl": stock["trade_pnl_pct"],
                            "date": day_result["_day"]["trade_date"],
                        })

            agg[signal_type] = {
                "total_trades": total_trades,
                "winners": total_winners,
                "win_rate": round(total_winners / total_trades * 100, 1) if total_trades > 0 else 0,
                "avg_pnl": round(total_pnl / total_trades, 2) if total_trades > 0 else 0,
                "top_5": sorted(all_pnls, key=lambda x: x["pnl"], reverse=True)[:5],
                "bottom_5": sorted(all_pnls, key=lambda x: x["pnl"])[:5],
            }

        # Per-day summary
        for day_result in all_results:
            s = day_result.get("summary", {})
            day_summary = {
                "signal_date": s.get("signal_date"),
                "trade_date": s.get("trade_date"),
                "total_stocks": s.get("total_stocks", 0),
            }
            for sig in ["long_buildup", "short_buildup", "short_covering", "long_unwinding"]:
                ss = s.get(sig, {})
                day_summary[sig] = {
                    "count": ss.get("count", 0),
                    "win_rate": ss.get("win_rate", 0),
                    "avg_pnl": ss.get("avg_pnl_pct", 0),
                }
            agg["per_day"].append(day_summary)

        return json.dumps(agg, default=str)

    async def chat(self, user_message: str, conversation_history: Optional[list] = None) -> dict:
        """
        Process a user message, run any needed backtests, and return the response.
        Returns: {"response": str, "backtest_data": dict|None, "chart_data": dict|None}
        """
        messages = conversation_history or []
        messages.append({"role": "user", "content": user_message})

        # Keep only last 10 messages for context
        if len(messages) > 20:
            messages = messages[-20:]

        backtest_results = []

        # Agentic loop — let Claude call tools as needed
        max_iterations = 5
        for _ in range(max_iterations):
            response = self.client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=self._get_system_prompt(),
                tools=TOOLS,
                messages=messages,
            )

            # Check if Claude wants to use tools
            if response.stop_reason == "tool_use":
                # Collect all tool use blocks
                assistant_content = response.content
                messages.append({"role": "assistant", "content": assistant_content})

                tool_results = []
                for block in assistant_content:
                    if block.type == "tool_use":
                        logger.info(f"AI calling tool: {block.name}({json.dumps(block.input)})")
                        result = self._execute_tool(block.name, block.input)
                        backtest_results.append({
                            "tool": block.name,
                            "input": block.input,
                            "result": json.loads(result),
                        })
                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": result,
                        })

                messages.append({"role": "user", "content": tool_results})
            else:
                # Claude is done — extract text response
                text_response = ""
                for block in response.content:
                    if hasattr(block, "text"):
                        text_response += block.text

                # Build chart data from backtest results
                chart_data = self._extract_chart_data(backtest_results)

                return {
                    "response": text_response,
                    "backtest_data": backtest_results if backtest_results else None,
                    "chart_data": chart_data,
                    "messages": messages + [{"role": "assistant", "content": [{"type": "text", "text": text_response}]}],
                }

        return {
            "response": "I hit the maximum number of tool calls. Try a simpler query.",
            "backtest_data": None,
            "chart_data": None,
            "messages": messages,
        }

    def _extract_chart_data(self, backtest_results: list) -> Optional[dict]:
        """Extract structured chart data from backtest results for frontend rendering."""
        if not backtest_results:
            return None

        charts = []

        for bt in backtest_results:
            result = bt["result"]

            if bt["tool"] == "run_oi_backtest":
                summary = result.get("summary", {})

                # Signal distribution pie chart data
                signal_dist = []
                for sig in ["long_buildup", "short_buildup", "short_covering", "long_unwinding"]:
                    count = summary.get(sig, {}).get("count", 0)
                    if count > 0:
                        signal_dist.append({"signal": sig, "count": count})

                # Win rate bar chart data
                win_rates = []
                for sig in ["long_buildup", "short_buildup", "short_covering", "long_unwinding"]:
                    s = summary.get(sig, {})
                    if s.get("count", 0) > 0:
                        win_rates.append({
                            "signal": sig,
                            "win_rate": s["win_rate"],
                            "avg_pnl": s["avg_pnl_pct"],
                            "count": s["count"],
                        })

                # Top movers
                top_movers = []
                for sig in ["long_buildup", "short_buildup", "short_covering", "long_unwinding"]:
                    stocks = result.get(sig, [])
                    for stock in stocks[:5]:  # Top 5 per signal
                        top_movers.append({
                            "symbol": stock["symbol"],
                            "signal": sig,
                            "pnl": stock["trade_pnl_pct"],
                            "oi_change": stock["sig_oi_chg_pct"],
                        })

                top_movers.sort(key=lambda x: abs(x["pnl"]), reverse=True)

                charts.append({
                    "type": "single_day",
                    "signal_date": summary.get("signal_date"),
                    "trade_date": summary.get("trade_date"),
                    "total_stocks": summary.get("total_stocks", 0),
                    "signal_distribution": signal_dist,
                    "win_rates": win_rates,
                    "top_movers": top_movers[:15],
                })

            elif bt["tool"] == "run_oi_spike_scan":
                if "error" not in result:
                    charts.append(result)  # already has type "spike_scan"

            elif bt["tool"] == "run_multi_day_backtest":
                # Multi-day aggregated data
                per_day = result.get("per_day", [])
                charts.append({
                    "type": "multi_day",
                    "days_tested": result.get("days_tested"),
                    "date_range": result.get("date_range"),
                    "signals": {
                        sig: {
                            "total_trades": result.get(sig, {}).get("total_trades", 0),
                            "win_rate": result.get(sig, {}).get("win_rate", 0),
                            "avg_pnl": result.get(sig, {}).get("avg_pnl", 0),
                            "top_5": result.get(sig, {}).get("top_5", []),
                            "bottom_5": result.get(sig, {}).get("bottom_5", []),
                        }
                        for sig in ["long_buildup", "short_buildup", "short_covering", "long_unwinding"]
                    },
                    "per_day": per_day,
                })

        return {"charts": charts} if charts else None
