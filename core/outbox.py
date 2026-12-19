"""Messages the feedback agent and deploy script want to send to the owner. They are written to data/outbox.jsonl,
and the bot (which runs as the kestrel user and can send) sends them on its next pass. No sudo is needed to notify."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime

from core import feedback

OUTBOX_FILE = feedback.DATA_DIR / "outbox.jsonl"


def _rows(path=None) -> list[dict]:
    p = path or OUTBOX_FILE
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def enqueue(text: str, buttons: list | None = None, path=None) -> str:
    """buttons: rows of [label, callback_data]. Returns the message id."""
    p = path or OUTBOX_FILE
    mid = hashlib.sha1(f"{text}{datetime.now().isoformat()}".encode()).hexdigest()[:8]
    row = {"id": mid, "text": text, "buttons": buttons or [], "sent": False,
           "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    if new:
        os.chmod(p, 0o664)  # the bot (kestrel group) must be able to mark rows sent
    return mid


def pending(path=None) -> list[dict]:
    return [r for r in _rows(path) if not r.get("sent")]


def mark_sent(ids: list[str], path=None) -> None:
    p = path or OUTBOX_FILE
    rows = _rows(p)
    for r in rows:
        if r["id"] in ids:
            r["sent"] = True
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def flush(send_fn, path=None) -> int:
    """Send pending messages with send_fn(text, buttons_rows). Returns how many were sent."""
    done = []
    for r in pending(path):
        rows = [[{"text": b[0], "callback_data": b[1]} for b in row] for row in r.get("buttons") or []]
        send_fn(r["text"], rows or None)
        done.append(r["id"])
    if done:
        mark_sent(done, path)
    return len(done)
