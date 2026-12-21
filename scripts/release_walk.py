#!/usr/bin/env python3
"""Dispatch the Android walk for a merged release commit (troubadour-ops#90).

A release pull request squash-merges as ``chore(release): prepare X.Y.Z``
(GitHub may append `` (#N)``). The signed-tag gate in troubadour-ops requires a
``workflow_dispatch`` Android walk on that exact commit, and a push run skips
the emulator because the release commit changes no Android path. This script
runs on the app's push to ``main``, confirms the pushed commit is an untagged
release prepare commit, and dispatches ``android.yml`` while ``main`` still
points at that commit.

    python3 scripts/release_walk.py --repo OWNER/troubadour --sha SHA [--checkout .]

Exit 0 after deciding (a dispatch or a logged no-op), 1 when a release commit's
files disagree with its subject, 2 on bad input or an unreadable API answer.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_gate_api as gate_api  # noqa: E402

RELEASE_SUBJECT = re.compile(r"^chore\(release\): prepare (\d+\.\d+\.\d+)(?: \(#\d+\))?$")
VERSION_LINE = re.compile(r'^version = "(\d+\.\d+\.\d+)"', re.M)
DEFAULT_API = "https://api.github.com"


class WalkError(RuntimeError):
    """A release commit whose files disagree with its subject, or bad input."""


def version_from_subject(subject: str) -> str | None:
    match = RELEASE_SUBJECT.match(subject.strip())
    return match.group(1) if match else None


def decide(subject: str, pyproject: str, changelog: str, tagged: bool) -> dict:
    """Whether this pushed main commit needs the Android walk dispatched."""
    version = version_from_subject(subject)
    if version is None:
        return {"dispatch": False, "reason": "main head is not a release prepare commit"}
    found = VERSION_LINE.search(pyproject)
    if not found or found.group(1) != version:
        raise WalkError(
            f"pyproject.toml version {found.group(1) if found else 'missing'} "
            f"does not match release commit {version}")
    if f"## [{version}]" not in changelog:
        raise WalkError(f"CHANGELOG.md has no ## [{version}] section")
    if tagged:
        return {"dispatch": False, "version": version,
                "reason": f"v{version} is already tagged"}
    return {"dispatch": True, "version": version,
            "reason": f"release commit for v{version} needs the Android walk"}


def main_matches(fetch, repo: str, sha: str) -> bool:
    ref = fetch(f"/repos/{repo}/git/ref/heads/main", {})
    return isinstance(ref, dict) and (ref.get("object") or {}).get("sha") == sha


def tag_exists(fetch, repo: str, version: str) -> bool:
    try:
        ref = fetch(f"/repos/{repo}/git/ref/tags/v{version}", {})
    except gate_api.ApiError as error:
        if error.status == 404:
            return False
        raise
    return isinstance(ref, dict) and bool(ref.get("object"))


def dispatch_walk(runner, repo: str) -> None:
    proc = runner(["gh", "workflow", "run", "android.yml", "--repo", repo, "--ref", "main"],
                  capture_output=True, text=True, check=False)
    if proc.returncode:
        raise WalkError(
            f"could not dispatch android.yml: {proc.stderr.strip() or proc.returncode}")


def run(repo: str, sha: str, subject: str, checkout: str, fetch, runner=subprocess.run) -> dict:
    """Decide from the checked-out files and API state; dispatch only when ready."""
    root = Path(checkout)
    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    version = version_from_subject(subject)
    if version is None:
        return decide(subject, pyproject, changelog, False)
    tagged = tag_exists(fetch, repo, version)
    decision = decide(subject, pyproject, changelog, tagged)
    if not decision["dispatch"]:
        return decision
    if not main_matches(fetch, repo, sha):
        return {"dispatch": False, "version": version,
                "reason": "main moved before the walk could be dispatched"}
    dispatch_walk(runner, repo)
    return decision


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="OWNER/REPO of the app")
    parser.add_argument("--sha", required=True, help="the pushed main commit")
    parser.add_argument("--checkout", default=".", help="checkout at the pushed commit")
    args = parser.parse_args(argv)
    api = (os.environ.get("GITHUB_API_URL") or DEFAULT_API).rstrip("/")
    problem = gate_api.api_root_problem(api)
    if problem:
        print(f"release walk: {problem}", file=sys.stderr)
        return 2
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    fetch = gate_api.http_fetch(api, token)
    try:
        subject = subprocess.check_output(
            ["git", "-C", args.checkout, "log", "-1", "--format=%s", args.sha],
            text=True).strip()
        result = run(args.repo, args.sha, subject, args.checkout, fetch)
    except (WalkError, gate_api.ApiError, OSError, subprocess.CalledProcessError) as error:
        print(f"release walk: {error}", file=sys.stderr)
        return 1
    print(f"release walk: {result['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
