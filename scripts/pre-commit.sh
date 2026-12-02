#!/usr/bin/env bash
# Pre-commit gate for Troubadour: fast hygiene checks + Playwright user-journey suites.
# Install with: ./scripts/install-hooks.sh
# Optional env overrides:
#   TROUBADOUR_TEST_PYTHON=<path-to-python-with-playwright>
#   TROUBADOUR_PRECOMMIT_JOURNEYS=all|backlog  (default: all)
#   TROUBADOUR_PRECOMMIT_ALL=1                 (force journey run even on docs-only commits)
set -euo pipefail

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

STAGED="$(git diff --cached --name-only --diff-filter=ACMR)"
if [[ -z "$STAGED" ]]; then
  exit 0
fi

# Resolve a Python interpreter (prefer one with Playwright installed).
pick_python() {
  local cand
  for cand in "${TROUBADOUR_TEST_PYTHON:-}" "$ROOT/.venv/bin/python" "$(command -v python3 || true)"; do
    [[ -n "$cand" && -x "$cand" ]] || continue
    if "$cand" -c "import playwright, fastapi, uvicorn, requests" >/dev/null 2>&1; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

BASE_PY="${TROUBADOUR_TEST_PYTHON:-$(command -v python3)}"

echo "[pre-commit] checking file size ceiling (<= 1000 lines)..."
TROUBADOUR_ENV_FILE='' "$BASE_PY" tests/test_file_sizes.py

# Validate staged web/*.js syntax and enforce zero innerHTML assignments.
JS_FILES="$(printf '%s\n' "$STAGED" | grep -E '^web/.*\.js$' || true)"
if [[ -n "$JS_FILES" ]]; then
  echo "[pre-commit] checking staged web JS syntax and innerHTML policy..."
  while IFS= read -r f; do
    [[ -f "$f" ]] || continue
    node --check "$f"
    if grep -nE '\.innerHTML\s*=' "$f"; then
      echo "[pre-commit] ERROR: innerHTML assignment is forbidden in $f" >&2
      exit 1
    fi
  done <<< "$JS_FILES"
fi

# Validate journey graph integrity whenever docs/journeys/*.json exist.
echo "[pre-commit] validating docs/journeys/*.json graphs..."
"$BASE_PY" - <<'PY'
import json
from pathlib import Path

for p in sorted(Path("docs/journeys").glob("J*.json")):
    d = json.loads(p.read_text(encoding="utf-8"))
    vids = {v["id"] for v in d["vertices"]} | {"START"}
    seen = set()
    for e in d["edges"]:
        eid = e["id"]
        assert eid not in seen, f"{p.name}: duplicate edge {eid}"
        seen.add(eid)
        assert e["from"] in vids, f"{p.name}: unknown from {e['from']} on {eid}"
        assert e["to"] in vids, f"{p.name}: unknown to {e['to']} on {eid}"
        assert e.get("expected_before_capture"), f"{p.name}: missing expected_before_capture on {eid}"
        assert e.get("oracle"), f"{p.name}: missing oracle on {eid}"
        assert e.get("personas"), f"{p.name}: missing personas on {eid}"
print("Journey graphs valid.")
PY

if command -v gitleaks >/dev/null 2>&1; then
  echo "[pre-commit] running gitleaks on staged changes..."
  gitleaks protect --staged --no-banner
fi

# Run Playwright user-journey suites when code, web assets, tests, or journey maps change.
NEEDS_JOURNEYS=0
if [[ "${TROUBADOUR_PRECOMMIT_ALL:-0}" == "1" ]]; then
  NEEDS_JOURNEYS=1
elif printf '%s\n' "$STAGED" | grep -qE '^(server/|agentcore/|sandboxctl/|web/|tests/|docs/journeys/J.*\.json$|scripts/pre-commit\.sh$)'; then
  NEEDS_JOURNEYS=1
fi

if [[ "$NEEDS_JOURNEYS" == "1" ]]; then
  if ! PW_PY="$(pick_python)"; then
    echo "[pre-commit] ERROR: no Python interpreter with playwright found." >&2
    echo "  Set TROUBADOUR_TEST_PYTHON=/path/to/venv/bin/python or install playwright." >&2
    exit 1
  fi
  SCOPE="${TROUBADOUR_PRECOMMIT_JOURNEYS:-all}"
  echo "[pre-commit] running Playwright user-journey gate (scope=$SCOPE, python=$PW_PY)..."
  rm -f "$ROOT/shots/journeys/coverage.jsonl"
  export TROUBADOUR_ENV_FILE=''
  export TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS='127.0.0.1,localhost'
  if [[ "$SCOPE" == "backlog" ]]; then
    "$PW_PY" tests/test_journeys_backlog.py
  else
    "$PW_PY" tests/test_journeys_core.py
    "$PW_PY" tests/test_journeys_views.py
    "$PW_PY" tests/test_journeys_backlog.py
  fi
  "$PW_PY" tests/journey_report.py
fi

echo "[pre-commit] all checks passed."
