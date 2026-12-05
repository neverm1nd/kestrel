#!/usr/bin/env bash
# Replaces the Windows watchdog.  healthcheck.sh check    (every minute)
#                                 healthcheck.sh morning  (08:45 weekdays)
#                                 healthcheck.sh status [minutes]  (run by hand; default 15 min of logs)
# Restarts Kestrel after 3 failed health checks in a row and tells you on Telegram.
PROJ=/opt/kestrel/systematic-trading
STATE=/var/lib/kestrel-health
LOG=$PROJ/data/watchdog.log
mkdir -p "$STATE"

envval() { grep -E "^$1=" "$PROJ/.env" | head -1 | cut -d= -f2- | tr -d "\r\"'"; }
log() { echo "$(date '+%F %T')  $1" >> "$LOG"; }
tg() {
  local t c; t=$(envval TELEGRAM_BOT_TOKEN); c=$(envval TELEGRAM_CHAT_ID)
  [ -n "$t" ] && [ -n "$c" ] && curl -s -m 15 -o /dev/null "https://api.telegram.org/bot$t/sendMessage" \
    --data-urlencode "chat_id=$c" --data-urlencode "text=Kestrel server: $1"
}
health() { curl -s -m 5 http://127.0.0.1:8000/api/live/health; }

case "${1:-check}" in
  check)
    fails=$(cat "$STATE/fails" 2>/dev/null || echo 0)
    if health >/dev/null; then
      [ "$fails" -gt 0 ] && log "Kestrel answering again after $fails failed check(s)"
      echo 0 > "$STATE/fails"
    else
      fails=$((fails + 1)); echo "$fails" > "$STATE/fails"
      log "Health check failed ($fails)"
      if [ "$fails" -ge 3 ]; then
        log "Restarting Kestrel"
        systemctl restart kestrel.service
        tg "Kestrel was not answering, so it was restarted at $(date +%H:%M). Check positions in Kite."
        echo 0 > "$STATE/fails"
      fi
    fi
    hb=$(grep -o '"at": *"[^"]*"' "$PROJ/data/heartbeat.json" 2>/dev/null | cut -d'"' -f4)
    if [ -n "$hb" ]; then
      age=$(( $(date +%s) - $(date -d "$hb" +%s 2>/dev/null || date +%s) ))
      last=$(cat "$STATE/hb_alert" 2>/dev/null || echo 0)
      if [ "$age" -gt 300 ] && [ $(( $(date +%s) - last )) -gt 1800 ]; then
        log "Connection watch has not updated for $((age / 60)) min"
        tg "The Kite connection watch has not updated for $((age / 60)) min."
        date +%s > "$STATE/hb_alert"
      fi
    fi
    find "$LOG" -size +5M -exec sh -c 'tail -n 20000 "$1" > "$1.tmp" && mv "$1.tmp" "$1"' _ {} \; 2>/dev/null
    ;;
  morning)
    h=$(health)
    if [ -z "$h" ]; then tg "Daily check: Kestrel is not answering. It will be restarted automatically."
    elif echo "$h" | grep -q '"status": *"online"'; then tg "Daily check: Kestrel is running and connected to Kite."
    else tg "Daily check: Kestrel is running but not connected to Kite. Log in from the dashboard."; fi
    ;;
  status)
    minutes=${2:-15}
    problems=()
    systemctl is-active --quiet kestrel.service || problems+=("Kestrel service is not running")
    h=$(health)
    if [ -z "$h" ]; then
      problems+=("Health endpoint is not answering on port 8000")
    elif ! echo "$h" | grep -q '"status": *"online"'; then
      problems+=("Kestrel is running but not connected to Kite (log in from the dashboard)")
    fi
    logs=$(journalctl -u kestrel.service --since "$minutes min ago" --no-pager 2>/dev/null)
    n409=$(echo "$logs" | grep -c "409: Conflict")
    [ "$n409" -gt 0 ] && problems+=("Telegram 409 Conflict $n409 time(s): another copy of Kestrel is polling the bot")
    nerr=$(echo "$logs" | grep -cE "Traceback|ERROR:")
    [ "$nerr" -gt 0 ] && problems+=("$nerr error line(s) in the logs")
    if [ "${#problems[@]}" -eq 0 ]; then
      echo "OK: Kestrel is running, connected to Kite, and no errors in the last $minutes min."
    else
      echo "PROBLEMS found in the last $minutes min:"
      printf '  - %s\n' "${problems[@]}"
      echo "Full logs: sudo journalctl -u kestrel -n 100 --no-pager"
      exit 1
    fi
    ;;
esac
