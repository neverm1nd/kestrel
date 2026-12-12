"""
Evening data update, started by the watchdog at 19:45 on weekdays (or run by hand):

    python scripts\\daily_update.py

1. NSE F&O bhavcopy for recent days (futures, index options) and the F&O membership list
2. Global indices and NSE participant-wise OI
3. Kite candles and the level scan (offline from the cache if Kite is not logged in), MCX candles,
   and the chart data pack and charts for the daily report (reports/daily/<date>_data.md, charts/)
4. Strike probability model refresh (data\\prob_model\\latest.json)
5. NSE stock options, delivery and MWPL (data\\nse_extra), and the results of shared trade ideas (data\\ideas)
Each step runs on its own; one failing does not stop the rest. Log: data\\daily_update.log.
A Telegram message is sent only if a step fails. Read-only: nothing here places orders.
"""
from __future__ import annotations

import json
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "data" / "daily_update.log"


def log(msg: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(name: str, args: list, timeout: int = 3600) -> bool:
    log(f"{name}: started")
    try:
        p = subprocess.run([sys.executable, *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        tail = (p.stdout or "").strip().splitlines()[-3:] + (p.stderr or "").strip().splitlines()[-3:]
        log(f"{name}: {'ok' if p.returncode == 0 else 'FAILED (exit ' + str(p.returncode) + ')'} | " + " / ".join(tail))
        return p.returncode == 0
    except Exception as e:
        log(f"{name}: FAILED ({type(e).__name__}: {e})")
        return False


def _env(key: str) -> str | None:
    env = ROOT / ".env"
    if not env.exists():
        return None
    for line in env.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith(key + "="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def telegram(text: str) -> None:
    token, chat = _env("TELEGRAM_BOT_TOKEN"), _env("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=15)
    except Exception as e:
        log(f"Telegram message not sent ({type(e).__name__})")


def kite_logged_in() -> bool:
    tok = ROOT / "data" / "kite_token.json"
    try:
        return json.loads(tok.read_text()).get("date") == date.today().isoformat()
    except Exception:
        return False


def main() -> int:
    start = (date.today() - timedelta(days=15)).isoformat()
    results = {
        "NSE F&O files": run("NSE F&O files", ["scripts/fetch_nse_fo.py", "--start", start, "--what", "all"]),
        "Market context": run("Market context", ["scripts/fetch_macro.py", "--start", start]),
        "NSE stock options, delivery, MWPL": run("NSE stock options, delivery, MWPL",
                                                 ["-m", "levels.nse_extra", "--start", start]),
        "Level scan": run("Level scan", ["scripts/run_level_scan.py"] + ([] if kite_logged_in() else ["--offline"])),
        **({"MCX candles": run("MCX candles", ["scripts/fetch_mcx.py"])} if kite_logged_in() else {}),
        **({"Minute candles": run("Minute candles", ["scripts/fetch_minute.py"])} if kite_logged_in() else {}),
        "Chart data pack": run("Chart data pack", ["scripts/chart_trader_report.py"]),
        "Probability model": run("Probability model", ["scripts/run_prob_model.py"]),
        "Trial registry": run("Trial registry", ["scripts/seed_trials.py"]),
        "Idea scores": run("Idea scores", ["scripts/score_ideas.py"]),
    }
    failed = [k for k, ok in results.items() if not ok]
    if not kite_logged_in():
        log("Kite was not logged in today, so candles were not refreshed (scan used the cache).")
    if failed:
        telegram(f"Kestrel evening data update: {len(failed)} step(s) failed: {', '.join(failed)}. "
                 "See data\\daily_update.log.")
    log("Daily update finished" + (f" with failures: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
