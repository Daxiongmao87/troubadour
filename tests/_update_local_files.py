"""Exercise local checkout safety through the real detached updater."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

INCOMING = "incoming-note.txt"
LOCAL_BYTES = b"local scratch note\n"


def check_local_file_guards(work, state_path, env, git, check) -> Path:
    root = Path(__file__).resolve().parents[1]
    original_head = git(work, "rev-parse", "HEAD").stdout.strip()

    def apply(job):
        result = subprocess.run(
            [sys.executable, str(root / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", job],
            env=env, capture_output=True, text=True, timeout=30,
        )
        state = json.loads(state_path.read_text())
        assert state["job_id"] == job
        return result.returncode, state.get("error") or ""

    tracked = work / "web" / "app.js"
    original = tracked.read_bytes()
    tracked.write_bytes(LOCAL_BYTES)
    for staged in (False, True):
        label = "staged" if staged else "unstaged"
        if staged:
            git(work, "add", "web/app.js")
        code, error = apply(f"job-local-{label}")
        check(f"updater refuses {label} tracked changes and preserves edits",
              code == 1 and "uncommitted" in error and tracked.read_bytes() == LOCAL_BYTES,
              error)
    git(work, "restore", "--staged", "--worktree", "web/app.js")
    assert tracked.read_bytes() == original

    collision = work / INCOMING
    collision.write_bytes(LOCAL_BYTES)
    for ignored in (False, True):
        label = "ignored" if ignored else "untracked"
        if ignored:
            with (work / ".git" / "info" / "exclude").open("a") as excludes:
                excludes.write(f"\n/{INCOMING}\n")
            git(work, "check-ignore", INCOMING)
        code, error = apply(f"job-local-{label}")
        check(f"updater refuses a colliding {label} file without changing HEAD or bytes",
              code == 1 and "git checkout failed:" in error and "would be overwritten" in error
              and git(work, "rev-parse", "HEAD").stdout.strip() == original_head
              and collision.read_bytes() == LOCAL_BYTES, error)
        if git(work, "rev-parse", "HEAD").stdout.strip() != original_head:
            git(work, "checkout", "--detach", original_head)
        collision.write_bytes(LOCAL_BYTES)
    collision.unlink()

    scratch = work / "local-scratch.txt"
    scratch.write_bytes(LOCAL_BYTES)
    return scratch
