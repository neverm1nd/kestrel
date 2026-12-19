#!/usr/bin/env bash
# Runs the feedback agent after market close: reads new Telegram feedback, makes changes on a branch in the
# agent clone, tests them, and asks the owner on Telegram. Nothing is merged or deployed here.
set -euo pipefail
umask 002   # files written here (outbox, queue) must stay writable by the kestrel group
CLAUDE_BIN="${CLAUDE_BIN:-/home/ubuntu/.local/bin/claude}"
AGENT=/home/ubuntu/kestrel-agent
export KESTREL_DATA_DIR=/opt/kestrel/systematic-trading/data   # the live feedback file and queue state
export GIT_SSH_COMMAND="ssh -i /home/ubuntu/.ssh/kestrel_push -o IdentitiesOnly=yes"
[ -d "$AGENT/.git" ] || git clone -q git@github.com:neverm1nd/kestrel.git "$AGENT"
cd "$AGENT"
git fetch -q origin && git checkout -q main && git reset -q --hard origin/main
rc=0
"$CLAUDE_BIN" -p "Run the feedback-agent skill now." \
  --allowedTools "Read,Glob,Grep,Edit,Write,Bash(git status:*),Bash(git diff:*),Bash(git add:*),Bash(git commit:*),Bash(git checkout:*),Bash(git branch:*),Bash(git log:*),Bash(git ls-files:*),Bash(git rev-parse:*),Bash(git show:*),Bash(/home/ubuntu/.venv-kestrel-test/bin/python -m unittest:*),Bash(/home/ubuntu/.venv-kestrel-test/bin/python scripts/feedback_queue.py:*),Bash(/home/ubuntu/.venv-kestrel-test/bin/python scripts/feedback_queue.py:*)" \
  --disallowedTools "Bash(git push:*),Bash(git merge:*),Bash(sudo:*),Bash(systemctl:*),Bash(rm -rf:*)" || rc=$?
# If the agent stopped early (a refused command, or any error), tell the owner instead of failing silently.
if [ "$rc" -ne 0 ]; then
  "/home/ubuntu/.venv-kestrel-test/bin/python" scripts/feedback_queue.py notify \
    "Feedback agent stopped early (exit $rc). Your feedback is still waiting and will be retried at the next run."
fi
exit "$rc"
