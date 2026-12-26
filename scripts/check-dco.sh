#!/usr/bin/env bash
# Fails if any commit in BASE..HEAD lacks a Signed-off-by line matching its author.
# Usage: scripts/check-dco.sh [base-ref]   (default origin/main)
set -euo pipefail
base="${1:-origin/main}"
bad=0
for c in $(git rev-list --no-merges "$base"..HEAD); do
  author=$(git log -1 --format='%an <%ae>' "$c")
  if ! git log -1 --format=%B "$c" | grep -qiF "Signed-off-by: $author"; then
    echo "Missing or mismatched sign-off: $(git log -1 --format='%h %s' "$c") (author $author)"
    bad=1
  fi
done
[ "$bad" = 0 ] && echo "DCO OK" || { echo "Fix with: git rebase --signoff $base"; exit 1; }
