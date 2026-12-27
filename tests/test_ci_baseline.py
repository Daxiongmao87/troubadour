"""Exercise the final CI step with different base and PR baselines (#141)."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    def command(name):
        step = workflow.split(f"      - name: {name}\n", 1)[1]
        return textwrap.dedent(step.split("        run: |\n", 1)[1].split("\n      - ", 1)[0])
    validate = command("Validate reports and check Bandit")
    script = validate + "\n" + command("No failure that main does not have")
    sha = "a" * 40
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "scripts").mkdir()
        # The extracted steps call `python`, the alias setup-python provides on
        # GitHub runners. Point a shim at this interpreter so the suite runs on
        # hosts that only have python3.
        shim = work / "bin"
        shim.mkdir()
        os.symlink(sys.executable, shim / "python")
        # Match the inventory the gate sees when it checks the SHA-bound reports.
        (work / "tests").mkdir()
        (work / "tests/test_example.py").write_text("print('PASS fast')\n")
        (work / "tests/test_ui.py").write_text("import journey" + "_kit\n")
        shutil.copy(ROOT / "scripts/ci_gate.py", work / "scripts")
        (work / "bandit.json").write_text('{"results":[]}')
        base = work / "base/.github/ci-baseline.json"
        proposed = work / ".github/ci-baseline.json"
        for path in (base, proposed):
            path.parent.mkdir(parents=True)
        clean = {"suites": {}, "bandit": {}}
        known = {"suites": {"test_example.py": {"failed": ["(exited non-zero)", "regression"], "min_pass": 1}},
                 "bandit": {}}

        def report(kind, failing):
            row = {"pass": 1, "rc": int(failing), "fail": int(failing), "skip": 0,
                   "failed": ["regression"] if failing else []}
            name = "test_example.py" if kind == "fast" else "test_ui.py"
            return json.dumps({"kind": kind, "sha": sha, "suites": {name: row}})

        for label, before, after, failing, expected in (
            ("base rejects a new failure despite a widened PR list", clean, known, True, 1),
            ("base accepts a known failure", known, known, True, 0),
            ("a fixed suite can leave the list", known, clean, False, 0),
            ("an absent base cannot select the PR list", None, known, True, 2),
        ):
            if before is None:
                base.unlink()
            else:
                base.write_text(json.dumps(before))
            proposed.write_text(json.dumps(after))
            env = dict(PATH=str(shim) + os.pathsep + os.environ["PATH"],
                       GITHUB_SHA=sha, RUNNER_TEMP=tmp,
                       FAST=report("fast", failing), BROWSER=report("browser", False))
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=tmp,
                                    env=env, capture_output=True, text=True)
            assert result.returncode == expected, (label, result.stdout, result.stderr)
            print("PASS", label)
        base.write_text(json.dumps(clean))
        for label, bandit, browser, expected in (
            ("suite failure reaches comparison", {"results": []}, report("browser", False), 0),
            ("Bandit blocks before comparison", {"results": [{"test_id": "B001"}]}, report("browser", False), 1),
            ("invalid report blocks before comparison", {"results": []}, "{}", 2),
        ):
            (work / "bandit.json").write_text(json.dumps(bandit))
            result = subprocess.run(["bash", "-eo", "pipefail", "-c", validate], cwd=tmp,
                                    env=dict(env, BROWSER=browser), capture_output=True, text=True)
            assert result.returncode == expected, (label, result.stdout, result.stderr)
            print("PASS", label)


if __name__ == "__main__":
    main()
