#!/usr/bin/env bash
# protect_main.sh - apply .github/rulesets/main.json to a repository's default branch.
#
#   scripts/protect_main.sh                      # the repository of the current checkout
#   scripts/protect_main.sh OWNER/REPO
#   REVIEWS=N scripts/protect_main.sh            # override the approving-review count
#
# Needs the GitHub CLI logged in with admin rights on the repository. Rulesets on a
# private repository need a paid plan; on a public repository they are free. Re-running
# updates the ruleset of the same name instead of adding a second one.
set -euo pipefail

REPO="${1:-$(gh repo view --json nameWithOwner --jq .nameWithOwner)}"
REVIEWS="${REVIEWS:-}"
SPEC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.github/rulesets/main.json"

BODY="$(python3 - "$SPEC" "$REVIEWS" <<'PY'
import json, sys
spec = json.load(open(sys.argv[1]))
for rule in spec["rules"]:
    if rule["type"] == "pull_request":
        if sys.argv[2]:
            rule["parameters"]["required_approving_review_count"] = int(sys.argv[2])
print(json.dumps(spec))
PY
)"

EXISTING="$(gh api "repos/$REPO/rulesets" --jq '.[] | select(.name=="protect main") | .id' || true)"
if [ -n "$EXISTING" ]; then
  echo "$BODY" | gh api --method PUT "repos/$REPO/rulesets/$EXISTING" --input - >/dev/null
  echo "updated ruleset $EXISTING on $REPO"
else
  echo "$BODY" | gh api --method POST "repos/$REPO/rulesets" --input - >/dev/null
  echo "created ruleset on $REPO"
fi
