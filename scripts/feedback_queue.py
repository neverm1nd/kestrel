"""CLI for the feedback agent. Usage:
  feedback_queue.py list                 print unprocessed feedback as JSON lines
  feedback_queue.py mark ID [ID ...]     mark entries handled
  feedback_queue.py ask ABOUT QUESTION   record a question; prints its qid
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
    elif cmd == "mark":
        q.mark_processed(sys.argv[2:])
        print(f"marked {len(sys.argv) - 2}")
    elif cmd == "ask" and len(sys.argv) >= 4:
        print(q.add_question(sys.argv[3], sys.argv[2]))
    else:
        print(__doc__); return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
