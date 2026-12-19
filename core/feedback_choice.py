"""Answer the feedback agent's questions with taps instead of typing. Each question comes with numbered options.
The owner taps 1, 2, 3... (tap again to unselect), then Done. "Type my own" makes the next message the answer.
Answers are saved to the feedback file as kind "answer" with the question's id, so the agent reads them as before.
State lives in data/feedback_choices.json."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from core import feedback, feedback_queue as fq, outbox

STATE_FILE = fq.DATA_DIR / "feedback_choices.json"
PREFIX = "fbq"


def _state(path: Path | None = None) -> dict:
    p = path or STATE_FILE
    if not p.exists():
        return {"picks": {}, "answered": [], "awaiting": ""}
    return json.loads(p.read_text(encoding="utf-8"))


def _write(state: dict, path: Path | None = None) -> None:
    p = path or STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def ask(about: str, text: str, options: list[str], questions_path: Path | None = None,
        outbox_path: Path | None = None) -> str:
    """Record the question, then queue it for the owner's Telegram with one button per option plus Done and
    Type my own. Returns the question id."""
    qid = fq.add_question(text, about, questions_path, options=options)
    buttons = [[[f"{i}. {label}", f"{PREFIX}:{qid}:{i}"]] for i, label in enumerate(options, 1)]
    buttons.append([["Done", f"{PREFIX}:{qid}:done"], ["Type my own", f"{PREFIX}:{qid}:text"]])
    outbox.enqueue(f"{text}\n\nTap the options you want (several is fine), then Done. Question {qid}.",
                   buttons, outbox_path)
    return qid


def handle_tap(arg: str, path: Path | None = None, questions_path: Path | None = None,
               answers_path: Path | None = None, now: datetime | None = None) -> str:
    """arg is "<qid>:<option>" from a button. Returns the short reply shown to the owner."""
    qid, _, opt = arg.partition(":")
    state = _state(path)
    if qid in state["answered"]:
        return "That question is already answered."
    question = fq.find_question(qid, questions_path)
    if question is None:
        return "I can't find that question."
    options = question.get("options") or []
    if opt == "text":
        state["awaiting"] = qid
        _write(state, path)
        return "Type your answer now. The next message is saved as the answer."
    if opt == "done":
        picks = sorted(set(state["picks"].get(qid, [])))
        if not picks:
            return "Nothing selected yet. Tap an option, or Type my own."
        labels = "; ".join(f"{n}. {options[n - 1]}" for n in picks if n <= len(options))
        _answer(qid, labels, picks, answers_path, now)
        state["answered"].append(qid)
        state["picks"].pop(qid, None)
        _write(state, path)
        return f"Saved: {labels}"
    if not opt.isdigit() or not 1 <= int(opt) <= len(options):
        return "Unknown option."
    n = int(opt)
    picks = set(state["picks"].get(qid, []))
    picks.symmetric_difference_update({n})
    state["picks"][qid] = sorted(picks)
    _write(state, path)
    chosen = ", ".join(str(p) for p in sorted(picks)) or "none"
    return f"Selected: {chosen}. Tap Done when finished."


def take_typed(text: str, path: Path | None = None, answers_path: Path | None = None,
               now: datetime | None = None) -> str | None:
    """If a question is waiting for a typed answer, save this message as that answer and return the reply.
    Returns None when nothing is waiting, so the message goes on as normal."""
    state = _state(path)
    qid = state.get("awaiting") or ""
    if not qid:
        return None
    _answer(qid, text, [], answers_path, now)
    state["answered"].append(qid)
    state["awaiting"] = ""
    _write(state, path)
    return f"Saved answer to question {qid}: {text[:300]}"


def _answer(qid: str, text: str, choices: list[int], answers_path: Path | None,
            now: datetime | None) -> None:
    when = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    feedback.save({"time": when, "kind": "answer", "ref": qid, "text": text, "choices": choices,
                   "source": "button"}, answers_path)
