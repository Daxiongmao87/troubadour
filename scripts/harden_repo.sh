#!/usr/bin/env bash
# harden_repo.sh - switch on the repository-level security and hygiene settings.
#
#   scripts/harden_repo.sh                  # the repository of the current checkout
#   scripts/harden_repo.sh OWNER/REPO
#
# Run it once, after the repository is public (private vulnerability reporting, secret
# scanning and code scanning are free only there). Needs the GitHub CLI logged in with
# admin rights. Every call is idempotent. Branch rules are separate: scripts/protect_main.sh.
set -euo pipefail

REPO="${1:-$(gh repo view --json nameWithOwner --jq .nameWithOwner)}"
say() { printf '%-46s ' "$1"; }
ok() { echo ok; }

say "Dependabot alerts";            gh api --method PUT "repos/$REPO/vulnerability-alerts" >/dev/null; ok
say "Dependabot security updates";  gh api --method PUT "repos/$REPO/automated-security-fixes" >/dev/null; ok
say "Private vulnerability reporting"; gh api --method PUT "repos/$REPO/private-vulnerability-reporting" >/dev/null; ok

say "Secret scanning + push protection"
gh api --method PATCH "repos/$REPO" \
  -F 'security_and_analysis[secret_scanning][status]=enabled' \
  -F 'security_and_analysis[secret_scanning_push_protection][status]=enabled' >/dev/null; ok

# Squash-only merges whose commit title is the (conventional) PR title; branches clean up.
say "Merge settings"
gh api --method PATCH "repos/$REPO" \
  -F allow_squash_merge=true -F allow_merge_commit=false -F allow_rebase_merge=false \
  -f squash_merge_commit_title=PR_TITLE -f squash_merge_commit_message=PR_BODY \
  -F delete_branch_on_merge=true -F allow_auto_merge=true \
  -F has_wiki=false -F has_projects=false >/dev/null; ok

if [ -n "${DESCRIPTION:-}" ]; then
  say "Description"; gh api --method PATCH "repos/$REPO" -f description="$DESCRIPTION" >/dev/null; ok
fi
if [ -n "${TOPICS:-}" ]; then
  say "Topics"
  python3 - "$TOPICS" <<'PY' | gh api --method PUT "repos/$REPO/topics" --input - >/dev/null
import json, sys
print(json.dumps({"names": [t for t in sys.argv[1].split(",") if t]}))
PY
  ok
fi

echo
echo "Left to do by hand: Settings > Code security > make sure 'Code scanning' is NOT on default"
echo "setup (the CodeQL workflow in .github/workflows is the setup), then run scripts/protect_main.sh."
