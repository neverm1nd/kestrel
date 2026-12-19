#!/usr/bin/env bash
# Runs the read-only daily-review skill headlessly. Usage: run_review.sh market|overall
# Needs the Claude Code CLI on the server. CLAUDE_BIN sets its path (default: claude).
set -euo pipefail
KIND="${1:?usage: run_review.sh market|overall}"
CLAUDE_BIN="${CLAUDE_BIN:-claude}"
cd /opt/kestrel/systematic-trading
case "$KIND" in
  market)  TASK="Run the daily-review skill, market review, for today." ;;
  overall) TASK="Run the daily-review skill, overall day report, for the trading day that just ended." ;;
  *) echo "unknown kind: $KIND" >&2; exit 2 ;;
esac
# Read-only allowlist: reading files, the health status, and writing only the report folder via the skill.
exec "$CLAUDE_BIN" -p "$TASK" \
  --allowedTools "Read,Glob,Grep,Write,Bash(deploy/healthcheck.sh status)" \
  --disallowedTools "Edit,Bash(git push:*),Bash(git commit:*),Bash(systemctl:*),Bash(sudo:*)"
