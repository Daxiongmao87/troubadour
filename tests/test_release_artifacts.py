"""The release build's files: source archive, SBOM, provenance, SHA256SUMS (troubadour-ops#7).

Builds from a throwaway git repository, so it needs git and nothing else.
Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import release_artifacts as ra  # noqa: E402

RESULTS: list[bool] = []
ENV = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "owner/troubadour",
       "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1",
       "GITHUB_WORKFLOW_REF": "owner/troubadour/.github/workflows/release.yml@refs/tags/v1.2.3"}
COMPONENTS = [{"type": "library", "bom-ref": "pkg:pypi/fastapi@0.165.0", "name": "fastapi",
               "version": "0.165.0", "purl": "pkg:pypi/fastapi@0.165.0"}]


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def refused(**kwargs) -> bool:
    try:
        ra.build(**kwargs)
    except ra.ArtifactError:
        return True
    return False


def web_checks(tmp: Path, repo: Path) -> None:
    web = repo / "web"
    (web / "css").mkdir(parents=True)
    index = ('<link rel="stylesheet" href="css/site.css?v=2">'
             '<script src="/settings-scheduled.js"></script>'
             '<script src="./settings.js#main"></script>')
    (web / "index.html").write_text(index)
    (web / "settings.js").write_text("start()")
    (web / "css/site.css").write_text("body {}")
    git(repo, "add", "web")
    git(repo, "commit", "-qm", "web")
    (web / "settings-scheduled.js").write_text("schedule()")
    check("a working copy cannot supply a script missing from the archived commit",
          refused(out=tmp / "missing", version="1.2.3", commit=git(repo, "rev-parse", "HEAD"),
                  repo=repo, env=ENV, components=COMPONENTS))

    apk = tmp / "test.apk"
    for label, missing, page, expected in (
        ("complete", None, index, 0),
        ("missing script", "settings-scheduled.js", index, 1),
        ("missing stylesheet", "css/site.css", index, 1),
        ("missing page", "index.html", index, 1),
        ("reversed settings scripts", None,
         '<script src="settings.js"></script><script src="settings-scheduled.js"></script>', 1),
    ):
        with zipfile.ZipFile(apk, "w") as bundle:
            for path in web.rglob("*"):
                name = path.relative_to(web).as_posix()
                if path.is_file() and name != missing:
                    bundle.writestr("assets/web/" + name, page if name == "index.html" else path.read_text())
        check("APK " + label, ra.main(["--check-apk", str(apk)]) == expected)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tbrelart-"))
    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "test@example.test")
    git(repo, "config", "user.name", "test")
    (repo / "app.py").write_text("print('hi')\n")
    (repo / "web").mkdir()
    (repo / "web/index.html").write_text("<title>Test</title>")
    git(repo, "add", "app.py", "web")
    git(repo, "commit", "-qm", "first")
    commit = git(repo, "rev-parse", "HEAD")
    # Uncommitted work must not reach the archive.
    (repo / "app.py").write_text("print('changed')\n")
    (repo / "stray.txt").write_text("not committed\n")

    files = ra.build(tmp / "a", "1.2.3", commit, repo=repo, env=ENV, components=COMPONENTS)
    names = [p.name for p in files]
    check("writes archive, SBOM, provenance and SHA256SUMS",
          names == ["troubadour-1.2.3.tar.gz", "troubadour-1.2.3.cdx.json",
                    "troubadour-1.2.3.provenance.json", "SHA256SUMS"], repr(names))

    with tarfile.open(files[0]) as tar:
        members = sorted(tar.getnames())
        body = tar.extractfile("troubadour-1.2.3/app.py").read().decode()
    check("archive holds the commit under troubadour-VERSION/",
          members == ["troubadour-1.2.3", "troubadour-1.2.3/app.py",
                      "troubadour-1.2.3/web", "troubadour-1.2.3/web/index.html"], repr(members))
    check("archive holds the committed file, not the working tree", body == "print('hi')\n",
          repr(body))

    again = ra.build(tmp / "b", "1.2.3", commit, repo=repo, env=ENV, components=COMPONENTS)
    same = [ra.sha256(x) == ra.sha256(y) for x, y in zip(files, again)]
    check("rebuilding the same release gives identical files", all(same), repr(same))

    bom = json.loads(files[1].read_text())
    check("SBOM is CycloneDX 1.5 for this release",
          bom.get("bomFormat") == "CycloneDX" and bom.get("specVersion") == "1.5"
          and bom["metadata"]["component"]["version"] == "1.2.3"
          and {"name": "troubadour:commit", "value": commit}
          in bom["metadata"]["component"]["properties"])
    check("SBOM lists the components and the release depends on them",
          bom["components"] == COMPONENTS
          and bom["dependencies"][0]["dependsOn"] == ["pkg:pypi/fastapi@0.165.0"])

    live = ra.installed_components()
    purls_ok = all(c["purl"] == f"pkg:pypi/{c['purl'][9:].split('@')[0]}@{c['version']}"
                   and c["purl"] == c["bom-ref"] for c in live)
    names_live = {c["purl"][9:].split("@")[0] for c in live}
    check("installed components carry pkg:pypi purls, build tools left out",
          purls_ok and not names_live & ra.TOOLING, f"{len(live)} components")
    keys = [c["purl"][9:].split("@")[0] for c in live]
    check("installed components are sorted by name, each once", keys == sorted(set(keys)))

    prov = json.loads(files[2].read_text())
    subjects = {s["name"]: s["digest"]["sha256"] for s in prov["subject"]}
    check("provenance is an in-toto v1 statement with a SLSA v1 predicate",
          prov.get("_type") == "https://in-toto.io/Statement/v1"
          and prov.get("predicateType") == "https://slsa.dev/provenance/v1")
    check("provenance names the archive and SBOM by their digests",
          subjects == {p.name: ra.sha256(p) for p in files[:2]}, repr(sorted(subjects)))
    build_def = prov["predicate"]["buildDefinition"]
    run = prov["predicate"]["runDetails"]
    check("provenance records commit, repository and workflow run",
          build_def["externalParameters"] == {"version": "1.2.3", "commit": commit,
                                              "repository": "https://github.com/owner/troubadour"}
          and build_def["resolvedDependencies"][0]["digest"] == {"gitCommit": commit}
          and run["builder"]["id"].endswith("release.yml@refs/tags/v1.2.3")
          and run["metadata"]["invocationId"].endswith("/actions/runs/42/attempts/1"))

    proc = subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=tmp / "a",
                          capture_output=True, text=True, check=False)
    check("sha256sum -c accepts SHA256SUMS", proc.returncode == 0, proc.stdout.strip())
    lines = files[3].read_text().splitlines()
    check("SHA256SUMS covers the three release files",
          lines == [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in files[:3]])

    check("refuses a version that is not X.Y.Z",
          refused(out=tmp / "c", version="v1.2.3", commit=commit, repo=repo, env=ENV,
                  components=COMPONENTS))
    check("refuses an abbreviated commit",
          refused(out=tmp / "c", version="1.2.3", commit=commit[:12], repo=repo, env=ENV,
                  components=COMPONENTS))
    check("refuses a commit the repository lacks",
          refused(out=tmp / "c", version="1.2.3", commit="0" * 40, repo=repo, env=ENV,
                  components=COMPONENTS))
    check("refuses a non-empty output directory",
          refused(out=tmp / "a", version="1.2.3", commit=commit, repo=repo, env=ENV,
                  components=COMPONENTS))
    check("usage error without three arguments", ra.main([]) == 2)

    web_checks(tmp, repo)
    failed = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
