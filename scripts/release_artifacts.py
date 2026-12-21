#!/usr/bin/env python3
"""Build the files a Troubadour release publishes (troubadour-ops#7, step four).

    python3 scripts/release_artifacts.py OUTDIR VERSION COMMIT
    python3 scripts/release_artifacts.py --check-apk APK

Standard library only. From the exact, already verified COMMIT it writes, into
OUTDIR (which must be empty or missing):

* ``troubadour-VERSION.tar.gz`` -- the source, from ``git archive`` of COMMIT
  (not the working tree), under ``troubadour-VERSION/``. The same commit
  gives the same bytes, so anyone can rebuild it and compare.
* ``troubadour-VERSION.cdx.json`` -- a CycloneDX 1.5 SBOM of the Python
  distributions installed in the interpreter that runs this script. Run it
  from a fresh virtual environment holding only ``requirements.txt`` (the
  release workflow does), so the SBOM lists what a server installs,
  transitive dependencies included.
* ``troubadour-VERSION.provenance.json`` -- an in-toto v1 statement with a
  SLSA v1 provenance predicate naming the two files above by SHA-256, the
  commit and repository they came from, and the workflow run that built them.
  This statement is unsigned here. The gated release job signs the checksum
  manifest covering it and the other files. A tag signature authenticates
  the source commit separately.
* ``SHA256SUMS`` -- ``sha256sum -c`` format, one line per file above.

The Android app is not here on purpose: each server builds and signs its own
APK with its own key (scripts/build_android.sh), so a central APK would break
the signing identity installed phones trust.

Exit 0 on success, 1 when an input is refused, 2 on a usage error.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tarfile
import uuid
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

ROOT = Path(__file__).resolve().parent.parent
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
# Build tools the virtual environment brings along; a server does not run them.
TOOLING = {"pip", "setuptools", "wheel"}


class ArtifactError(Exception):
    """An input the release build refuses."""


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                          text=True, check=False)
    if proc.returncode:
        raise ArtifactError(proc.stderr.strip() or f"git {args[0]} failed")
    return proc.stdout


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class WebPage(HTMLParser):
    """Local scripts and stylesheets in load order, relative to web/index.html."""

    def __init__(self):
        super().__init__()
        self.scripts = []
        self.styles = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "script":
            target, dest = fields.get("src"), self.scripts
        elif tag == "link" and "stylesheet" in (fields.get("rel") or "").lower().split():
            target, dest = fields.get("href"), self.styles
        else:
            return
        if target:
            url = urlsplit(urljoin("/index.html", target))
            if not url.scheme and not url.netloc:
                dest.append(unquote(url.path.lstrip("/")))


def check_web(files: set[str], read, prefix: str) -> None:
    """Check packaged bytes only. A working tree can hide an omitted file."""
    index = prefix + "index.html"
    if index not in files:
        raise ArtifactError(f"missing {index}")
    page = WebPage()
    page.feed(read(index).decode("utf-8"))
    page.close()
    for name in page.scripts + page.styles:
        if prefix + name not in files:
            raise ArtifactError(f"{index} references missing {prefix}{name}")
    if "settings.js" in page.scripts:
        if "settings-scheduled.js" not in page.scripts[:page.scripts.index("settings.js")]:
            raise ArtifactError(f"{index} must load settings-scheduled.js before settings.js")


def source_archive(repo: Path, version: str, commit: str, out: Path) -> Path:
    """`git archive` of `commit` as troubadour-VERSION.tar.gz in `out`."""
    resolved = _git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
    if resolved != commit:
        raise ArtifactError(f"{commit} is not a full commit id in this repository")
    path = out / f"troubadour-{version}.tar.gz"
    _git(repo, "archive", "--format=tar.gz", f"--prefix=troubadour-{version}/",
         "-o", str(path), commit)
    with tarfile.open(path) as archive:
        check_web({m.name for m in archive if m.isfile()},
                  lambda name: archive.extractfile(name).read(), f"troubadour-{version}/web/")
    return path


def installed_components() -> list[dict]:
    """CycloneDX components for every distribution this interpreter can import."""
    seen: dict[str, dict] = {}
    for dist in importlib.metadata.distributions():
        name = dist.metadata.get("Name")
        if not name:
            continue
        key = re.sub(r"[-_.]+", "-", name).lower()
        if key in TOOLING or key in seen:
            continue
        version = dist.version
        component = {"type": "library", "bom-ref": f"pkg:pypi/{key}@{version}",
                     "name": name, "version": version, "purl": f"pkg:pypi/{key}@{version}"}
        license_name = (dist.metadata.get("License-Expression")
                        or dist.metadata.get("License") or "").strip()
        if license_name and "\n" not in license_name and len(license_name) <= 100:
            component["licenses"] = [{"license": {"name": license_name}}]
        seen[key] = component
    return [seen[key] for key in sorted(seen)]


def sbom(version: str, commit: str, components: list[dict], *,
         component_type: str = "application",
         component_name: str = "troubadour",
         root_ref: str | None = None,
         extra_properties: list[dict] | None = None,
         tool_name: str = "scripts/release_artifacts.py") -> dict:
    """A CycloneDX 1.5 document for a release artifact and its installed dependencies."""
    ref = root_ref or f"pkg:github/{component_name}@{version}"
    props = [{"name": "troubadour:commit", "value": commit}]
    if extra_properties:
        props.extend(extra_properties)
    # Derived from the release and its component inventory: rebuilding identical
    # contents keeps the same id, while base image/apt drift changes it.
    seed = json.dumps({"component_name": component_name, "component_type": component_type,
                       "version": version, "commit": commit, "root_ref": ref,
                       "properties": props, "components": components},
                      sort_keys=True, separators=(",", ":"))
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, seed)}",
        "version": 1,
        "metadata": {
            "component": {"type": component_type, "bom-ref": ref, "name": component_name,
                          "version": version, "properties": props},
            "tools": {"components": [{"type": "application", "name": tool_name}]},
        },
        "components": components,
        "dependencies": [{"ref": ref, "dependsOn": [c["bom-ref"] for c in components]}],
    }


def provenance(subjects: list[Path], version: str, commit: str, env: dict) -> dict:
    """An unsigned in-toto statement with a SLSA v1 provenance predicate."""
    server = env.get("GITHUB_SERVER_URL", "https://github.com")
    repository = env.get("GITHUB_REPOSITORY", "")
    run_id = env.get("GITHUB_RUN_ID", "")
    attempt = env.get("GITHUB_RUN_ATTEMPT", "1")
    workflow = env.get("GITHUB_WORKFLOW_REF", "")
    builder = f"{server}/{workflow}" if workflow else "local"
    invocation = (f"{server}/{repository}/actions/runs/{run_id}/attempts/{attempt}"
                  if repository and run_id else "local")
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": p.name, "digest": {"sha256": sha256(p)}} for p in subjects],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "buildType": "https://github.com/Daxiongmao87/troubadour/blob/main/scripts/release_artifacts.py",
                "externalParameters": {"version": version, "commit": commit,
                                       "repository": f"{server}/{repository}" if repository else ""},
                "resolvedDependencies": [{"uri": f"git+{server}/{repository}" if repository else "git",
                                          "digest": {"gitCommit": commit}}],
            },
            "runDetails": {"builder": {"id": builder},
                           "metadata": {"invocationId": invocation}},
        },
    }


def _write_json(path: Path, doc: dict) -> Path:
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def build(out: Path, version: str, commit: str, repo: Path = ROOT,
          env: dict | None = None, components: list[dict] | None = None) -> list[Path]:
    """Write every release file into `out`; returns them, SHA256SUMS last."""
    if not VERSION.match(version):
        raise ArtifactError(f"version {version!r} is not X.Y.Z")
    if not COMMIT.match(commit):
        raise ArtifactError(f"commit {commit!r} is not a full 40-character id")
    if out.exists() and any(out.iterdir()):
        raise ArtifactError(f"{out} is not empty")
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ) if env is None else env
    archive = source_archive(repo, version, commit, out)
    bom = _write_json(out / f"troubadour-{version}.cdx.json", sbom(
        version, commit, installed_components() if components is None else components))
    prov = _write_json(out / f"troubadour-{version}.provenance.json",
                       provenance([archive, bom], version, commit, env))
    files = [archive, bom, prov]
    sums = out / "SHA256SUMS"
    sums.write_text("".join(f"{sha256(p)}  {p.name}\n" for p in files), encoding="utf-8")
    return [*files, sums]


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "--check-apk":
        try:
            with zipfile.ZipFile(argv[1]) as apk:
                check_web(set(apk.namelist()), apk.read, "assets/web/")
        except (ArtifactError, OSError, zipfile.BadZipFile, ValueError) as error:
            print(f"APK web assets: {error}", file=sys.stderr)
            return 1
        return 0
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    out, version, commit = Path(argv[0]), argv[1], argv[2]
    try:
        files = build(out, version, commit)
    except ArtifactError as error:
        print(f"release artifacts: {error}", file=sys.stderr)
        return 1
    for path in files:
        print(f"{sha256(path)}  {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
