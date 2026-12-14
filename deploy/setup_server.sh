#!/usr/bin/env bash
# One-time setup of Kestrel on a fresh Ubuntu 24.04 server (AWS, Mumbai).
# The code must already be cloned from git to /opt/kestrel/systematic-trading (see deploy/README.md).
#   sudo bash /opt/kestrel/systematic-trading/deploy/setup_server.sh ~/kestrel_bundle.tgz
# Unpacks the data, .env and Kite key files from the bundle, installs Python packages, creates the
# services and timers, turns on the firewall (SSH only) and installs Tailscale.
# Run it once. For later code changes use deploy/update.sh (running this again overwrites server data).
set -euo pipefail
BUNDLE="${1:-}"
APP=/opt/kestrel
PROJ=$APP/systematic-trading
[ "$(id -u)" = 0 ] || { echo "Run with sudo."; exit 1; }
[ -f "$BUNDLE" ] || { echo "Usage: sudo bash setup_server.sh kestrel_bundle.tgz"; exit 1; }
[ -d "$PROJ/.git" ] || { echo "Clone the code from git to $PROJ first (see deploy/README.md)."; exit 1; }

echo "== Timezone (Kestrel's clock must be IST)"
timedatectl set-timezone Asia/Kolkata

echo "== Packages"
apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3 python3-venv python3-pip curl ufw tar git

echo "== Node.js LTS (builds the dashboard on every deploy)"
if ! command -v npm >/dev/null; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q nodejs
fi
node --version && npm --version

echo "== Swap (extra memory headroom for the pandas models)"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q /swapfile /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "== Kestrel user and files"
id kestrel >/dev/null 2>&1 || useradd --system --home-dir $APP --shell /usr/sbin/nologin kestrel
mkdir -p $APP
systemctl stop kestrel.service 2>/dev/null || true
tar -xzf "$BUNDLE" -C $APP
mkdir -p $APP/backups
chown -R kestrel:kestrel $APP
chmod 600 $APP/APIKey.txt $APP/APISecret.txt $PROJ/.env
chmod 700 $APP/backups
chmod +x $PROJ/deploy/*.sh

echo "== Python environment"
[ -d $APP/venv ] || sudo -u kestrel python3 -m venv $APP/venv
sudo -u kestrel $APP/venv/bin/pip install -q --upgrade pip
sudo -u kestrel $APP/venv/bin/pip install -q -r $PROJ/requirements.txt

echo "== Self-test"
if sudo -u kestrel bash -c "cd $PROJ && $APP/venv/bin/python -m unittest -q tests.test_order_flow tests.test_health tests.test_trade_engine_sides tests.test_prob_model" ; then
  echo "Self-test passed."
else
  echo "Self-test FAILED. Services are installed but check the errors above before trading."
fi

echo "== Services and timers"
install -m 644 $PROJ/deploy/systemd/*.service $PROJ/deploy/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now kestrel.service kestrel-health.timer kestrel-morning.timer kestrel-update.timer kestrel-backup.timer

echo "== Firewall: SSH only (the dashboard is reached through Tailscale, never the open internet)"
ufw allow OpenSSH >/dev/null
ufw --force enable >/dev/null

echo "== Tailscale"
command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh

sleep 5
if curl -s -m 5 http://127.0.0.1:8000/api/live/health >/dev/null; then echo "Kestrel is running."; else
  echo "Kestrel is not answering yet. See: sudo journalctl -u kestrel -n 50"; fi
cat <<MSG

Next:
  1. sudo tailscale up            (open the link it prints and sign in)
  2. sudo tailscale serve --bg 8000
     It prints your private dashboard address, https://<name>.<tailnet>.ts.net
  3. Set that address + /api/kite/callback as the redirect URL in the Kite developer console,
     and add this server's static IP to the allowed IPs there.
MSG
