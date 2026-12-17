#!/usr/bin/bash
# The repository's own gates, re-run on head 1de50e5 (round 7). Nothing in the
# tree was edited this round: `git status --porcelain` must stay empty.
set -u
R=/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170
J=/mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170
PY=/tmp/tb7/bin/python
cd "$R" || exit 1
echo "== HEAD: $(git rev-parse HEAD)  (branch $(git branch --show-current), $(git status --porcelain | wc -l) paths changed)"
echo "== upstream: $(git rev-parse origin/work-o-tron/issue-170)  ahead/behind: $(git rev-list --left-right --count origin/work-o-tron/issue-170...HEAD)"
for t in tests/test_extension_worker.py tests/test_extension_runtime.py tests/test_extension_grants.py \
         tests/test_extension_lifecycle.py tests/test_extension_packages.py tests/test_pr_evidence.py \
         tests/test_pr_title.py tests/test_commit_subject.py tests/test_docs_gate.py tests/test_ci_gate.py \
         tests/test_file_sizes.py; do
  echo "== $t"
  $PY "$t" > "/tmp/g7-$(basename "$t").log" 2>&1; rc=$?
  if grep -q '^TOTAL' "/tmp/g7-$(basename "$t").log"; then
    echo "  exit=$rc  $(grep '^TOTAL' "/tmp/g7-$(basename "$t").log" | tail -1)"
  else
    echo "  exit=$rc  PASS=$(grep -c '^PASS' "/tmp/g7-$(basename "$t").log") FAIL=$(grep -c '^FAIL' "/tmp/g7-$(basename "$t").log")"
  fi
done
echo "== scripts/check_docs.py (the way ci.yml runs it)"; $PY scripts/check_docs.py | tail -1; echo "exit=${PIPESTATUS[0]}"
echo "== ruff 0.17.6 (CI's pin), the CI invocation"
/tmp/tb7/bin/ruff check --select E9,F server agentcore sandboxctl scripts tests docs/spikes/html; echo "exit=$?"
echo "== compileall"; /tmp/tb7/bin/python -m compileall -q server agentcore sandboxctl scripts tests; echo "exit=$?"
echo "== JS syntax (CI lint step)"; fail=0; for f in web/*.js; do node --check "$f" || fail=1; done; echo "node --check all web/*.js: exit=$fail"
echo "== check_pr_evidence.py on the head's commit subject"
git log -1 --format=%s > /tmp/g7-subject.txt
$PY -I scripts/check_pr_evidence.py --commit-message /tmp/g7-subject.txt; echo "exit=$?"
echo "== check_pr_evidence.py on both commits' subjects"
git log -2 --format=%s | while read -r s; do printf '%s\n' "$s" > /tmp/g7-one.txt; printf '  %-70s ' "$s"; $PY -I scripts/check_pr_evidence.py --commit-message /tmp/g7-one.txt >/dev/null; echo "exit=$?"; done
echo "== extension suites through the project runner"
$PY tests/run_all.py --fast /tmp/g7-runall extension; echo "exit=$?"
echo "== git status after the run"; git status --porcelain; echo "(empty above = tree unchanged)"
