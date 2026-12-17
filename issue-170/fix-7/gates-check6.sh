#!/usr/bin/bash
# The repository's own gates, re-run on an unchanged tree at 8b7c17f (round 6).
set -u
R=/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170
cd "$R" || exit 1
echo "== HEAD: $(git rev-parse HEAD) (tree clean: $([ -z "$(git status --porcelain)" ] && echo yes || echo NO))"
echo "== tests/test_pr_evidence.py"
/tmp/tbv6/bin/python tests/test_pr_evidence.py > /tmp/previdence-check6.log 2>&1; rc=$?
echo "  PASS=$(grep -c '^PASS' /tmp/previdence-check6.log) FAIL=$(grep -c '^FAIL' /tmp/previdence-check6.log) exit=$rc"
echo "== tests/test_pr_title.py";    /tmp/tbv6/bin/python tests/test_pr_title.py | tail -1;    echo "exit=${PIPESTATUS[0]}"
echo "== tests/test_commit_subject.py"; /tmp/tbv6/bin/python tests/test_commit_subject.py | tail -1; echo "exit=${PIPESTATUS[0]}"
echo "== tests/test_extension_worker.py"
/tmp/tbv6/bin/python tests/test_extension_worker.py > /tmp/worker-check6.log 2>&1; rc=$?
echo "  PASS=$(grep -c '^PASS' /tmp/worker-check6.log) FAIL=$(grep -c '^FAIL' /tmp/worker-check6.log) exit=$rc"
echo "== scripts/check_docs.py (the way ci.yml runs it)"; /tmp/tbv6/bin/python scripts/check_docs.py | tail -1; echo "exit=${PIPESTATUS[0]}"
echo "== tests/test_docs_gate.py";   /tmp/tbv6/bin/python tests/test_docs_gate.py | tail -1;   echo "exit=${PIPESTATUS[0]}"
echo "== tests/test_ci_gate.py";     /tmp/tbv6/bin/python tests/test_ci_gate.py | tail -1;     echo "exit=${PIPESTATUS[0]}"
echo "== tests/test_file_sizes.py";  /tmp/tbv6/bin/python tests/test_file_sizes.py | tail -1;  echo "exit=${PIPESTATUS[0]}"
echo "== ruff (0.17.6, the version CI pins)"
/tmp/tbv6/bin/ruff check --select E9,F server agentcore sandboxctl scripts tests docs/spikes/html; echo "exit=$?"
echo "== compileall"; python3 -m compileall -q server agentcore tests sandboxctl scripts; echo "exit=$?"
echo "== checker on the head's commit subject"
git log -1 --format=%s > /tmp/subject-check6.txt
/tmp/tbv6/bin/python -I scripts/check_pr_evidence.py --commit-message /tmp/subject-check6.txt; echo "exit=$?"
echo "== checker on the published description and the live title"
/tmp/tbv6/bin/python -I scripts/check_pr_evidence.py --body /mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/pr-description.md \
  --title "$(cat /mnt/hdd/projects/active/work-o-tron/jobs/Daxiongmao87__troubadour/170/pr-title.txt)"; echo "exit=$?"
echo "== git status"; git status --short --branch
