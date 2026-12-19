#!/usr/bin/env bash
# Runs the read-only daily-review skill headlessly, then sends a summary to Telegram.
# Usage: run_review.sh market|overall
# Needs the Claude Code CLI on the server. CLAUDE_BIN sets its path (default: /home/ubuntu/.local/bin/claude).
set -euo pipefail
KIND="${1:?usage: run_review.sh market|overall}"
CLAUDE_BIN="${CLAUDE_BIN:-/home/ubuntu/.local/bin/claude}"
ROOT=/opt/kestrel/systematic-trading
cd "$ROOT"
DAY=$(TZ=Asia/Kolkata date +%F)
case "$KIND" in
  market)  TASK="Run the daily-review skill, market review, for today." ;;
  overall) TASK="Run the daily-review skill, overall day report, for the trading day that just ended." ;;
  *) echo "unknown kind: $KIND" >&2; exit 2 ;;
esac
# Read-only allowlist: reading files, the health status, and writing only the report folder via the skill.
"$CLAUDE_BIN" -p "$TASK" \
  --allowedTools "Read,Glob,Grep,Write,Bash(deploy/healthcheck.sh status)" \
  --disallowedTools "Edit,Bash(git push:*),Bash(git commit:*),Bash(systemctl:*),Bash(sudo:*)"
REPORT="reports/daily-review/$([ "$KIND" = market ] && echo review || echo overall)-$DAY.md"
if [ -f "$REPORT" ]; then
  # HTML copy for the phone: reports/daily/<name>.html, served at /reports/file/<name>.html
  sudo -n -u kestrel /opt/kestrel/venv/bin/python scripts/md_to_html.py "$REPORT" "reports/daily/$(basename "${REPORT%.md}").html" || true
  sudo -n -u kestrel /opt/kestrel/venv/bin/python scripts/send_review.py "$REPORT"
else
  echo "no report at $REPORT; nothing sent" >&2
fi
