"""Release waiver changes need an independent author (#201)."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import waiver_review as gate  # noqa: E402
RESULTS: list[tuple[str, bool]] = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition)))
    print("PASS" if condition else "FAIL", name, detail)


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
    pr = {"base": {"sha": base}, "head": {"sha": head}, "number": 3, "user": user}

    def evaluate(author=owner, change=pr):
        api = Mock(return_value={"author": author})
        return gate.check(change, git, api)

    check("no change requires no API access", not gate.check(
        dict(pr, head={"sha": base}), git, Mock(side_effect=AssertionError)))
    check("self-authored waiver refused", "waiver" in evaluate(user))
    check("unknown base author refused", bool(evaluate(None)))
    check("different author accepted", not evaluate(owner))
    def no_prior(*args):
        return "" if args[0] == "log" else git(*args)
    check("first commit to waiver file accepted", not gate.check(
        pr, no_prior, Mock(side_effect=AssertionError)))
    git("checkout", "-q", "--detach", base)
    note = commit(folder, [], "new guidance")
    check("explanation edit also requires an independent author", bool(
        gate.check(dict(pr, head={"sha": note}), git, Mock(return_value={"author": user}))))
    git("checkout", "-q", "--detach", base)
    (folder / "unrelated.txt").write_text("x")
    git("add", "unrelated.txt")
    git("-c", "user.name=Bot", "-c", "user.email=bot@local", "commit", "-qm", "unrelated")
    unrelated = git("rev-parse", "HEAD")
    check("unrelated PR needs no waiver API access",
          not gate.check(dict(pr, base={"sha": head}, head={"sha": unrelated}),
                         git, Mock(side_effect=AssertionError)))

workflow = (ROOT / ".github/workflows/waiver-review.yml").read_text()
concurrency = workflow.partition("\nconcurrency:\n")[2].partition("\njobs:")[0]
check("duplicate waiver reviews queue for the same PR head",
      "  group: waiver-review-${{ github.event.pull_request.number }}-${{ github.event.pull_request.head.sha }}"
      in concurrency.splitlines()
      and "  queue: max" in concurrency.splitlines()
      and "cancel-in-progress" not in concurrency)
check("workflow fetches the PR head ref explicitly for fork/review events",
      "ref: refs/pull/${{ github.event.pull_request.number }}/head" in workflow
      and "fetch-depth: 0" in workflow)
check("workflow runs the base-revision policy script when present",
      'git show "$BASE:scripts/waiver_review.py"' in workflow)
concurrency = workflow.split("\nconcurrency:\n", 1)[-1].split("\njobs:", 1)[0]
concurrency_keys = [
    line.strip() for line in concurrency.splitlines()
    if line.strip() and not line.lstrip().startswith("#")
]
check("workflow queues same-head duplicate events without replacing pending runs",
      concurrency_keys == [
          "group: waiver-review-${{ github.event.pull_request.number }}-"
          "${{ github.event.pull_request.head.sha }}",
          "queue: max",
      ], str(concurrency_keys))
guide = (ROOT / "CONTRIBUTING.md").read_text()
check("recovery note covers unattributed/deleted base author",
      "deleted account" in guide and "fails closed" in guide)
rules = json.loads((ROOT / ".github/rulesets/main.json").read_text())["rules"]
contexts = {c["context"] for r in rules if r["type"] == "required_status_checks"
            for c in r["parameters"]["required_status_checks"]}
check("release waiver review is in the checked-in required checks",
      "release waiver review" in contexts)


failed = sum(1 for _, ok in RESULTS if not ok)
print(f"TOTAL {len(RESULTS)} FAIL {failed}")
sys.exit(1 if failed else 0)
