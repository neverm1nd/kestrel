---
name: daily-review
description: Read-only post-market review of the Kestrel trading day. Summarises trades and P&L from the journal, the risk numbers, service health and errors in the log, then writes a short report under reports/daily-review/. Run after 15:30 IST on trading days. Invoke as /daily-review [date].
---

# Daily review (read-only)

You review the Kestrel trading day after the market closes. You report what happened. You never change anything
on the system.

## Arguments
- `date`: the trading day to review, default today (IST). If today is not a trading day, say so and stop.

## Sources (all read-only)
- Trades and P&L: `data/journal.db` (table `trades`: `trade_date`, `underlying`, `strategy`, `status`,
  `pnl_net`, `exit_ts`). Open the file read-only, for example `sqlite3 "file:data/journal.db?mode=ro" ...`.
- Account P&L and value: `data/account_pnl.json`, `data/account_value.json`.
- Service log: `data/kestrel.log` for the day. Count ERROR and WARNING lines and list the distinct messages.
- Health: `deploy/healthcheck.sh status` (read-only status mode). Report what it prints.
- Recent process logs: `journalctl -u kestrel` is not allowed for this run. Use `data/kestrel.log` only.

## Method
1. Confirm the day is a trading day and the data for it exists. If a source is missing, say so in the report.
2. Trades: count closed and open trades, total net P&L, best and worst trade, and any trade with status other than
   exited or closed.
3. Risk: drawdown and weekly P&L from the journal and account files, with the limits from `config/trading_plan.yaml`.
   Say if a limit is close or breached.
4. Health: state whether the service is up and whether the health check passed.
5. Errors: group the day's ERROR and WARNING lines by message. Give the count and the first and last time for each.
6. Write the report (below), then stop.

## Output
Write `reports/daily-review/review-<date>.md`. Keep it under one page:
- **Summary** (3 lines): the net P&L, the state of risk, and the one thing to look at tomorrow.
- **Trades**: a short table or list.
- **Risk**: the numbers against the limits.
- **Health and errors**: the health check result, and grouped errors.
- **Data notes**: anything missing or odd.

## Two reports, two times
1. **Market review** (after NSE and BSE close, about 15:45 IST on trading days): the steps and the file above.
   Telegram: send one short silent message (`scripts/send_review.py`, run by `deploy/run_review.sh`):
   the first lines of the report, and the path of the full file.
2. **Overall day report** (after MCX close, 00:15 IST, i.e. 20 minutes after close): covers the whole day
   across NSE, BSE and MCX. Close time comes from `scanner/sessions.py` (`mcx_close_min`), so it follows the
   US daylight-saving rule. Output: `reports/daily-review/overall-<date>.md`. The 00:15 run is for the trading
   day that just ended, so it uses that day's date.
   Telegram: same silent summary as the market review.
   Its sections: total net P&L by exchange (`pnl_net` from the journal and `fo`/`mcx` from
   `data/account_pnl.json`), open positions at close, and the day's errors.

## Rules
- Read only. Do not write to `data/`, do not edit code, and do not run any `git` write command.
- Never call order endpoints, `/api/trade/*`, `/api/engine/*`, or any Kite endpoint. Never restart the service.
- Never read `.env`, `APIKey*`, `APISecret*`, `*.pem`.
- Do not send anything outside the machine except the short Telegram summary from `scripts/send_review.py`.
- Report numbers from the data files only. If you cannot check a number, leave it out.
