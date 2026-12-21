"""What a repeated release job does with each state GitHub can hold (#508).

Runs scripts/release_state.py against a real git repository and real bundle
files. Only `gh` is a stand-in: it serves a folder as the release and records
every call, so the checks also show that nothing is ever written. Signatures are
simulated: the stand-in accepts one exact SHA256SUMS.
Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "release_state.py"
RESULTS: list[bool] = []
GH = r'''#!/usr/bin/env python3
import json, os, pathlib, shutil, sys
args, root = sys.argv[1:], pathlib.Path(os.environ["FAKE"])
fake = json.loads((root / "fake.json").read_text())
with open(root / "calls", "a") as log:
    log.write(" ".join(args[:2]) + "\n")
def fail(text, code=1):
    print(text, file=sys.stderr); sys.exit(code)
if args[:2] == ["api", "repos/Test/app/git/ref/tags/v1.2.3"]:
    if not fake["tag"]: fail("gh: Not Found (HTTP 404)")
    print(json.dumps({"object": fake["tag"]}))
elif args[:2] == ["api", "repos/Test/app/git/tags/annotation"]:
    print(json.dumps({"object": {"type": "commit", "sha": fake["peeled"]}}))
elif args[:3] == ["api", "--paginate", "repos/Test/app/releases"]:
    if fake["fault"] == "list": fail("gh: Server Error (HTTP 502)")
    for tag, draft in fake["releases"]:
        print(json.dumps({"tag_name": tag, "draft": draft}))
elif args[:3] == ["release", "download", "v1.2.3"]:
    if fake["fault"] == "download": fail("connection reset")
    shutil.copytree(root / "public", args[args.index("--dir") + 1])
elif args == ["attestation", "verify", "SHA256SUMS", "--bundle", "release.sigstore.json",
              "--repo", "Test/app", "--signer-workflow", "Test/app/.github/workflows/release.yml",
              "--source-ref", "refs/tags/v1.2.3", "--source-digest", fake["signed_commit"]]:
    if pathlib.Path("SHA256SUMS").read_text() != fake["signed"]: fail("verification failed")
else:
    fail("unexpected: " + " ".join(args), 91)
'''


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {'' if ok else detail}".rstrip())


def git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=repo, check=True, capture_output=True).stdout


def sums(folder: Path, names: list[str]) -> str:
    return "".join(f"{hashlib.sha256((folder / n).read_bytes()).hexdigest()}  {n}\n" for n in names)


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        repo = base / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        (repo / "app.py").write_text("print('release')\n")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "one")
        commit = git(repo, "rev-parse", "HEAD").decode().strip()
        (base / "bin").mkdir()
        (base / "bin" / "gh").write_text(GH)
        (base / "bin" / "gh").chmod(0o700)

        good = base / "good"
        good.mkdir()
        tarball, desktop, image = ("troubadour-1.2.3.tar.gz", "troubadour-sandbox-1.2.3-amd64.cdx.json",
                                   "sandbox-amd64.txt")
        (good / tarball).write_bytes(git(repo, "archive", "--format=tar.gz",
                                         "--prefix=troubadour-1.2.3/", commit))
        # An earlier attempt's own provenance: this run would write another one.
        (good / "troubadour-1.2.3.provenance.json").write_text('{"invocation": "first attempt"}')
        (good / "troubadour-1.2.3.cdx.json").write_text("{}")
        (good / desktop).write_text("{}")
        (good / image).write_text(f"ghcr.io/test/app-sandbox@sha256:{'a' * 64}\n")
        (good / "troubadour-1.2.3.apk").write_bytes(b"fixture")
        names = [tarball, "troubadour-1.2.3.apk", "troubadour-1.2.3.cdx.json", "troubadour-1.2.3.provenance.json", desktop, image]
        (good / "SHA256SUMS").write_text(sums(good, names))
        (good / "release.sigstore.json").write_text("simulated")

        def probe(label: str, want: str | None, says: str = "", *, change=None, quick: bool = False,
                  resign: bool = False, **fake) -> None:
            """`want` is the state, or None for a refusal. `resign` makes the
            stand-in accept the changed manifest, so only the check under test refuses."""
            case = base / label.replace(" ", "-")
            shutil.copytree(good, case / "public")
            if change:
                change(case / "public")
            manifest = case / "public" / "SHA256SUMS"
            signed = manifest if resign else good / "SHA256SUMS"
            state = {"tag": {"type": "commit", "sha": commit}, "peeled": commit, "fault": "",
                     "releases": [["v1.2.3", False]], "signed": signed.read_text(),
                     "signed_commit": commit, **fake}
            (case / "fake.json").write_text(json.dumps(state))
            env = dict(os.environ, PATH=f"{base / 'bin'}{os.pathsep}{os.environ['PATH']}", FAKE=str(case),
                       GITHUB_REPOSITORY="Test/app", GITHUB_REF_NAME="v1.2.3", COMMIT=commit,
                       GITHUB_OUTPUT=str(case / "output"), GITHUB_STEP_SUMMARY=str(case / "summary"))
            done = subprocess.run([sys.executable, str(SCRIPT), *(["--quick"] if quick else [])],
                                  cwd=repo, env=env, capture_output=True, text=True, check=False)
            calls = (case / "calls").read_text().splitlines()
            output = (case / "output").read_text() if (case / "output").exists() else ""
            summary = (case / "summary").read_text() if (case / "summary").exists() else ""
            if want:
                ok = (done.returncode == 0 and done.stdout == want + "\n"
                      and output == f"state={want}\n" and says in summary)
            else:
                ok = (done.returncode == 1 and not output and says in done.stderr and says in summary)
            if quick:
                ok = ok and "release download" not in calls
            ok = ok and all(c.startswith("api ") or c in ("release download", "attestation verify")
                            for c in calls)
            check(f"{label}: {want or 'refused'}", ok, f"rc={done.returncode} {done.stdout}{done.stderr} {calls}")

        def rewrite(name: str, text: str, listed: list[str] | None = None):
            def change(folder: Path) -> None:
                (folder / name).write_text(text)
                (folder / "SHA256SUMS").write_text(sums(folder, listed or names))
            return change

        def relist(*lines: str):
            return lambda folder: (folder / "SHA256SUMS").write_text("".join(lines))

        annotated = {"type": "tag", "sha": "annotation"}
        every = (good / "SHA256SUMS").read_text().splitlines(True)
        probe("tag only", "absent", releases=[["v1.2.2", False]])
        probe("draft left by a failed attempt", "draft", releases=[["v1.2.3", True], ["v1.2.2", False]])
        probe("intact public release", "published")
        probe("intact public release on an annotated tag", "published", tag=annotated)
        probe("public release without a desktop image", "published", resign=True,
              change=lambda f: ((f / image).unlink(), (f / "SHA256SUMS").write_text(sums(f, names[:-1]))))
        probe("extra file on a public release", "published", "covered by no checksum: added.apk",
              change=lambda f: (f / "added.apk").write_text("x"))
        probe("public release read without downloading it", "published", quick=True, fault="download")

        probe("no tag", None, "HTTP 404", tag=None)
        probe("tag on another commit", None, "but the gate accepted", tag={"type": "commit", "sha": "b" * 40})
        probe("annotated tag on another commit", None, "but the gate accepted", tag=annotated, peeled="b" * 40)
        probe("two releases for one tag", None, "2 releases use tag", releases=[["v1.2.3", True], ["v1.2.3", False]])
        probe("failed lookup", None, "HTTP 502", fault="list")
        probe("failed lookup when read quickly", None, "HTTP 502", fault="list", quick=True)
        probe("failed download", None, "connection reset", fault="download")
        for name in [*names, "SHA256SUMS", "release.sigstore.json"]:
            probe(f"public release missing {name}", None, f"has no {name}",
                  change=lambda f, name=name: (f / name).unlink())
        for name in names:
            probe(f"damaged {name}", None, "does not match its checksum",
                  change=lambda f, name=name: (f / name).write_bytes(b"damaged"))
        for i, name in enumerate(names[:-1]):
            probe(f"checksums omitting {name}", None, f"does not list {name}", resign=True,
                  change=relist(*every[:i], *every[i + 1:]))
        probe("checksums listing a file twice", None, "repeated line", resign=True, change=relist(*every, every[0]))
        probe("checksums naming a path", None, "malformed", resign=True, change=relist(*every, f"{'0' * 64}  ../x\n"))
        probe("checksums nobody signed", None, "verification failed",
              change=rewrite("troubadour-1.2.3.cdx.json", "replaced"))
        probe("signature for another commit", None, "unexpected: attestation verify", signed_commit="b" * 40)
        probe("desktop reference to another image", None, "does not name a digest", resign=True,
              change=rewrite(image, f"ghcr.io/other/app@sha256:{'a' * 64}\n"))
        probe("signed archive that does not open", None, "does not open", resign=True,
              change=rewrite(tarball, "not a tarball"))

        (repo / "app.py").write_text("print('something else')\n")
        git(repo, "commit", "-qam", "two")
        other = git(repo, "archive", "--format=tar.gz", "--prefix=troubadour-1.2.3/", "HEAD")

        def swap(folder: Path) -> None:
            (folder / tarball).write_bytes(other)
            (folder / "SHA256SUMS").write_text(sums(folder, names))
        probe("signed archive of another commit", None, "is not commit", resign=True, change=swap)

    failed = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
