"""Build, test and inventory the Linux desktop. Only the tag job may push."""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlsplit

from release_artifacts import ArtifactError, COMMIT, VERSION, _git, _write_json, sbom, sha256

# Match SandboxManager._wait_ports (60 s startup window, 0.25 s poll) and
# SandboxManager._novnc_ready / _vncd_ready (1 s per-probe timeout).
STARTUP_WINDOW_S = 60.0
PROBE_TIMEOUT_S = 1.0
POLL_INTERVAL_S = 0.25
# Long docker operations (build, push, pull) have a job-level bound; each
# subprocess is additionally bounded so a wedged daemon cannot hang the job.
DOCKER_TIMEOUT_S = 900.0
# Post-probe collection and cleanup inside the container.
COLLECT_TIMEOUT_S = 30.0
# GHCR token + manifest reads for the anonymous pull check.
REGISTRY_TIMEOUT_S = 10.0
_MISSING_TOOL_CODES = {125, 126, 127}


def docker(*args, data=None, timeout=DOCKER_TIMEOUT_S):
    return subprocess.check_output(["docker", *args], input=data, timeout=timeout).decode().strip()


def parse_os_release(text: str) -> str:
    """Extract a stable Debian distro qualifier (e.g. 'debian-12') from /etc/os-release."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split("=", 1)
        fields[k.strip()] = v.strip().strip('"').strip("'")
    dist_id = fields.get("ID", "").lower()
    ver = fields.get("VERSION_ID", "") or fields.get("VERSION_CODENAME", "")
    if dist_id and ver:
        return f"{dist_id}-{ver}"
    return dist_id


def inventory(image: str, version: str, commit: str, rows: str, distro: str = "") -> dict:
    if not VERSION.match(version):
        raise ArtifactError(f"version {version!r} is not X.Y.Z")
    if not COMMIT.match(commit):
        raise ArtifactError(f"commit {commit!r} is not a full 40-character id")
    packages: dict[str, dict] = {}
    for idx, line in enumerate(rows.splitlines(), start=1):
        parts = line.split("\t")
        if len(parts) != 4:
            raise ArtifactError(
                f"malformed dpkg inventory row {idx} ({len(parts)} fields, expected 4): {line!r}")
        status, name, ver, arch = parts
        if not all((status, name, ver, arch)):
            raise ArtifactError(
                f"empty field in dpkg inventory row {idx}: status={status!r} name={name!r} ver={ver!r} arch={arch!r}")
        if status != "installed":
            raise ArtifactError(
                f"package {name!r} has dpkg status {status!r}; refusing non-installed row in release inventory")
        qualifiers = f"arch={quote(arch, safe='')}"
        if distro:
            qualifiers += f"&distro={quote(distro, safe='')}"
        url = f"pkg:deb/debian/{quote(name, safe='')}@{quote(ver, safe='')}?{qualifiers}"
        if url in packages:
            raise ArtifactError(f"duplicate package purl {url!r} in inventory")
        packages[url] = {"type": "library", "name": name, "version": ver, "purl": url, "bom-ref": url}
    if not packages:
        raise ArtifactError("empty image package inventory")
    extra_props = [{"name": "troubadour:platform", "value": "linux/amd64"}]
    if distro:
        extra_props.append({"name": "troubadour:base_distro", "value": distro})
    return sbom(
        version,
        commit,
        [packages[k] for k in sorted(packages)],
        component_type="container",
        component_name="troubadour-sandbox",
        root_ref=image,
        extra_properties=extra_props,
        tool_name="scripts/release_desktop.py",
    )


def smoke(image: str) -> tuple[str, str]:
    if docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image) != "linux/amd64":
        raise ArtifactError("expected a native Linux amd64 build")
    container = docker("run", "--network=none", "-d", "-e", "VNC_PASSWORD=" + secrets.token_hex(4), image)
    probes = [
        ("noVNC", ["curl", "-fs", "--max-time", str(int(PROBE_TIMEOUT_S)), "http://127.0.0.1:6080/vnc.html"]),
        ("display", ["xdotool", "getdisplaygeometry"]),
        ("desktop", ["supervisorctl", "status", "desktop"]),
        ("rfb_greeting", ["python3", "-c",
                          f"import socket; s=socket.create_connection(('127.0.0.1', 5900), {PROBE_TIMEOUT_S}); "
                          "raise SystemExit(s.makefile('rb').read(4) != b'RFB ')"]),
    ]
    def print_logs():
        try:
            logs = subprocess.run(["docker", "logs", container], check=False,
                                  capture_output=True, text=True, timeout=COLLECT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return
        if logs.stdout or logs.stderr:
            print(f"--- container logs ({container[:12]}) ---\n{logs.stdout}{logs.stderr}",
                  file=sys.stderr)

    try:
        started = time.monotonic()
        last_probe = "startup"
        while True:
            try:
                for probe_name, cmd in probes:
                    last_probe = probe_name
                    out = docker("exec", container, *cmd, timeout=PROBE_TIMEOUT_S)
                    if probe_name == "desktop" and "RUNNING" not in out:
                        raise subprocess.CalledProcessError(1, ["docker", "exec", container, *cmd], output=out)
                break
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                if (isinstance(exc, subprocess.CalledProcessError)
                        and exc.returncode in _MISSING_TOOL_CODES):
                    print_logs()
                    raise ArtifactError(
                        f"desktop smoke probe {last_probe!r} exited {exc.returncode} "
                        "(missing tool or container exec error)") from exc
                if time.monotonic() - started >= STARTUP_WINDOW_S:
                    print_logs()
                    reason = ("timed out" if isinstance(exc, subprocess.TimeoutExpired)
                              else f"exited {exc.returncode}")
                    raise ArtifactError(
                        f"desktop smoke timed out after {STARTUP_WINDOW_S:.0f}s "
                        f"(SandboxManager._wait_ports window) waiting on probe "
                        f"{last_probe!r} ({reason})") from exc
                time.sleep(POLL_INTERVAL_S)
        rows = docker("exec", container, "dpkg-query", "-W",
                      "-f=${db:Status-Status}\\t${Package}\\t${Version}\\t${Architecture}\\n",
                      timeout=COLLECT_TIMEOUT_S)
        os_release = docker("exec", container, "cat", "/etc/os-release", timeout=COLLECT_TIMEOUT_S)
        return rows, parse_os_release(os_release)
    finally:
        try:
            subprocess.run(["docker", "rm", "-f", container], check=False,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=COLLECT_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            pass


def check_anonymous_pull(repository: str, digest: str) -> tuple[bool, str]:
    """Verify whether a GHCR manifest is anonymously pullable (public visibility)."""
    parsed = urlsplit(f"https://{repository}")
    if parsed.hostname != "ghcr.io":
        return True, "non-ghcr registry"
    pkg = parsed.path.lstrip("/")
    if not re.fullmatch(r"[a-z0-9._-]+/[a-z0-9._-]+", pkg):
        return False, f"unexpected package path {pkg!r}"
    token_url = f"https://ghcr.io/token?service=ghcr.io&scope=repository:{pkg}:pull"
    try:
        with urllib.request.urlopen(token_url, timeout=REGISTRY_TIMEOUT_S) as resp:  # nosec B310
            token = json.loads(resp.read().decode()).get("token", "")
        if not token:
            return False, "anonymous token response omitted token"
        req = urllib.request.Request(
            f"https://ghcr.io/v2/{pkg}/manifests/{digest}",
            method="HEAD",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json",
            },
        )
        with urllib.request.urlopen(req, timeout=REGISTRY_TIMEOUT_S) as resp:  # nosec B310
            return resp.status == 200, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (OSError, ValueError) as exc:
        return False, str(exc)


def publish(repository: str, tag: str, image: str) -> str:
    name = f"{repository}:{tag}"
    docker("tag", image, name)
    output = docker("push", name)
    matches = re.findall(rf"^{re.escape(tag)}: digest: (sha256:[a-f0-9]{{64}}) size: [0-9]+$", output, re.MULTILINE)
    if len(matches) != 1:
        raise ArtifactError("missing or ambiguous registry digest")
    ref = repository + "@" + matches[0]
    docker("pull", ref)
    if docker("image", "inspect", "--format", "{{.Id}}", ref) != image:
        raise ArtifactError("registry returned a different desktop image")
    return ref


def build_context(commit: str, repo: Path = Path(".")) -> bytes:
    """Archive tracked scripts/ from the exact gated commit (matching build_sandbox_image.sh)."""
    if not COMMIT.match(commit):
        raise ArtifactError(f"commit {commit!r} is not a full 40-character id")
    resolved = _git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
    if resolved != commit:
        raise ArtifactError(f"{commit} is not a full commit id in this repository")
    return subprocess.check_output(["git", "-C", str(repo), "archive", "--format=tar", f"{commit}:scripts"])


def _append_summary(line: str) -> None:
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def main(mode: str) -> None:
    commit, version = os.environ["COMMIT"], os.environ["VERSION"]
    if not VERSION.match(version):
        raise ArtifactError(f"version {version!r} is not X.Y.Z")
    if not COMMIT.match(commit):
        raise ArtifactError(f"commit {commit!r} is not a full 40-character id")
    repo = os.environ["GITHUB_REPOSITORY"].lower()
    dist = Path("dist")
    path = dist / f"troubadour-sandbox-{version}-amd64.cdx.json"
    if mode == "build":
        # Match build_sandbox_image.sh (--network=host works on hosts with restricted docker0).
        image = docker("build", "--network=host", "--quiet", "-f", "Dockerfile.sandbox",
                       "--label", f"org.opencontainers.image.revision={commit}",
                       "--label", f"org.opencontainers.image.source=https://github.com/{repo}",
                       "-", data=build_context(commit))
        if not re.fullmatch("sha256:[0-9a-f]{64}", image):
            raise ArtifactError(f"expected an image ID, got {image!r}")
        rows, distro = smoke(image)
        doc = inventory(image, version, commit, rows, distro=distro)
        print(image, len(doc["components"]), "installed packages", distro or "unknown-distro")
        _write_json(path, doc)
    elif mode == "publish":
        image = json.loads(path.read_text(encoding="utf-8"))["metadata"]["component"]["bom-ref"]
        repository = f"ghcr.io/{repo}-sandbox"
        tag = f"v{version}-{commit}-amd64"
        ref = publish(repository, tag, image)
        path = dist / "sandbox-amd64.txt"
        path.write_text(ref + "\n", encoding="utf-8")
        _append_summary(f"Desktop image pushed: `{ref}` (tag `{tag}`)")
        digest = ref.split("@", 1)[1]
        public_ok, detail = check_anonymous_pull(repository, digest)
        if not public_ok:
            msg = (f"Desktop package {repository} is not anonymously pullable yet ({detail}). "
                   "Set package visibility to Public in GitHub Packages settings before rollout.")
            print(f"::warning::{msg}", file=sys.stderr)
            _append_summary(f"Warning: {msg}")
    else:
        raise ArtifactError(f"unknown mode {mode!r}; expected 'build' or 'publish'")
    with (dist / "SHA256SUMS").open("a", encoding="utf-8") as sums:
        sums.write(f"{sha256(path)}  {path.name}\n")


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("build", "publish"):
        print("usage: python3 scripts/release_desktop.py {build|publish}", file=sys.stderr)
        sys.exit(2)
    try:
        main(sys.argv[1])
    except (ArtifactError, KeyError) as exc:
        print(f"release_desktop: {exc}", file=sys.stderr)
        sys.exit(1)
