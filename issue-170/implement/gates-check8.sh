#!/bin/bash
# The repository's own gates, run at this branch's working tree.
# See CONTRIBUTING.md "What CI runs": lint, docs, tests (no browser).
set -u
VENV=/tmp/venv
echo "## lint: ruff --select E9,F (CI's lint job command)"
$VENV/bin/ruff check --select E9,F server agentcore sandboxctl scripts tests; echo "exit=$?"
echo "## lint: compileall"
$VENV/bin/python -m compileall -q server agentcore tests > /dev/null; echo "exit=$?"
echo "## lint: node --check web/*.js"
fail=0; for f in web/*.js; do node --check "$f" || { echo "JS FAIL $f"; fail=1; }; done; echo "exit=$fail"
echo "## docs: scripts/check_docs.py (CI's docs job command)"
$VENV/bin/python scripts/check_docs.py; echo "exit=$?"
echo "## suites this change owns"
for s in test_extension_worker test_extension_packages test_extension_runtime test_extension_live test_extension_lifecycle; do
  $VENV/bin/python tests/$s.py > /tmp/gate-$s.log 2>&1
  echo "$s exit=$? pass=$(grep -c '^PASS' /tmp/gate-$s.log) fail=$(grep -c '^FAIL' /tmp/gate-$s.log)"
done
