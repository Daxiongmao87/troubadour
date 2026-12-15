"""The main ruleset requires a passing approval (issues #202, #372).

The release known-failures list is the release gate's only escape hatch, so
an entry must not reach main on convention alone: the committed ruleset
requires one approving review, and protect_main.sh applies the spec as
written instead of silently resetting the approval count to zero.
require_code_owner_review stays false: CODEOWNERS names the account that
authors agent pull requests, and an author cannot approve their own PR,
so that flag would block every merge instead of enforcing review.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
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
    check("code-owner flag stays off (owner is the PR author account)",
          params["require_code_owner_review"] is False)
    owners = (ROOT / ".github/CODEOWNERS").read_text()
    check("CODEOWNERS claims /.github/",
          any(line.split()[:1] == ["/.github/"] for line in owners.splitlines()
              if line.strip() and not line.startswith("#")))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        body_out = root / "body.json"
        gh = bin_dir / "gh"
        gh.write_text("""#!/bin/bash
if [[ "$1" == "api" && "$2" == "repos/test/app/rulesets" ]]; then exit 0; fi
if [[ "$1" == "api" && "$2" == "--method" && "$3" == "POST" ]]; then cat > "$BODY_OUT"; exit 0; fi
exit 1
""")
        gh.chmod(0o700)
        def run(reviews=None):
            env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""),
                       BODY_OUT=str(body_out))
            env.pop("REVIEWS", None)
            if reviews is not None:
                env["REVIEWS"] = reviews
            result = subprocess.run(["bash", str(ROOT / "scripts/protect_main.sh"), "test/app"],
                                    env=env, capture_output=True, text=True)
            assert result.returncode == 0, result.stderr
            payload = json.loads(body_out.read_text())
            return next(r for r in payload["rules"] if r["type"] == "pull_request")[
                "parameters"]["required_approving_review_count"]
        check("protect_main applies the spec approval count by default", run() == 1, run())
        check("REVIEWS=2 overrides the count", run("2") == 2, run("2"))
        check("REVIEWS=0 can still opt out explicitly", run("0") == 0, run("0"))
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
