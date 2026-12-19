#!/usr/bin/env bash
# Runs after you tap Approve on a feedback change. Merges the agent's branch into main, runs the tests,
# pushes, pulls onto the live server and restarts the service. Refuses during market hours.
# Weekdays: only before 08:45 IST. Weekends: any time (MCX is closed).
# Usage: approve_feedback.sh BRANCH
set -uo pipefail
BRANCH="${1:?usage: approve_feedback.sh BRANCH}"
[[ "$BRANCH" =~ ^feedback/[a-z0-9-]+$ ]] || { echo "bad branch name: $BRANCH" >&2; exit 2; }
AGENT=/home/ubuntu/kestrel-agent            # the clone the feedback agent works in
PY=/home/ubuntu/.venv-kestrel-test/bin/python
KEY=/home/ubuntu/.ssh/kestrel_push
export GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes"
notify() { KESTREL_DATA_DIR=/opt/kestrel/systematic-trading/data /home/ubuntu/.venv-kestrel-test/bin/python scripts/feedback_queue.py notify "$1" >/dev/null || true; }

hm=$(TZ=Asia/Kolkata date +%H%M)
dow=$(TZ=Asia/Kolkata date +%u)   # 1 = Monday ... 7 = Sunday
if [ "$dow" -le 5 ] && [ "$hm" -ge 0845 ]; then
  notify "Deploy of $BRANCH skipped: on weekdays changes go live only after midnight IST. Tap Approve again then."; exit 3
fi

cd "$AGENT" || { notify "Deploy of $BRANCH failed: agent clone missing."; exit 1; }
git fetch -q origin || { notify "Deploy of $BRANCH failed: cannot reach GitHub."; exit 1; }
git checkout -q main && git reset -q --hard origin/main
if ! git merge --no-ff -q "$BRANCH" -m "Merge feedback change $BRANCH"; then
  git merge --abort 2>/dev/null; notify "Deploy of $BRANCH stopped: merge conflict. Nothing was deployed."; exit 1
fi
if ! $PY -m unittest discover -s tests -p "test_*.py" -q >/tmp/kestrel-agent-tests.log 2>&1; then
  git reset -q --hard origin/main
  notify "Deploy of $BRANCH stopped: tests failed. Nothing was deployed. See the test log on the server."; exit 1
fi
git push -q origin main || { notify "Deploy of $BRANCH failed: push to main rejected."; exit 1; }
sg kestrel -c 'cd /opt/kestrel/systematic-trading && GIT_SSH_COMMAND="ssh -i /home/ubuntu/.ssh/kestrel_push -o IdentitiesOnly=yes" git pull --ff-only origin main' >/dev/null 2>&1 \
  || { notify "Deploy of $BRANCH: merged to GitHub, but the live pull failed. Service not restarted."; exit 1; }
sudo -n systemctl restart kestrel && sleep 10
if systemctl is-active -q kestrel; then
  notify "Live now: $BRANCH is merged to main, tests passed, and the service restarted at $(TZ=Asia/Kolkata date +%H:%M) IST."
else
  notify "Restarted after $BRANCH, but the service is not active. Check the server now."; exit 1
fi
