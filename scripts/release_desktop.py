"""Build, test and inventory the Linux desktop. Only the tag job may push."""
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

from release_artifacts import sha256


def docker(*args, data=None):
    return subprocess.check_output(["docker", *args], input=data).decode().strip()


def inventory(image, version, commit, rows):
    packages = {}
    for line in rows.splitlines():
        status, name, ver, arch = line.split("\t")
        url = f"pkg:deb/debian/{quote(name, safe='')}@{quote(ver, safe='')}?arch={arch}"
        if status != "installed" or not all((name, ver, arch)) or url in packages:
            raise ValueError("incomplete or duplicate package")
        packages[url] = {"type": "library", "name": name, "version": ver, "purl": url, "bom-ref": url}
    if not packages:
        raise ValueError("empty image package inventory")
    root = {"type": "container", "name": "troubadour-sandbox", "version": version,
            "bom-ref": image, "properties": [{"name": "troubadour:commit", "value": commit},
                                            {"name": "troubadour:platform", "value": "linux/amd64"}]}
    return {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "metadata": {"component": root}, "components": [packages[k] for k in sorted(packages)]}


def smoke(image):
    if docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image) != "linux/amd64":
        raise ValueError("expected a native Linux amd64 build")
    container = docker("run", "--network=none", "-d", "-e", "VNC_PASSWORD=" + secrets.token_hex(4), image)
    try:
        # Match the manager's _wait_ports startup window and polling interval.
        started = time.monotonic()
        while True:
            try:
                docker("exec", container, "curl", "-fs", "--max-time", "1", "http://127.0.0.1:6080/vnc.html")
                docker("exec", container, "xdotool", "getdisplaygeometry")
                docker("exec", container, "pgrep", "-x", "xfdesktop")
                docker("exec", container, "python3", "-c",
                       "import socket; s=socket.create_connection(('127.0.0.1',5900), 1); "
                       "raise SystemExit(s.makefile('rb').read(4)!=b'RFB ')")
                break
            except subprocess.CalledProcessError:
                if time.monotonic() - started >= 60:
                    raise
                time.sleep(0.25)
        return docker("exec", container, "dpkg-query", "-W",
                      "-f=${db:Status-Status}\\t${Package}\\t${Version}\\t${Architecture}\\n")
    finally:
        docker("rm", "-f", container)


def publish(repository, tag, image):
    name = f"{repository}:{tag}"
    docker("tag", image, name)
    output = docker("push", name)
    matches = re.findall(rf"^{re.escape(tag)}: digest: (sha256:[a-f0-9]{{64}}) size: [0-9]+$", output, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError("missing or ambiguous registry digest")
    ref = repository + "@" + matches[0]
    docker("pull", ref)
    if docker("image", "inspect", "--format", "{{.Id}}", ref) != image:
        raise ValueError("registry returned a different desktop image")
    return ref


def build_context(commit):
    # Match build_sandbox_image.sh, including COPY sources, without sending
    # any untracked files or changes made after the gate ran.
    return subprocess.check_output(["git", "archive", "--format=tar", f"{commit}:scripts"])


def main(mode):
    commit, version = os.environ["COMMIT"], os.environ["VERSION"]
    repo = os.environ["GITHUB_REPOSITORY"].lower()
    dist = Path("dist")
    path = dist / f"troubadour-sandbox-{version}-amd64.cdx.json"
    if mode == "build":
        image = docker("build", "--quiet", "-f", "Dockerfile.sandbox", "--label", f"org.opencontainers.image.revision={commit}",
                       "--label", f"org.opencontainers.image.source=https://github.com/{repo}", "-", data=build_context(commit))
        if not re.fullmatch("sha256:[0-9a-f]{64}", image):
            raise ValueError("expected an image ID")
        doc = inventory(image, version, commit, smoke(image))
        print(image, len(doc["components"]), "installed packages")
        path.write_text(json.dumps(doc, indent=2) + "\n")
    elif mode == "publish":
        image = json.loads(path.read_text())["metadata"]["component"]["bom-ref"]
        ref = publish(f"ghcr.io/{repo}-sandbox", f"v{version}-{commit}-amd64", image)
        path = dist / "sandbox-amd64.txt"
        path.write_text(ref + "\n")
    else:
        raise ValueError(mode)
    with (dist / "SHA256SUMS").open("a") as sums:
        sums.write(f"{sha256(path)}  {path.name}\n")


if __name__ == "__main__":
    main(sys.argv[1])
