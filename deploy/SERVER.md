# Kestrel server runbook

## Where Kestrel runs
- Server: AWS EC2 (Mumbai), public IP 13.201.51.46, Ubuntu 24.04.
- Runs as systemd service `kestrel` (uvicorn on 127.0.0.1:8000).
- Dashboard: https://ip-172-26-11-98.tail066935.ts.net/ (Tailscale only).
- Only the server runs Kestrel. The PC copy and the PC watchdog task are disabled.
  Two copies polling the same Telegram bot cause "409 Conflict" errors.

## Access
- Kite redirect URL: https://ip-172-26-11-98.tail066935.ts.net/api/kite/callback
- Kite static (allowed) IP: 13.201.51.46. Kite rejects orders from any other IP.
- Tailscale must be running on the PC to open the dashboard.

## Routine checks
- Service status: sudo systemctl status kestrel
- Recent logs: sudo journalctl -u kestrel -n 50 --no-pager
- Telegram: /health and /status

## Updating code
1. On the PC: git add -A, git commit -m "...", git push
2. On the server: sudo bash /opt/kestrel/systematic-trading/deploy/update.sh
   The script asks before restarting during market hours (09:00-15:30 weekdays).

## Never
- Never commit .env, APIKey.txt, APISecret.txt, *.pem or data/.
- Never run Kestrel on the PC and the server at the same time.
