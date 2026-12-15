"""The main ruleset requires a passing approval (issues #202, #372).

The release known-failures list is the release gate's only escape hatch, so
an entry must not reach main on convention alone: the committed ruleset
requires one approving review and a code-owner review, CODEOWNERS claims
/.github/, and protect_main.sh applies the spec as written instead of
silently resetting the approval count to zero.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")


def main():
    spec = json.loads((ROOT / ".github/rulesets/main.json").read_text())
    pr = next(r for r in spec["rules"] if r["type"] == "pull_request")
    params = pr["parameters"]
    check("ruleset requires one approving review",
          params["required_approving_review_count"] == 1,
          str(params["required_approving_review_count"]))
    check("ruleset requires code-owner review",
          params["require_code_owner_review"] is True)
    owners = (ROOT / ".github/CODEOWNERS").read_text()
    check("CODEOWNERS claims /.github/",
          any(line.split()[:1] == ["/.github/"] for line in owners.splitlines()
              if line.strip() and not line.startswith("#")))
    protect = (ROOT / "scripts/protect_main.sh").read_text()
    check("protect_main applies the spec approval count by default",
          'REVIEWS="${REVIEWS:-}"' in protect and "if sys.argv[2]:" in protect)
    about = json.loads(
        (ROOT / ".github/release-known-failures.json").read_text())["_about"]
    check("known-failures _about states enforced review, not convention",
          "convention, not a control" not in about
          and "require_code_owner_review: true" in about)
    contributing = (ROOT / "CONTRIBUTING.md").read_text()
    check("CONTRIBUTING states enforced review, not convention",
          "convention until that enforcement" not in contributing
          and "`require_code_owner_review: true`" in contributing)
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
