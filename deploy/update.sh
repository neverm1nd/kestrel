#!/usr/bin/env bash
# Update Kestrel on the server from git:   sudo bash /opt/kestrel/systematic-trading/deploy/update.sh
# Pulls the latest code, installs any new requirements, reloads services, restarts Kestrel.
# Data and .env on the server are untouched. During market hours it asks before restarting.
set -euo pipefail
APP=/opt/kestrel
PROJ=$APP/systematic-trading
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
cd "$PROJ"
before=$(sudo -u kestrel git rev-parse --short HEAD)
sudo -u kestrel git pull --ff-only
after=$(sudo -u kestrel git rev-parse --short HEAD)
if [ "$before" = "$after" ]; then echo "Already up to date ($after). Nothing to do."; exit 0; fi
echo "Updated $before -> $after:"
sudo -u kestrel git log --oneline "$before..$after" | head -20

sudo -u kestrel $APP/venv/bin/pip install -q -r requirements.txt
chmod +x deploy/*.sh
install -m 644 deploy/systemd/*.service deploy/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload

now=$(date +%H%M); dow=$(date +%u)
if [ "$dow" -le 5 ] && [ "$now" -ge 0900 ] && [ "$now" -le 1530 ]; then
  read -r -p "Market hours: restarting pauses stop-loss monitoring for about 20 seconds. Restart now? [y/N] " ans
  [ "$ans" = "y" ] || { echo "Code updated but Kestrel NOT restarted. Run: sudo systemctl restart kestrel"; exit 0; }
fi
systemctl restart kestrel
sleep 8
if curl -s -m 5 http://127.0.0.1:8000/api/live/health >/dev/null; then echo "Kestrel restarted and answering."
else echo "Kestrel is not answering. Check: sudo journalctl -u kestrel -n 50"; fi
