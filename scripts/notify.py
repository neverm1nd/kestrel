"""Send a message to the Kestrel Telegram chat, optionally with buttons.

Usage: notify.py TEXT [--button "label|callback_data" ...]
Runs as the kestrel user (it reads the bot settings from .env, which only that user can read).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    import httpx
    from dotenv import load_dotenv
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    text, buttons = args[0], []
    i = 1
    while i < len(args):
        if args[i] == "--button" and i + 1 < len(args):
            label, _, data = args[i + 1].partition("|")
            buttons.append({"text": label, "callback_data": data})
            i += 2
        else:
            i += 1
    load_dotenv(ROOT / ".env")
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram not configured", file=sys.stderr)
        return 1
    data = {"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"}
    if buttons:
        data["reply_markup"] = json.dumps({"inline_keyboard": [[b] for b in buttons]})
    r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=15)
    print("sent" if r.status_code == 200 else f"failed: HTTP {r.status_code}")
    return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
