#!/usr/bin/env bash
# Run by kestrel-approve.service (as ubuntu) when the bot queues an approval. The bot cannot run the approve
# script itself, because it runs as the kestrel user and the script lives in the home folder.
set -uo pipefail
REPO=/home/ubuntu/kestrel-dev
export KESTREL_DATA_DIR=/opt/kestrel/systematic-trading/data
umask 002
cd "$REPO" || exit 1
PY=/home/ubuntu/.venv-kestrel-test/bin/python
for branch in $("$PY" scripts/feedback_queue.py pop-approvals); do
  echo "$(date -Is) approving $branch"
  bash deploy/approve_feedback.sh "$branch"; rc=$?
  echo "$(date -Is) approve_feedback.sh exit $rc for $branch"
done
