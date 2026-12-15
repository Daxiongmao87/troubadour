"""Exercise the release desktop image contract without a Docker daemon."""
from __future__ import annotations

import contextlib
import inspect
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import release_artifacts as artifacts  # noqa: E402
import release_desktop as desktop  # noqa: E402
from sandboxctl.manager import SandboxManager  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    suffix = f" {str(detail)[:160]}" if detail else ""
    print(f"{'PASS' if ok else 'FAIL'} {name}{suffix}")


def main() -> int:
    image = "sha256:" + "1" * 64
    digest = "sha256:" + "2" * 64
    commit = "a" * 40
    repository = "ghcr.io/test/app-sandbox"
    tag = "v1.2.3-" + commit + "-amd64"

    # 1. Startup window parity with SandboxManager._wait_ports
    wait_default = inspect.signature(SandboxManager._wait_ports).parameters["timeout"].default
    check("smoke startup window matches SandboxManager._wait_ports default",
          desktop.STARTUP_WINDOW_S == wait_default,
          f"smoke={desktop.STARTUP_WINDOW_S} manager={wait_default}")

    # 2. Inventory CycloneDX envelope, distro qualifier, and named refusals
    distro = desktop.parse_os_release('ID=debian\nVERSION_ID="12"\nVERSION_CODENAME=bookworm\n')
    check("parse_os_release extracts Debian distro qualifier", distro == "debian-12", distro)
    row = "installed\tlibc6\t2:1+1\tamd64\n"
    doc = desktop.inventory(image, "1.2.3", commit, row, distro=distro)
    props = {p["name"]: p["value"] for p in doc["metadata"]["component"]["properties"]}
    check("desktop inventory uses shared CycloneDX 1.5 envelope with distro qualifier",
          doc["components"][0]["purl"] == "pkg:deb/debian/libc6@2%3A1%2B1?arch=amd64&distro=debian-12"
          and doc["metadata"]["component"]["bom-ref"] == image
          and doc["serialNumber"].startswith("urn:uuid:")
          and doc["metadata"]["tools"]["components"][0]["name"] == "scripts/release_desktop.py"
          and doc["dependencies"] == [{"ref": image, "dependsOn": [doc["components"][0]["bom-ref"]]}]
          and props.get("troubadour:base_distro") == "debian-12",
          json.dumps(doc)[:160])

    refusals = [
        ("empty", "", "empty image package inventory"),
        ("duplicate", row + row, "duplicate package purl"),
        ("non-installed", row.replace("installed", "unpacked"), "dpkg status 'unpacked'"),
        ("truncated", "truncated", "malformed dpkg inventory row 1 (1 fields"),
        ("empty field", "installed\tlibc6\t\tamd64", "empty field"),
    ]
    refusal_ok = True
    refusal_detail = ""
    for label, payload, needle in refusals:
        try:
            desktop.inventory(image, "1.2.3", commit, payload, distro=distro)
            refusal_ok = False
            refusal_detail = f"{label} did not raise"
            break
        except artifacts.ArtifactError as exc:
            if needle not in str(exc):
                refusal_ok = False
                refusal_detail = f"{label} got {exc!r}"
                break
    check("incomplete, malformed, non-installed, and duplicate package rows fail with named errors",
          refusal_ok, refusal_detail)

    bad_shape_ok = True
    for bad_ver, bad_sha in [("v1.2.3", commit), ("1.2.3", "abc1234")]:
        try:
            desktop.inventory(image, bad_ver, bad_sha, row)
            bad_shape_ok = False
        except artifacts.ArtifactError:
            pass
    check("version and commit shape rules match release_artifacts", bad_shape_ok)

    # 3. Publish digest verification + summary residue + anonymous pull warning
    line = f"{tag}: digest: {digest} size: 1000\n"
    pub_ok = True
    for output, pulled in [(line, image), (line, digest), ("", image), (line * 2, image),
                           (line.replace(tag, "other"), image), (line.replace(digest, "sha256:bad"), image)]:
        with patch.object(desktop, "docker", side_effect=["", output, "", pulled]) as cmd:
            try:
                ref = desktop.publish(repository, tag, image)
            except artifacts.ArtifactError:
                if pulled == image and output == line:
                    pub_ok = False
            else:
                if not (pulled == image and output == line and ref == repository + "@" + digest
                        and cmd.call_args_list[2].args == ("pull", ref)):
                    pub_ok = False
    check("registry pull verifies config identity and requires exactly one matching digest", pub_ok)

    # 3b. SBOM serial follows the inventory; identical content is stable
    same_doc = desktop.inventory(image, "1.2.3", commit, row, distro=distro)
    drifted_doc = desktop.inventory(image, "1.2.3", commit, row.replace("1+1", "1+2"), distro=distro)
    check("SBOM serialNumber is stable for identical content and changes on apt drift",
          same_doc["serialNumber"] == doc["serialNumber"]
          and drifted_doc["serialNumber"] != doc["serialNumber"])

    # 4. Smoke failure modes: immediate fail on 127, loud timeout naming bound & probe + logs
    err = io.StringIO()
    with patch.object(desktop, "docker", side_effect=[
        "linux/amd64", "cid1234567890",
        subprocess.CalledProcessError(127, ["docker", "exec"]),
    ]), patch.object(desktop.subprocess, "run", return_value=subprocess.CompletedProcess(
        ["docker"], 0, stdout="daemon log line\n", stderr="")), contextlib.redirect_stderr(err):
        try:
            desktop.smoke(image)
            fail_127 = False
        except artifacts.ArtifactError as exc:
            fail_127 = ("127" in str(exc) and "noVNC" in str(exc)
                        and "daemon log line" in err.getvalue())
    check("smoke fails immediately on exit 127 instead of spinning, printing logs", fail_127)

    # 4b. Readiness probe uses the RFB greeting with a bounded subprocess timeout
    mgr = SandboxManager.__new__(SandboxManager)
    with patch.object(SandboxManager, "_container", lambda self, uid: f"troubadour-{uid}"), \
            patch.object(desktop.subprocess, "run", return_value=subprocess.CompletedProcess(
                ["docker"], 0)) as probe_run:
        ready = mgr._vncd_ready(5)
    cmd = probe_run.call_args.args[0] if probe_run.call_args else []
    with patch.object(SandboxManager, "_container", lambda self, uid: f"troubadour-{uid}"), \
            patch.object(desktop.subprocess, "run", return_value=subprocess.CompletedProcess(
                ["docker"], 1)):
        not_ready = mgr._vncd_ready(5)
    with patch.object(SandboxManager, "_container", lambda self, uid: f"troubadour-{uid}"), \
            patch.object(desktop.subprocess, "run", side_effect=subprocess.TimeoutExpired("docker", 1)):
        timed_out = mgr._vncd_ready(5)
    check("_vncd_ready probes the RFB greeting with a one-second timeout",
          ready and not not_ready and not timed_out
          and "RFB " in " ".join(cmd)
          and probe_run.call_args.kwargs.get("timeout") == 1.0)

    # 4c. docker subprocesses are bounded
    with patch.object(desktop.subprocess, "check_output", return_value=b"ok\n") as co:
        desktop.docker("inspect", "x")
    check("docker helper passes a bounded timeout to every subprocess",
          co.call_args.kwargs.get("timeout") == desktop.DOCKER_TIMEOUT_S)

    times = iter([0.0, 61.0])
    with patch.object(desktop, "docker", side_effect=[
        "linux/amd64", "cid1234567890",
        subprocess.CalledProcessError(1, ["docker", "exec"]),
    ]), patch.object(desktop.time, "monotonic", side_effect=lambda: next(times)), \
            patch.object(desktop.subprocess, "run", return_value=subprocess.CompletedProcess(
                ["docker"], 0, stdout="daemon log line\n", stderr="")):
        try:
            desktop.smoke(image)
            timeout_ok = False
            timeout_msg = "did not raise"
        except artifacts.ArtifactError as exc:
            timeout_msg = str(exc)
            timeout_ok = ("60s" in timeout_msg and "SandboxManager._wait_ports" in timeout_msg
                          and "noVNC" in timeout_msg)
    check("smoke timeout names 60s window, failing probe, and captures logs before rm",
          timeout_ok, timeout_msg)

    # 5. Summary residue and private-package warning on main("publish")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dist = root / "dist"
        dist.mkdir()
        (dist / "troubadour-sandbox-1.2.3-amd64.cdx.json").write_text(
            json.dumps(doc), encoding="utf-8")
        summary = root / "summary.md"
        prev = Path.cwd()
        try:
            os.chdir(root)
            with patch.dict(os.environ, {
                "COMMIT": commit, "VERSION": "1.2.3",
                "GITHUB_REPOSITORY": "Test/App", "GITHUB_STEP_SUMMARY": str(summary),
            }), patch.object(desktop, "publish", return_value=f"{repository}@{digest}"), \
                    patch.object(desktop, "check_anonymous_pull", return_value=(False, "HTTP 401")):
                desktop.main("publish")
        finally:
            os.chdir(prev)
        sum_text = summary.read_text(encoding="utf-8")
        check("publish records pushed ref in step summary and warns when package is private",
              f"{repository}@{digest}" in sum_text and "not anonymously pullable" in sum_text
              and (dist / "sandbox-amd64.txt").read_text(encoding="utf-8").strip() == f"{repository}@{digest}",
              sum_text)

    # 6. Build context rejects short/unverified refs and archives tracked scripts/ only
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        scripts = repo / "scripts"
        scripts.mkdir()
        (scripts / "Dockerfile.sandbox").write_text("FROM scratch\nCOPY speech/ /speech/\n")
        (scripts / "speech").mkdir()
        data = scripts / "speech" / "fixture"
        data.write_bytes(b"original")
        (repo / "unrelated").write_text("outside build context")
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", "fixture"], cwd=repo, check=True)
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
        data.write_bytes(b"modified")
        (scripts / "local").write_text("untracked")
        short_rejected = False
        try:
            desktop.build_context(sha[:12], repo=repo)
        except artifacts.ArtifactError:
            short_rejected = True
        with tarfile.open(fileobj=io.BytesIO(desktop.build_context(sha, repo=repo))) as archive:
            names_ok = set(archive.getnames()) == {"Dockerfile.sandbox", "speech", "speech/fixture"}
            bytes_ok = archive.extractfile("speech/fixture").read() == b"original"
        check("build_context requires full verified commit and archives tracked scripts/ only",
              short_rejected and names_ok and bytes_ok)

    fails = [name for name, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
