"""The release workflow's dry run builds what a tag would and can publish nothing (troubadour-ops#7).

Reads .github/workflows/release.yml as text (CI has no YAML parser installed),
so it checks the few properties that matter, not the whole file.
Standard library only.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
ACTION = ROOT / ".github" / "actions" / "release-build" / "action.yml"
RESULTS: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())


def jobs(text: str) -> dict[str, str]:
    """Each job's block, keyed by its id (two-space indented under `jobs:`)."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\n", body, flags=re.MULTILINE)
    return {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}


def permissions(job: str) -> list[list[str]]:
    """Each `permissions:` map in a job block, as its entries ("contents: read")."""
    found, lines = [], job.splitlines()
    for i, line in enumerate(lines):
        if line.strip() != "permissions:":
            continue
        indent = len(line) - len(line.lstrip())
        entries = []
        for nxt in lines[i + 1:]:
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                break
            entry = nxt.split("#", 1)[0].strip()
            if entry:
                entries.append(entry)
        found.append(entries)
    return found


def run_blocks(text: str) -> list[str]:
    """The body of every `run: |` script: the lines indented deeper than `run:`."""
    blocks, lines = [], text.splitlines()
    for i, line in enumerate(lines):
        if line.strip() != "run: |":
            continue
        indent = len(line) - len(line.lstrip())
        body = []
        for nxt in lines[i + 1:]:
            if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent:
                break
            body.append(nxt)
        blocks.append("\n".join(body))
    return blocks


def main() -> int:
    text = WORKFLOW.read_text()
    found = jobs(text)
    check("the workflow has a dry run and a tag release job",
          sorted(found) == ["dry-run", "github-release"], repr(sorted(found)))
    dry, release = found.get("dry-run", ""), found.get("github-release", "")

    check("no permission is granted to the workflow as a whole",
          re.search(r"^permissions: \{\}$", text, re.MULTILINE) is not None)
    check("the dry run only reads: its one permission is contents: read",
          permissions(dry) == [["contents: read"]], repr(permissions(dry)))
    check("the dry run never runs on a tag push and the release only does",
          "if: github.event_name != 'push'" in dry
          and "if: github.event_name == 'push'" in release)
    check("the dry run publishes nothing",
          "gh release" not in dry and "GH_TOKEN" not in dry and "gh api" not in dry)
    check("both jobs build and verify through the same action",
          dry.count("uses: ./.github/actions/release-build") == 1
          and release.count("uses: ./.github/actions/release-build") == 1)
    check("the dry run runs on pull requests that change the release path, and by hand",
          all(p in text for p in ("  pull_request:\n    paths:\n",
                                  "      - .github/workflows/release.yml\n",
                                  "      - .github/actions/release-build/**\n",
                                  "      - scripts/release_artifacts.py\n",
                                  "  workflow_dispatch:\n")))
    check("the tag release still checks main, CI and the checksums GitHub holds",
          "git merge-base --is-ancestor" in release and "check-runs" in release
          and "gh release download" in release and "--draft --verify-tag" in release)

    action = ACTION.read_text()
    check("the shared action builds with release_artifacts.py and verifies the sums and archive",
          "scripts/release_artifacts.py dist" in action and "sha256sum -c SHA256SUMS" in action
          and "git archive --format=tar.gz" in action)
    scripts = run_blocks(action) + run_blocks(text)
    check("no run script interpolates an expression; values arrive through the environment",
          scripts and not any("${{" in block for block in scripts), f"{len(scripts)} scripts")

    failed = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
