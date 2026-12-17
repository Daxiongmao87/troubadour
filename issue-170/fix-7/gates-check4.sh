#!/usr/bin/env bash
# Round 4 sanity pass over the head of PR #562. No repository file changed this
# round (the point is about the `PR evidence` check, which reads the pull-request
# title and body from the event payload), so this only shows that the head the CI
# runs went green on is healthy in this VM too.
set -u
REPO=/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170
PY=${PY:-/tmp/tbv/bin/python}
RUFF=${RUFF:-/tmp/tbv/bin/ruff}
OUT=${1:-/tmp/c4/gates-check4.log}
mkdir -p "$(dirname "$OUT")"
cd "$REPO" || exit 1
exec > "$OUT" 2>&1

echo "== environment"; python3 --version; "$PY" --version; "$RUFF" --version; date -u +%FT%TZ
for suite in tests/test_extension_worker.py tests/test_pr_evidence.py tests/test_pr_title.py tests/test_commit_subject.py; do
  echo; echo "== $suite"
  out=$("$PY" "$suite" 2>&1); rc=$?
  echo "$out" | grep -c '^PASS' | sed 's/^/PASS lines: /'
  echo "$out" | grep -c '^FAIL' | sed 's/^/FAIL lines: /'
  echo "$out" | tail -2
  echo "exit=$rc"
done
echo; echo "== tests/run_all.py --fast extension"
out=$(RETRIES=1 "$PY" tests/run_all.py --fast /tmp/c4/run-fast extension 2>&1); rc=$?
echo "$out" | tail -8; echo "exit=$rc"
echo; echo "== scripts/check_docs.py"
"$PY" scripts/check_docs.py 2>&1 | tail -2; echo "exit=${PIPESTATUS[0]}"
echo; echo "== ruff check --select E9,F (CI's selection)"
"$RUFF" check --select E9,F server agentcore sandboxctl scripts tests docs/spikes/html; echo "exit=$?"
echo; echo "== python -m compileall -q"
"$PY" -m compileall -q server agentcore tests sandboxctl scripts docs/spikes/html > /dev/null; echo "exit=$?"
echo; echo "== the PR evidence checker on this head's commit subject"
"$PY" -I scripts/check_pr_evidence.py --commit-message <(git log -1 --format=%s); echo "exit=$?"
echo; echo "== git status (nothing to commit this round unless the report says so)"
git status --short --branch
git log --oneline -1
