#!/usr/bin/env bash
# Nightly backup of the trading database, settings and .env to /opt/kestrel/backups. Keeps 14 days.
APP=/opt/kestrel
PROJ=$APP/systematic-trading
DEST=$APP/backups/kestrel_$(date +%F).tgz
cd "$PROJ" || exit 1
tar -czf "$DEST" --ignore-failed-read .env config data/journal.db data/journal.db-wal data/journal.db-shm \
  data/risk_override.json data/trading_lock.json data/risk_events.log data/iv_history.json \
  data/telegram_log.jsonl data/corporate_actions.csv data/oi_snapshots 2>/dev/null
chmod 600 "$DEST"
find "$APP/backups" -name 'kestrel_*.tgz' -mtime +14 -delete
echo "Backup saved to $DEST"  # shown in: journalctl -u kestrel-backup
