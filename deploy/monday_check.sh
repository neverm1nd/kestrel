#!/usr/bin/env bash
# Read-only Monday check. Summarises the first live trading day and sends one Telegram message.
# Never places, changes or cancels an order. Runs from kestrel-monday-check.timer (Monday 21:00 IST).
set -uo pipefail
REPO="${REPO:-/opt/kestrel/systematic-trading}"
DEV="${DEV:-/home/ubuntu/kestrel-dev}"
PY="/home/ubuntu/.venv-kestrel-test/bin/python"
SINCE="${SINCE:-today 00:00}"
lines=()

svc=$(systemctl is-active kestrel 2>/dev/null); lines+=("Kestrel service: ${svc:-unknown}")

errs=$(journalctl -u kestrel --since "$SINCE" --no-pager -p err 2>/dev/null | grep -c . || true)
lines+=("Errors in the kestrel log since $SINCE: $errs")

protect=$(journalctl -u kestrel --since "$SINCE" --no-pager 2>/dev/null | grep -ci "market_protection\|market protection" || true)
lines+=("Market-protection mentions in the log: $protect")

slip=$(journalctl -u kestrel --since "$SINCE" --no-pager 2>/dev/null | grep -ci "slippage\|round-trip cost" || true)
lines+=("Slippage-gate mentions in the log: $slip")

alerts=$(journalctl -u kestrel --since "$SINCE" --no-pager 2>/dev/null | grep -ci "expiry alert\|manual_expiry" || true)
lines+=("Expiry-alert mentions in the log: $alerts")

fb=$(journalctl -u kestrel-feedback-agent.service --since "$SINCE" --no-pager 2>/dev/null | grep -c . || true)
if [ "$fb" -gt 0 ]; then lines+=("Feedback agent: ran today (log lines: $fb)"); else lines+=("Feedback agent: NO run today. Check kestrel-feedback-agent.timer"); fi

cr=$(journalctl -u kestrel-approve.service --since "$SINCE" --no-pager 2>/dev/null | grep -c "approve_feedback.sh exit" || true)
lines+=("Approvals deployed today: $cr")

lines+=("Charge rates: NOT checked by this script. Compare core/charges.py with Zerodha's charges page by hand.")

text="Monday check: $(printf '%s; ' "${lines[@]}")"
sg kestrel -c "umask 002; cd '$DEV' && KESTREL_DATA_DIR='$REPO/data' '$PY' scripts/feedback_queue.py notify \"\$(cat)\"" <<< "$text" >/dev/null 2>&1 \
  && echo "sent" || echo "could not send: $text"
echo "$text"
