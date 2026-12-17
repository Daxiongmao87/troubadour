#!/usr/bin/env bash
# Round 3 sanity pass over the head of PR #562 (no code change this round, so this
# only shows that the head the checks ran on is healthy locally too).
# Needs requirements-dev.txt in a venv and iproute2 (`ss`) for tests/run_all.py.
set -u
REPO=/mnt/hdd/projects/active/work-o-tron/worktrees/Daxiongmao87__troubadour-170
PY=${PY:-/tmp/tbv/bin/python}
RUFF=${RUFF:-/tmp/tbv/bin/ruff}
OUT=${1:-/tmp/c3/gates-check3.log}
mkdir -p "$(dirname "$OUT")"
cd "$REPO" || exit 1
exec > "$OUT" 2>&1

echo "== environment"; python3 --version; "$RUFF" --version; date -u +%FT%TZ
for suite in tests/test_extension_worker.py tests/test_pr_evidence.py tests/test_pr_title.py tests/test_commit_subject.py; do
  echo; echo "== $suite"
  out=$("$PY" "$suite" 2>&1); rc=$?
  echo "$out" | grep -c '^PASS' | sed 's/^/PASS lines: /'
  echo "$out" | grep -c '^FAIL' | sed 's/^/FAIL lines: /'
  echo "$out" | tail -2
  echo "exit=$rc"
done
echo; echo "== tests/run_all.py --fast extension"
out=$(RETRIES=1 "$PY" tests/run_all.py --fast /tmp/c3/run-fast extension 2>&1); rc=$?
echo "$out" | tail -8; echo "exit=$rc"
echo; echo "== scripts/check_docs.py"
"$PY" scripts/check_docs.py 2>&1 | tail -2; echo "exit=${PIPESTATUS[0]}"
echo; echo "== tests/test_docs_gate.py / test_ci_gate.py / test_file_sizes.py"
"$PY" tests/test_docs_gate.py 2>&1 | tail -1
"$PY" tests/test_ci_gate.py 2>&1 | tail -1
"$PY" tests/test_file_sizes.py 2>&1 | tail -1
echo; echo "== ruff check --select E9,F (CI's selection)"
"$RUFF" check --select E9,F server agentcore sandboxctl scripts tests docs/spikes/html; echo "exit=$?"
echo; echo "== python -m compileall -q"
"$PY" -m compileall -q server agentcore tests sandboxctl scripts docs/spikes/html > /dev/null; echo "exit=$?"
echo; echo "== node --check web/*.js (CI's lint job)"
for f in web/*.js; do node --check "$f" || echo "FAILED $f"; done; echo "checked $(ls web/*.js | wc -l) files"
echo; echo "== git status (nothing to commit this round unless noted in the report)"
git status --short --branch
git log --oneline -1
