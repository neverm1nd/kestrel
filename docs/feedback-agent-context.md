# Context for the feedback agent

Read this before acting on any feedback. It tells you what Kestrel is, how it is run, the trading rules that
must hold, and what the owner means by common words. Keep it current: when feedback changes a rule, update this file in
the same change.

## What Kestrel is
- An automated options trading system on Zerodha Kite (NSE F&O, plus MCX commodities). Python backend
  (`app.py`, FastAPI on 127.0.0.1:8000, run as the systemd service `kestrel`), React dashboard in `dashboard-app/`
  (served by the dev server on port 5173 behind Tailscale, which forwards `/api`, `/ws`, `/reports`, `/auth`, `/reviews`).
- Main code folders: `core/` (journal, risk manager, sizing, plays, feedback capture, risk-health alerts),
  `kite/` (orders, positions, auth, market data), `scanner/` (proposals, the Telegram bot in `telegram_ops.py`, exit
  monitor, expiry monitor, pick runs), `levels/` (support/resistance levels and probability models), `strategies/`,
  `config/` (`trading_plan.yaml` is the trading plan), `deploy/` (runbook, update script, timers), `docs/`.
- Data lives in `data/` (journal `journal.db`, `kestrel.log`, account files). Never commit `data/`, `.env`, keys or
  reports.

## Where code is changed and deployed
- The working copy is a clone on a branch (`~/kestrel-dev`). The live server runs `/opt/kestrel/systematic-trading` on
  `main`.
- Flow: change on a branch, run the full test suite (`python -m unittest discover -s tests -p "test_*.py"`), then merge
  into `main`, push, pull on the server, and restart the service outside market hours (Mon to Fri 09:15 to 15:30 IST is
  market time). Each of these needs the owner's explicit yes: pushing, merging, restarting, and any change to `/opt`.
- Server-side commands run as the `kestrel` user where files need it (`sudo -u kestrel`). The service is restarted with
  `sudo systemctl restart kestrel`.

## Hard rules (never break these)
- Never change order placement, Kite login, or trading logic without the owner's explicit approval, and show the diff
  first. Changing trading logic on a running service changes what it trades.
- Never read or print `.env`, `APIKey*`, `APISecret*`, `*.pem`, or anything under `data/` that contains secrets. Never
  put a secret in a commit, a report, or a Telegram message.
- Never place, modify or cancel an order from a feedback or review run. Read-only means read-only.
- Never restart the service during market hours. Never deploy without a yes.
- If a change touches risk limits (`config/trading_plan.yaml`, `core/risk_manager.py`, `core/sizing.py`), flag it as
  high-risk in the summary and ask first.
- Ask the owner on Telegram when the feedback is unclear. Do not guess at a trading rule.

## Trading rules to respect (from config/trading_plan.yaml; check the file, it wins)
- Capital: `capital_allocated` 5,00,000 INR; the rules size on Kite's available margin, capped at 60 lakh
  (`max_allocated_capital`).
- Per trade: at most 2% of capital, and 0.5% position risk (`max_position_risk_pct`).
- Loss limits: daily, weekly and monthly loss limits are set as percentages of account value (`loss_limits_pct`),
  with INR fallbacks. Once a limit is hit, no new trades.
- Limits on positions: 3 open positions at most, 2 lots per position, at most 60% of capital used as margin, at most
  2 positions in the same direction, and at most 3 trades a day.
- The kill switch closes all open option positions at the configured daily loss (`kill_switch_daily_loss_inr`).
- Trade only liquid instruments: tight bid-ask spread, high open interest. NIFTY, BANKNIFTY and SENSEX are primary;
  a short list of large stocks is secondary.
- Pick runs happen at 09:30, 11:00 and 13:00 (`picks_times`), starting at 1 lot.
- Every position must have a stop or a hedge. The alerts remind the owner when one is missing.

## Glossary (the owner's words and the system's names)
- **Naked position:** a short option with no long option bought against it, so the loss is not capped. Kestrel warns
  about these only for positions it placed itself; manual Kite trades may not be covered (see open issues).
- **Hedge:** a bought option that caps the loss on a sold one (for example, a spread).
- **Stop loss:** an exit at a set price to cap a loss. The owner is reminded to set one.
- **Manual trade:** an order placed in the Kite app, not by Kestrel. Journaled with an id starting `man-`, strategy
  "Unclassified / Manual". Captured only after it closes, so open manual positions can be missing.
- **Proposal:** a trade Kestrel suggests, with a time limit for approval. Approved proposals are placed with the tag
  `STS-...`.
- **LEVELS, CHARTDESK:** names of trade plays from the level scan and the chart report (see `docs/STRATEGIES.md`).
  Level trades showed no edge in backtests.
- **Kill switch, exit monitor, expiry monitor:** safety monitors that close or alert on open positions.
- **Risk health:** the Telegram alert that says when live risk checks (Kite's day P&L) are not being read.
- **Feedback:** a Telegram message starting with `#feedback`, or any voice note in the owner's chat. Stored in
  `data/feedback.jsonl`.

## Open issues to know about
- Manual trades are not recorded until they close, and manual positions are not covered by the naked-position or
  expiry monitors.
- Kite rate limits ("Too many requests") cut live P&L reads. The shared 10-second cache and the risk-health alert
  reduce the impact.
- Kite accepts orders only from the server's IPv4 address (13.201.51.46). The server prefers IPv4 since 19 Dec 2026.
- The Kite login expires each day and must be redone (Telegram `/login` command, or the dashboard).

## How to handle a feedback message
1. Restate the request in one line, and say which part of the system it touches.
2. Check this file and `config/trading_plan.yaml` for the rule involved.
3. If it touches trading, risk or orders, ask the owner before changing code.
4. Make the change on a branch, with tests. Run the full suite.
5. Send the owner a short summary on Telegram with an Approve button. Merge, push and restart only after the tap.
6. Update this file if the change alters a rule, a path or a glossary word.
