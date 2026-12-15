"""Release waivers require an independent author and owner review (#201, #202)."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import waiver_review as gate  # noqa: E402


def check(name, condition):
    print("PASS" if condition else "FAIL", name)
    assert condition, name


def commit(folder, failures, about="test"):
    path = folder / gate.PATH
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps({"failures": failures, "_about": about}))
    git("add", ".")
    git("-c", "user.name=Bot", "-c", "user.email=bot@local", "commit", "-qm", "test")
    return git("rev-parse", "HEAD")


with tempfile.TemporaryDirectory() as tmp:
    def git(*args):
        return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()

    git("init", "-q")
    folder = Path(tmp)
    base = commit(folder, [])
    head = commit(folder, [{"check": "tests"}])
    owner = {"login": "Owner", "type": "User"}
    user = {"login": "contributor", "type": "User"}
    approval = {"user": owner, "state": "APPROVED", "commit_id": head}
    pr = {"base": {"sha": base}, "head": {"sha": head}, "number": 3, "user": user}

    def evaluate(reviews, author=owner, change=pr):
        api = Mock(side_effect=[{"author": author}, reviews])
        return gate.check(change, "owner", git, api)

    check("no change requires no API access", not gate.check(
        dict(pr, head={"sha": base}), "owner", git, Mock(side_effect=AssertionError)))
    check("self-authored waiver refused even with approval",
          "waiver" in evaluate([approval], user))
    check("unknown base author refused", bool(evaluate([], None)))
    check("owner approval required", bool(evaluate([])))
    check("another reviewer cannot approve", bool(evaluate([dict(approval, user=user)])))
    check("old approval refused", bool(evaluate([dict(approval, commit_id=base)])))
    check("dismissal invalidates approval", bool(evaluate([dict(approval, state="DISMISSED")])))
    check("changes requested supersede approval",
          bool(evaluate([approval, dict(approval, state="CHANGES_REQUESTED")])))
    check("comments do not revoke approval",
          not evaluate([approval, dict(approval, state="COMMENTED")]))
    check("owner cannot approve own PR",
          bool(evaluate([approval], user, dict(pr, user=owner))))
    check("approved current revision accepted", not evaluate([approval]))
    git("checkout", "-q", "--detach", base)
    note = commit(folder, [], "new guidance")
    check("documentation alone needs no approval",
          not evaluate([], change=dict(pr, head={"sha": note})))
    check("base advancing does not turn unrelated PRs into waiver changes",
          not gate.check(dict(pr, base={"sha": head}, head={"sha": note}),
                         "owner", git, Mock(return_value={"author": owner})))
workflow = (ROOT / ".github/workflows/waiver-review.yml").read_text()
check("workflow fetches the PR head ref explicitly for fork/review events",
      "ref: refs/pull/${{ github.event.pull_request.number }}/head" in workflow
      and "fetch-depth: 0" in workflow)
check("workflow runs the base-revision policy script when present",
      'git show "$BASE:scripts/waiver_review.py"' in workflow)
guide = (ROOT / "CONTRIBUTING.md").read_text()
check("recovery note covers unattributed/deleted base author",
      "deleted account" in guide and "fails closed" in guide)
