"""Say what GitHub already holds for a release tag, before anything is built or pushed.

A tag workflow can be run again after a failure or after a success. This reads
the tag and the releases, and answers one of three states:

  absent     the tag is on the gated commit and has no release
  draft      an earlier attempt stopped before publication
  published  the public release was downloaded and is intact

Anything else is refused: a lookup that failed, a tag on another commit, two
releases for one tag, or a public release that is missing a file or does not
verify. It only reads. What to do in each case is docs/release-recovery.md.

`--quick` answers from the listing alone, without downloading a public release.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from release_artifacts import COMMIT, VERSION, sha256

BUNDLE = "release.sigstore.json"
SUMS_LINE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._-]*)$")


class StateError(Exception):
    """The release cannot be continued or confirmed without a person."""


def run(*argv: str, cwd: Path | None = None) -> bytes:
    done = subprocess.run(argv, cwd=cwd, capture_output=True, check=False)
    if done.returncode:
        said = done.stderr.decode(errors="replace").strip()
        raise StateError(f"`{' '.join(argv[:3])}` failed with exit {done.returncode}: {said}")
    return done.stdout


def check_tag(repo: str, tag: str, commit: str) -> None:
    """The tag is a mutable ref: read where it points now, through an annotation."""
    target = json.loads(run("gh", "api", f"repos/{repo}/git/ref/tags/{tag}"))["object"]
    if target["type"] == "tag":
        target = json.loads(run("gh", "api", f"repos/{repo}/git/tags/{target['sha']}"))["object"]
    if target["sha"] != commit:
        raise StateError(f"tag {tag} points at {target['sha']}, but the gate accepted {commit}")


def listed_state(repo: str, tag: str) -> str:
    """Read the whole list: only it shows drafts, and `gh release view` exits
    the same way for "no release" and for a lookup that failed."""
    rows = run("gh", "api", "--paginate", f"repos/{repo}/releases",
               "--jq", ".[] | {tag_name, draft} | tojson").decode().splitlines()
    found = [row for row in map(json.loads, rows) if row["tag_name"] == tag]
    if len(found) > 1:
        raise StateError(f"{len(found)} releases use tag {tag}")
    if not found:
        return "absent"
    return "draft" if found[0]["draft"] else "published"


def check_files(folder: Path, version: str, image: str) -> list[str]:
    """Check a downloaded release against its own checksums; returns unlisted files."""
    for name in ("SHA256SUMS", BUNDLE):
        if not (folder / name).is_file():
            raise StateError(f"the public release has no {name}")
    listed: dict[str, str] = {}
    for line in (folder / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        match = SUMS_LINE.match(line)
        if not match or match[2] in listed:
            raise StateError(f"SHA256SUMS has a malformed or repeated line: {line!r}")
        listed[match[2]] = match[1]
    prefix = f"troubadour-{version}"
    for name in (f"{prefix}.apk", f"{prefix}.tar.gz", f"{prefix}.cdx.json", f"{prefix}.provenance.json",
                 f"troubadour-sandbox-{version}-amd64.cdx.json"):
        if name not in listed:
            raise StateError(f"SHA256SUMS does not list {name}")
    for name, digest in listed.items():
        if not (folder / name).is_file():
            raise StateError(f"the public release has no {name}")
        if sha256(folder / name) != digest:
            raise StateError(f"{name} does not match its checksum")
    # Absent when the desktop push was skipped for that release.
    if "sandbox-amd64.txt" in listed:
        ref = (folder / "sandbox-amd64.txt").read_text(encoding="utf-8").strip()
        if not re.fullmatch(re.escape(image) + r"@sha256:[0-9a-f]{64}", ref):
            raise StateError(f"sandbox-amd64.txt does not name a digest of {image}")
    return sorted(p.name for p in folder.iterdir() if p.name not in {*listed, "SHA256SUMS", BUNDLE})


def check_published(repo: str, tag: str, version: str, commit: str) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "assets"
        run("gh", "release", "download", tag, "--repo", repo, "--dir", str(folder))
        extra = check_files(folder, version, f"ghcr.io/{repo.lower()}-sandbox")
        # Its own checksums, not this run's: provenance names the run that built it,
        # so a second build of the same commit has a different SHA256SUMS.
        run("gh", "attestation", "verify", "SHA256SUMS", "--bundle", BUNDLE, "--repo", repo,
            "--signer-workflow", f"{repo}/.github/workflows/release.yml",
            "--source-ref", f"refs/tags/{tag}", "--source-digest", commit, cwd=folder)
        # The tar inside, not the gzip bytes: another git may compress differently.
        tar = run("git", "archive", "--format=tar", f"--prefix=troubadour-{version}/", commit)
        try:
            same = gzip.decompress((folder / f"troubadour-{version}.tar.gz").read_bytes()) == tar
        except (OSError, EOFError) as exc:
            raise StateError(f"the public archive does not open: {exc}") from exc
        if not same:
            raise StateError(f"the public archive is not commit {commit}")
        return extra


def note(name: str, line: str) -> None:
    if os.environ.get(name):
        with open(os.environ[name], "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def main(quick: bool) -> str:
    repo, tag = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF_NAME"]
    version, commit = tag.removeprefix("v"), os.environ["COMMIT"]
    if not VERSION.match(version) or not COMMIT.match(commit):
        raise StateError(f"{tag} at {commit!r} is not a vX.Y.Z tag on a full commit id")
    check_tag(repo, tag, commit)
    state = listed_state(repo, tag)
    if state == "published" and not quick:
        extra = check_published(repo, tag, version, commit)
        if extra:
            note("GITHUB_STEP_SUMMARY", "Also attached, and covered by no checksum: " + ", ".join(extra))
    return state


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--quick"]):
        print("usage: python3 scripts/release_state.py [--quick]", file=sys.stderr)
        sys.exit(2)
    try:
        answer = main(quick=sys.argv[1:] == ["--quick"])
    except (StateError, KeyError, ValueError) as exc:
        print(f"release_state: {exc}", file=sys.stderr)
        note("GITHUB_STEP_SUMMARY", f"Release state refused: {exc}")
        sys.exit(1)
    print(answer)
    note("GITHUB_OUTPUT", f"state={answer}")
