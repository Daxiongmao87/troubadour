#!/usr/bin/env bash
# Round 5: the repository's own gates at the head CI ran on (8b7c17f), plus the
# CI command of the failed job replayed on the body this description now has.
# usage: bash gates-check5.sh <logfile>
set -u
ROOT=/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170
JOBS=/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170
PY=${PY:-/tmp/tbv5/bin/python}
TITLE=$(cat "$JOBS/pr-title.txt")
cd "$ROOT" || exit 1
for cmd in "tests/test_pr_evidence.py" "tests/test_pr_title.py" "tests/test_commit_subject.py" \
           "scripts/check_docs.py" "tests/test_file_sizes.py"; do
  echo "=== $PY $cmd"
  "$PY" $cmd 2>&1 | tail -2
  echo "--- exit=${PIPESTATUS[0]}"
done
echo "=== $PY tests/run_all.py --fast /tmp/evid5c extension"
"$PY" tests/run_all.py --fast /tmp/evid5c extension 2>&1 | tail -2
echo "--- exit=${PIPESTATUS[0]}"
echo "=== /tmp/tbv5/bin/ruff check --select E9,F server agentcore sandboxctl scripts tests docs/spikes/html"
/tmp/tbv5/bin/ruff check --select E9,F server agentcore sandboxctl scripts tests docs/spikes/html 2>&1 | tail -2
echo "--- exit=${PIPESTATUS[0]}"
echo "=== $PY -m compileall -q server agentcore tests sandboxctl scripts"
"$PY" -m compileall -q server agentcore tests sandboxctl scripts 2>&1 | tail -2
echo "--- exit=${PIPESTATUS[0]}"
echo "=== git show -s --format=%s HEAD | $PY scripts/check_pr_evidence.py --commit-message -"
git show -s --format=%s HEAD > /tmp/head-subject-check5.txt
"$PY" scripts/check_pr_evidence.py --commit-message /tmp/head-subject-check5.txt
echo "--- exit=$?"
echo "=== python3 -I scripts/check_pr_evidence.py --body \$JOBS/pr-description.md --title \"\$TITLE\""
python3 -I scripts/check_pr_evidence.py --body "$JOBS/pr-description.md" --title "$TITLE"
echo "--- exit=$?"
echo "=== git status --short --branch && git rev-parse HEAD"
git status --short --branch
git rev-parse HEAD
