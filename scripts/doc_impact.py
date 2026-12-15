"""Require changed documentation or an explicit rationale in the live PR body."""
from __future__ import annotations

import fnmatch
import re
import subprocess
import sys
from pathlib import Path

import check_docs

# A file can affect more than one surface. Reviewers still check the substance.
SURFACES = {
    "web": ("README.md", "docs/journeys/J*.json"),
    "android": ("android/README.md", "docs/journeys/J13-*.json"),
    "android-tests": ("android/qa/README.md", "docs/journeys/J13-*.json"),
    "config": (".env.example", "README.md"),
    "api": ("docs/architecture.md", "README.md"),
    "architecture": ("docs/architecture.md", "docs/generation-caps.md", "README.md"),
    "permissions": ("SECURITY.md", "docs/architecture.md", "README.md"),
    "tools": ("README.md", "docs/architecture.md", "docs/journeys/J*.json"),
    "nodes": ("docs/remote-nodes.md", "README.md"),
    "installation": ("README.md", "android/README.md"),
    "automation": ("CONTRIBUTING.md", "SECURITY.md", "README.md", "android/qa/README.md"),
}


def surfaces(path):
    if path.endswith(".md") or path.startswith(("tests/", "docs/")):
        return set()
    if path.startswith("web/"):
        return {"web"}
    if path.startswith("android/qa/"):
        return {"android-tests"}
    if path.startswith("android/app/src/test/"):
        return set()
    if path.startswith("android/"):
        return {"android"}
    if path.startswith(("nodes/", "server/node_")):
        return {"nodes"}
    if path == "server/config.py":
        return {"config"}
    if path in ("server/auth.py", "server/security.py", "server/access_routes.py") or path.startswith("sandboxctl/"):
        return {"permissions"}
    if path.endswith("_routes.py") or path in ("server/routes.py", "server/android.py"):
        return {"api"}
    if path.startswith("agentcore/") and path.endswith(("tools.py", "skills.py", "builtin_docs.py")):
        return {"tools"}
    if path.startswith(("server/", "agentcore/")):
        return {"architecture"}
    if path in ("scripts/run.sh", "scripts/apply_update.py", "scripts/build_android.sh",
                "scripts/build_sandbox_image.sh", "scripts/Dockerfile.sandbox", "requirements.txt", "pyproject.toml"):
        return {"installation"}
    if path.startswith(("scripts/", ".github/workflows/")):
        return {"automation"}
    return set()


def justified(body):
    for _, line in check_docs._prose_lines(body):
        match = re.fullmatch(r"Documentation:\s*N/A\s*[-:—]\s*(.*)", line, re.I)
        if not match:
            continue
        reason = match[1].strip().strip(".").lower()
        if reason not in {"none", "n/a", "na", "todo", "tbd", "not applicable", "reason"} and any(
                ch.isalpha() for ch in reason):
            return True
    return False


def missing(changes, body):
    affected = set()
    updated = set()
    for status, path in changes:
        affected.update(surfaces(path))
        if status in ("A", "M"):
            updated.add(path)
    gaps = sorted(name for name in affected if not any(
        fnmatch.fnmatchcase(path, pattern) for path in updated for pattern in SURFACES[name]))
    return [] if gaps and justified(body) else gaps


def changes(base, head):
    if not all(re.fullmatch("[0-9a-f]{40}", value) for value in (base, head)):
        raise ValueError("expected full base and head object IDs")
    raw = subprocess.check_output(["git", "diff", "--no-renames", "--name-status", "-z",
                                   base + "..." + head, "--"])
    fields = raw.decode("utf-8", "surrogateescape").split("\0")[:-1]
    return list(zip(fields[::2], fields[1::2], strict=True))


def main(base, head, payload):
    import json
    pr = json.loads(Path(payload).read_text(encoding="utf-8"))
    if pr["head"]["sha"] != head or pr["base"]["sha"] != base:
        print("PR changed. Run on the current revision.")
        return 2
    gaps = missing(changes(base, head), pr["body"] or "")
    for name in gaps:
        print(f"Missing {name} documentation. Update one of {', '.join(SURFACES[name])}")
    if gaps:
        print("If documentation is unaffected, explain why in the PR body (see CONTRIBUTING).")
        return 1
    print("Documentation impact accounted for.")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
