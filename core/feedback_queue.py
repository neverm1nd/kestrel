"""The queue the feedback agent works from: unprocessed feedback, the questions it has asked, and the
approval decisions. Files live in data/ and are never committed."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path

from core import feedback

DATA_DIR = feedback.DATA_DIR
STATE_FILE = DATA_DIR / "feedback_state.json"
QUESTIONS_FILE = DATA_DIR / "feedback_questions.jsonl"
DECISIONS_FILE = DATA_DIR / "feedback_decisions.jsonl"
APPROVE_QUEUE = DATA_DIR / "approve_queue.txt"   # one branch per line; the approve service (ubuntu) reads it
BRANCH_RE = re.compile(r"^feedback/[a-z0-9-]+$")


def entry_id(entry: dict) -> str:
    return hashlib.sha1(json.dumps(entry, sort_keys=True).encode()).hexdigest()[:12]


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def unprocessed(feedback_path: Path | None = None, state_path: Path | None = None) -> list[dict]:
    """Feedback entries (kind feedback or answer) not yet handled by the agent, oldest first, with ids."""
    rows = _read_jsonl(feedback_path or feedback.FEEDBACK_FILE)
    state_file = state_path or STATE_FILE
    done = set(json.loads(state_file.read_text())["processed"]) if state_file.exists() else set()
    out = []
    for r in rows:
        i = entry_id(r)
        if i not in done:
            out.append({**r, "id": i})
    return out


def mark_processed(ids: list[str], state_path: Path | None = None) -> None:
    state_file = state_path or STATE_FILE
    done = set(json.loads(state_file.read_text())["processed"]) if state_file.exists() else set()
    done.update(ids)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps({"processed": sorted(done)}))


def add_question(text: str, about: str, path: Path | None = None, options: list[str] | None = None) -> str:
    qid = hashlib.sha1(f"{text}{datetime.now().isoformat()}".encode()).hexdigest()[:6]
    _append(path or QUESTIONS_FILE, {"qid": qid, "question": text, "about": about, "options": options or [],
                                     "asked": datetime.now().strftime("%Y-%m-%d %H:%M")})
    return qid


def find_question(qid: str, path: Path | None = None) -> dict | None:
    for row in _read_jsonl(path or QUESTIONS_FILE):
        if row.get("qid") == qid:
            return row
    return None


def record_decision(branch: str, decision: str, path: Path | None = None) -> None:
    _append(path or DECISIONS_FILE, {"branch": branch, "decision": decision,
                                     "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


def deploy_allowed(now: datetime) -> bool:
    """Weekends: any time (MCX is closed). Weekdays: only after midnight and before pre-market (00:00 to 08:44),
    because MCX trades until late evening and a restart could interrupt it."""
    if now.weekday() >= 5:
        return True
    return now.hour * 60 + now.minute < 8 * 60 + 45


def in_market_hours(now: datetime) -> bool:
    """Kept for callers that ask about NSE hours only: weekdays 09:15 to 15:30 IST."""
    return now.weekday() < 5 and 9 * 60 + 15 <= now.hour * 60 + now.minute <= 15 * 60 + 30


def queue_approval(branch: str, path: Path | None = None) -> None:
    """Called by the bot when the owner taps Approve. The bot runs as kestrel and cannot run the approve script,
    so it only writes the branch name here; the approve service runs the script as ubuntu."""
    if not BRANCH_RE.match(branch):
        raise ValueError(f"bad branch name: {branch}")
    p = path or APPROVE_QUEUE
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(branch + "\n")
    try:
        os.chmod(p, 0o664)
    except OSError:
        pass


def pop_approvals(path: Path | None = None) -> list[str]:
    """Take every queued branch and clear the queue. The file is renamed first, so an approval tapped while this
    runs is kept for the next pass rather than lost."""
    p = path or APPROVE_QUEUE
    if not p.exists():
        return []
    taken = p.with_name(p.name + ".taking")
    os.replace(p, taken)
    branches = []
    for line in taken.read_text(encoding="utf-8").splitlines():
        b = line.strip()
        if BRANCH_RE.match(b) and b not in branches:
            branches.append(b)
    taken.unlink(missing_ok=True)
    return branches
