"""Dispatch the Android walk on merged release commits (troubadour-ops#90)."""
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_gate_api as gate_api  # noqa: E402
import release_walk as walk  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition)))
    print("PASS" if condition else "FAIL", name, detail)


SUBJECT = "chore(release): prepare 1.2.0"
SUBJECT_PR = "chore(release): prepare 1.2.0 (#42)"
PYPROJECT = 'version = "1.2.0"\n'
CHANGELOG = "## [1.2.0] - 2026-12-21\n- fix: something\n"
SHA = "a" * 40

check("release subject accepts the squash suffix",
      walk.version_from_subject(SUBJECT) == "1.2.0"
      and walk.version_from_subject(SUBJECT_PR) == "1.2.0")
check("non-release subjects are ignored",
      walk.version_from_subject("fix(update): something") is None
      and walk.version_from_subject("chore(release): prepare 1.2") is None)

check("ordinary main push needs no walk",
      walk.decide("fix(update): something", PYPROJECT, CHANGELOG, False)["dispatch"] is False)
check("untagged release commit dispatches",
      walk.decide(SUBJECT, PYPROJECT, CHANGELOG, False)["dispatch"] is True)
check("tagged release commit is a clean no-op",
      walk.decide(SUBJECT, PYPROJECT, CHANGELOG, True)["dispatch"] is False)
for name, pyproject, changelog in (
        ("pyproject mismatch", 'version = "1.3.0"\n', CHANGELOG),
        ("missing changelog section", PYPROJECT, "## [Unreleased]\n")):
    try:
        walk.decide(SUBJECT, pyproject, changelog, False)
        check(name + " refuses loudly", False)
    except walk.WalkError as error:
        check(name + " refuses loudly", "does not match" in str(error) or "no ## [" in str(error))


def fetch_factory(main_sha=SHA, tag=None):
    def fetch(path, params):
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": main_sha}}
        if "/git/ref/tags/" in path:
            if tag is None:
                raise gate_api.ApiError("not found", 404)
            return {"object": {"sha": tag}}
        raise AssertionError(path)
    return fetch


class Runner:
    def __init__(self, code=0, stderr=""):
        self.code, self.stderr, self.calls = code, stderr, []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        return subprocess.CompletedProcess(args, self.code, "", self.stderr)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (root / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")

    runner = Runner()
    result = walk.run("Daxiongmao87/troubadour", SHA, SUBJECT, tmp, fetch_factory(), runner)
    check("release commit dispatches android.yml on main",
          result["dispatch"] is True and len(runner.calls) == 1
          and runner.calls[0] == ["gh", "workflow", "run", "android.yml", "--repo",
                                  "Daxiongmao87/troubadour", "--ref", "main"])

    runner = Runner()
    result = walk.run("Daxiongmao87/troubadour", SHA, SUBJECT, tmp,
                      fetch_factory(main_sha="b" * 40), runner)
    check("main moved before dispatch is a clean no-op",
          result["dispatch"] is False and "main moved" in result["reason"]
          and runner.calls == [])

    runner = Runner()
    result = walk.run("Daxiongmao87/troubadour", SHA, SUBJECT, tmp,
                      fetch_factory(tag="c" * 40), runner)
    check("tagged version dispatches nothing",
          result["dispatch"] is False and runner.calls == [])

    runner = Runner()
    result = walk.run("Daxiongmao87/troubadour", SHA, "fix: other", tmp, fetch_factory(), runner)
    check("non-release push makes no API call and dispatches nothing",
          result["dispatch"] is False and runner.calls == [])

    runner = Runner(code=1, stderr="permission denied")
    try:
        walk.run("Daxiongmao87/troubadour", SHA, SUBJECT, tmp, fetch_factory(), runner)
        check("failed dispatch raises", False)
    except walk.WalkError as error:
        check("failed dispatch raises", "permission denied" in str(error))

workflow = (ROOT / ".github/workflows/release-walk.yml").read_text(encoding="utf-8")
check("workflow runs on pushes to main only",
      "on:\n  push:\n    branches: [main]" in workflow)
check("workflow grants only the permissions it needs",
      "permissions: {}" in workflow and "contents: read" in workflow
      and "actions: write" in workflow)
check("workflow runs the release walk script",
      "scripts/release_walk.py" in workflow and "--dispatch" not in workflow)
check("workflow action is pinned to a commit SHA",
      "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" in workflow)

guide = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
check("contributor guidance names the release walk",
      "release-walk.yml" in guide and "release_walk.py" in guide)

failed = sum(1 for _, ok in RESULTS if not ok)
print(f"TOTAL {len(RESULTS)} FAIL {failed}")
sys.exit(1 if failed else 0)
