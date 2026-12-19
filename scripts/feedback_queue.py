"""CLI for the feedback agent. Usage:
  feedback_queue.py list                 print unprocessed feedback as JSON lines
  feedback_queue.py mark ID [ID ...]     mark entries handled
  feedback_queue.py ask ABOUT QUESTION [--option "label" ...]
                                         record a question; with options, send it to Telegram with tap buttons
                                         (1, 2, 3..., Done, Type my own) and print its qid
  feedback_queue.py pop-approvals        print and clear the approved branches waiting to be deployed
  feedback_queue.py notify TEXT [--button "label|callback_data" ...]   queue a message for the owner's Telegram
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import feedback_queue as q  # noqa: E402
import json  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__); return 2
    cmd = sys.argv[1]
    if cmd == "list":
        for row in q.unprocessed():
            print(json.dumps(row, ensure_ascii=False))
    elif cmd == "pop-approvals":
        for b in q.pop_approvals():
            print(b)
    elif cmd == "mark":
        q.mark_processed(sys.argv[2:])
        print(f"marked {len(sys.argv) - 2}")
    elif cmd == "notify" and len(sys.argv) >= 3:
        from core import outbox
        buttons, args, i = [], sys.argv[3:], 0
        while i < len(args):
            if args[i] == "--button" and i + 1 < len(args):
                label, _, data = args[i + 1].partition("|")
                buttons.append([[label, data]])
                i += 2
            else:
                i += 1
        print(outbox.enqueue(sys.argv[2], buttons))
    elif cmd == "ask" and len(sys.argv) >= 4:
        from core import feedback_choice
        args = sys.argv[4:]
        options = [args[i + 1] for i in range(len(args) - 1) if args[i] == "--option"]
        if options:
            print(feedback_choice.ask(sys.argv[2], sys.argv[3], options))
        else:
            print(q.add_question(sys.argv[3], sys.argv[2]))
    else:
        print(__doc__); return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
