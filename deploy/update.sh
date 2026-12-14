#!/usr/bin/env bash
# Update Kestrel on the server from git:   sudo bash /opt/kestrel/systematic-trading/deploy/update.sh
# Pulls the latest code, rebuilds the dashboard (dashboard-app -> dashboard/app), copies it to dashboard/dist,
# installs any new requirements, reloads services, restarts Kestrel. Data and .env on the server are untouched.
# The dashboard is rebuilt on every run, even when the code is unchanged. During market hours it asks before restarting.
set -euo pipefail
APP=/opt/kestrel
PROJ=$APP/systematic-trading
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
cd "$PROJ"

# dashboard/app and dashboard/dist are build output, regenerated below. Discard the last deploy's copies first,
# so a rebuilt file never blocks the pull ("local changes would be overwritten").
sudo -u kestrel git checkout -- dashboard/app dashboard/dist
sudo -u kestrel git clean -fdq -- dashboard/app dashboard/dist

before=$(sudo -u kestrel git rev-parse --short HEAD)
sudo -u kestrel git pull --ff-only
after=$(sudo -u kestrel git rev-parse --short HEAD)
if [ "$before" = "$after" ]; then
  echo "Code already at $after."
  code_changed=0
else
  echo "Updated $before -> $after:"
  sudo -u kestrel git log --oneline "$before..$after" | head -20
  code_changed=1
fi

# Dashboard: npm ci + vite build writes into dashboard/app (vite.config.js outDir); then copy to dashboard/dist.
# If npm is missing or the build fails, the deploy goes on with the dashboard/dist committed to git (it is the last
# good build). Nothing here stops the deploy halfway.
if command -v npm >/dev/null; then
  echo "Building dashboard..."
  if sudo -u kestrel bash -c "cd '$PROJ/dashboard-app' && npm ci --no-audit --no-fund && npm run build" \
     && [ -f "$PROJ/dashboard/app/index.html" ]; then
    sudo -u kestrel mkdir -p "$PROJ/dashboard/dist"
    sudo -u kestrel cp -a "$PROJ/dashboard/app/." "$PROJ/dashboard/dist/"
    echo "Dashboard built and copied to dashboard/dist."
  else
    echo "WARNING: dashboard build failed. Keeping the committed dashboard/dist. Check the npm output above."
  fi
else
  echo "WARNING: npm is not installed, so the dashboard was not rebuilt. Keeping the committed dashboard/dist."
  echo "         Install Node.js LTS (deploy/setup_server.sh does this on a fresh server) and rerun this script."
fi

if [ "$code_changed" = 0 ]; then
  echo "No backend change: Kestrel not restarted."
  exit 0
fi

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
