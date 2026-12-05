# Moving Kestrel to an AWS server with a fixed IP

Server: AWS Lightsail, Mumbai (ap-south-1), Linux/Unix > OS only > Ubuntu 24.04, the $12 plan (2 GB).
Kestrel runs at /opt/kestrel/systematic-trading with the Kite key files in /opt/kestrel, the same layout as
D:\ZerodhaTrading. The dashboard is reachable only through Tailscale.

## On the server afterwards
| What | Command |
|---|---|
| Is Kestrel running | `systemctl status kestrel` |
| Live log | `sudo journalctl -u kestrel -f` |
| Restart | `sudo systemctl restart kestrel` |
| Timers | `systemctl list-timers 'kestrel*'` |
| Watchdog log | `tail /opt/kestrel/systematic-trading/data/watchdog.log` |
| Evening update log | `tail /opt/kestrel/systematic-trading/data/daily_update.log` |
| Run a script | `cd /opt/kestrel/systematic-trading && sudo -u kestrel ../venv/bin/python scripts/run_level_scan.py` |

Schedules (IST): health check every minute (restart after 3 failures, Telegram alert), morning check 08:45
weekdays, hourly health 09:00-15:00 weekdays (from Kestrel), evening data update 19:45 weekdays, backup 21:30.

## Code changes (git)
Code lives in a private GitHub repo. Data, .env and the Kite key files never go into git (.gitignore).
1. On the PC, after changes: `git add -A`, `git commit -m "what changed"`, `git push`
2. On the server: `sudo bash /opt/kestrel/systematic-trading/deploy/update.sh`
   It pulls, installs new requirements, reloads the services and restarts Kestrel (asks first in market hours).
Do not edit code directly on the server; make changes on the PC and push.
