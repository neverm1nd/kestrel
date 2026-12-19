"""Feedback capture: Telegram messages you send to improve Kestrel.

A text message that starts with #feedback, or any voice note in your chat, is saved to data/feedback.jsonl
with the time and your open positions. Voice notes are transcribed with the Gemini API (GEMINI_API_KEY from
the server's .env). Nothing here places orders or changes code. The feedback agent reads this file later.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("KESTREL_DATA_DIR") or (ROOT / "data"))   # the agent points this at the live data
FEEDBACK_FILE = DATA_DIR / "feedback.jsonl"
TAG = "#feedback"
GEMINI_MODEL = "gemini-2.5-flash"   # check Google's current model list if this stops working
_PROMPT = "Transcribe this audio exactly as spoken. Reply with the transcript only, no comments."


def save(entry: dict, path: Path | None = None) -> None:
    path = path or FEEDBACK_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def transcribe(audio: bytes, mime: str, api_key: str, timeout: int = 60) -> str:
    body = {"contents": [{"parts": [
        {"text": _PROMPT},
        {"inline_data": {"mime_type": mime, "data": base64.b64encode(audio).decode()}},
    ]}]}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": api_key})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()


ANSWER_TAG = "#answer"


def is_feedback(msg: dict) -> bool:
    if msg.get("voice"):
        return True
    t = (msg.get("text") or "").strip().lower()
    return t.startswith(TAG) or t.startswith(ANSWER_TAG)


def handle(msg: dict, token: str, send, positions_text, path: Path | None = None) -> None:
    """Save one feedback message and reply in the chat. Runs in a background thread; never dies silently."""
    try:
        _handle(msg, token, send, positions_text, path)
    except Exception as e:
        send(f"Feedback not saved, something went wrong: {e}", False)


def _handle(msg: dict, token: str, send, positions_text, path: Path | None = None) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        positions = (positions_text() or "")[:600]
    except Exception:
        positions = "(positions unavailable)"
    if msg.get("voice"):
        try:
            audio = _fetch_voice(token, msg["voice"]["file_id"])
            text = transcribe(audio, msg["voice"].get("mime_type", "audio/ogg"), os.getenv("GEMINI_API_KEY", ""))
            source = "voice"
        except Exception as e:
            send(f"Feedback voice note not saved: {e}", False)
            return
    else:
        raw = (msg.get("text") or "").strip()
        if raw.lower().startswith(ANSWER_TAG):      # "#answer <qid> text": reply to a question from the agent
            parts = raw[len(ANSWER_TAG):].strip().split(maxsplit=1)
            qid, body = (parts[0], parts[1]) if len(parts) == 2 else ("", "")
            save({"time": now, "kind": "answer", "ref": qid, "text": body, "source": "text"}, path)
            send(f"Saved answer to question {qid or '?'}: {body[:300]}", True)
            return
        text = raw[len(TAG):].strip()
        source = "text"
    save({"time": now, "kind": "feedback", "source": source, "text": text, "positions": positions}, path)
    send(f"Saved feedback ({source}): {text[:300]}", True)


def _call(token: str, method: str, payload: dict) -> dict:
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                 data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def _fetch_voice(token: str, file_id: str, attempts: int = 3) -> bytes:
    """Download a voice note from Telegram. Connection resets (errno 104) are common, so retry with a pause."""
    import time
    last = None
    for i in range(attempts):
        try:
            info = _call(token, "getFile", {"file_id": file_id})
            with urllib.request.urlopen(
                    f"https://api.telegram.org/file/bot{token}/{info['result']['file_path']}", timeout=60) as r:
                return r.read()
        except Exception as e:        # network blips: the next attempt usually works
            last = e
            time.sleep(2 * (i + 1))
    raise last
