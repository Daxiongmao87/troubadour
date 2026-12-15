"""Run the tracked installer and real Git hooks in a disposable clone."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
    env.pop(key, None)


def git(where, *args, succeeds=True):
    result = subprocess.run(["git", *args], cwd=where, env=env, capture_output=True, text=True)
    assert (result.returncode == 0) == succeeds, (args, result.stderr)
    return result


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "app checkout"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for name in ("install-hooks.sh", "check_pr_evidence.py"):
        shutil.copy(ROOT / "scripts" / name, scripts)
    (scripts / "pre-commit.sh").write_text("#!/bin/sh\nexit 0\n")
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.test")
    (scripts / "pre-commit.sh").chmod(0o755)
    git(root, "add", ".")
    for _ in range(2):
        subprocess.run(["bash", "install-hooks.sh"], cwd=scripts, env=env, check=True)
    git(root, "commit", "-m", "unpriced change", succeeds=False)
    git(root, "commit", "-m", "feat(chat)!: support new input", "-m", "Additional text")
    print("PASS installer works from a subdirectory, invalid subject rejected and scoped breaking accepted")
    sibling = Path(tmp) / "linked"
    git(root, "worktree", "add", "--detach", str(sibling))
    for bad in ("fix:no space", "fix:  extra space", "fix(): empty scope", "misc: unknown"):
        git(sibling, "commit", "--allow-empty", "-m", bad, succeeds=False)
    for kind in ("feat", "fix", "security", "docs", "test", "perf", "refactor",
                 "ci", "chore", "build", "style", "revert"):
        git(sibling, "commit", "--allow-empty", "-m", kind + ": title")
    for generated in ("Merge branch 'main' into feat/x", 'Revert "fix: thing"',
                      "fixup! fix: thing", "squash! feat: thing", "amend! ci: thing"):
        git(sibling, "commit", "--allow-empty", "-m", generated)
    print("PASS linked worktree rejects malformed subjects, accepts twelve types and generated subjects")
    hook = root / ".git/hooks/commit-msg"
    hook.write_text("#!/bin/sh\nexit 1\n")
    result = subprocess.run(["bash", "install-hooks.sh"], cwd=scripts, env=env, capture_output=True)
    assert result.returncode != 0 and hook.read_text() == "#!/bin/sh\nexit 1\n"
    print("PASS foreign commit-msg hook preserved")
    blocked = Path(tmp) / "blocked"
    shutil.copytree(root, blocked)
    git(blocked, "config", "core.hooksPath", "/dev/null")
    result = subprocess.run(["bash", "install-hooks.sh"], cwd=blocked / "scripts",
                            env=env, capture_output=True, text=True)
    assert result.returncode != 0 and "not a directory" in result.stderr and "core.hooksPath" in result.stderr, result.stderr
    print("PASS unusable core.hooksPath (/dev/null) refuses clearly")
