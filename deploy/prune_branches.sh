#!/usr/bin/env bash
# Weekly branch cleanup. A branch is deleted only when BOTH hold:
#   1. it is fully merged into origin/main (every commit is already in main), and
#   2. its last commit is older than MAX_AGE_DAYS (default 7).
# main and HEAD are never touched. Local and GitHub (remote) branches are both covered.
# Every deletion is logged. Use --dry-run to see what would go without deleting anything.
#
# Usage: deploy/prune_branches.sh [--dry-run] [--repo PATH] [--max-age-days N]
set -euo pipefail

REPO="/home/ubuntu/kestrel-agent"
MAX_AGE_DAYS=7
DRY_RUN=0
LOG_DIR="${HOME}/.local/state/kestrel-prune"
LOG="${LOG_DIR}/prune.log"
KEEP_RE='^(main|HEAD)$'

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --repo) REPO="$2"; shift 2 ;;
    --max-age-days) MAX_AGE_DAYS="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

mkdir -p "$LOG_DIR"
log() { echo "$(date '+%Y-%m-%d %H:%M:%S %Z') $*" | tee -a "$LOG"; }

cd "$REPO"
export GIT_SSH_COMMAND="ssh -i /home/ubuntu/.ssh/kestrel_push -o IdentitiesOnly=yes"
git fetch -q origin --prune

cutoff=$(date -d "-${MAX_AGE_DAYS} days" +%s)
log "start: dry_run=${DRY_RUN} max_age_days=${MAX_AGE_DAYS} repo=${REPO}"

# Returns 0 if the branch is safe to delete: merged into origin/main and older than the cutoff.
is_prunable() {
  local ref="$1"
  git merge-base --is-ancestor "$ref" origin/main || return 1
  local last
  last=$(git log -1 --format=%ct "$ref")
  [ "$last" -lt "$cutoff" ]
}

# Remote branches on GitHub
while read -r ref; do
  name="${ref#origin/}"
  [[ "$name" =~ $KEEP_RE ]] && continue
  [ "$name" = "HEAD" ] && continue
  if is_prunable "$ref"; then
    if [ "$DRY_RUN" = 1 ]; then
      log "would delete remote: $name ($(git log -1 --format='%h %cd' --date=short "$ref"))"
    else
      if git push -q origin --delete "$name"; then
        log "deleted remote: $name (last commit $(git log -1 --format='%h %cd' --date=short "$ref"))"
      else
        log "FAILED to delete remote: $name"
      fi
    fi
  fi
done < <(git for-each-ref --format='%(refname:short)' refs/remotes/origin | grep '^origin/' | grep -v '^origin/HEAD$')

# Local branches
current=$(git rev-parse --abbrev-ref HEAD)
while read -r name; do
  [[ "$name" =~ $KEEP_RE ]] && continue
  [ "$name" = "$current" ] && { log "skip local (checked out): $name"; continue; }
  if is_prunable "refs/heads/$name"; then
    if [ "$DRY_RUN" = 1 ]; then
      log "would delete local: $name"
    else
      git branch -D "$name" >/dev/null && log "deleted local: $name"
    fi
  fi
done < <(git for-each-ref --format='%(refname:short)' refs/heads)

log "done"
