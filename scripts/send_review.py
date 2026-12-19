"""Send a daily review report summary to the Kestrel Telegram chat.

Usage: send_review.py REPORT_PATH [--dry-run]

Reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID from the project's .env (same as the app does).
Sends the first lines of the report as one short message. Never prints the token.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


PUBLIC_URL = "https://ip-172-26-11-98.tail066935.ts.net"  # Tailscale name of the dashboard (same as the app's default)


def summary(report: Path) -> str:
    lines = [l.rstrip() for l in report.read_text(encoding="utf-8").splitlines() if l.strip()]
    head = lines[:12]
    # the HTML version lives under reports/daily and is served at /reports/file/<name>
    html_page = ROOT / "reports" / "daily" / f"{report.stem}.html"
    if html_page.exists():
        link = f"{PUBLIC_URL}/reports/file/{html_page.name}"
        tail = f"\n\nFull report (Tailscale on): {link}"
    else:
        tail = f"\n\nFull report file: {report}"
    return "\n".join(head)[:3500] + tail


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    report = Path(sys.argv[1])
    dry = "--dry-run" in sys.argv
    text = summary(report)
    if dry:
        print(text)
        return 0
    import os
    import httpx
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat = os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram not configured; nothing sent.", file=sys.stderr)
        return 1
    r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                   data={"chat_id": chat, "text": text, "disable_notification": "true"}, timeout=15)
    print("sent" if r.status_code == 200 else f"failed: HTTP {r.status_code}")
    return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
