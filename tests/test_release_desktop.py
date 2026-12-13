"""Exercise the release image contract without a Docker daemon."""
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import release_desktop as desktop

image = "sha256:" + "1" * 64
digest = "sha256:" + "2" * 64
repository = "ghcr.io/test/app-sandbox"
tag = "v1.2.3-abc"
row = "installed\tlibc6\t2:1+1\tamd64\n"
doc = desktop.inventory(image, "1.2.3", "a" * 40, row)
assert doc["components"][0]["purl"] == "pkg:deb/debian/libc6@2%3A1%2B1?arch=amd64"
assert doc["metadata"]["component"]["bom-ref"] == image
print("PASS desktop inventory binds package versions and architecture to the tested image")
for data in ("", row + row, row.replace("installed", "unpacked"), "truncated"):
    try:
        desktop.inventory(image, "1.2.3", "a" * 40, data)
    except ValueError:
        continue
    raise AssertionError(data)
print("PASS incomplete and ambiguous package sets refused")
line = f"{tag}: digest: {digest} size: 1000\n"
for output, pulled in [(line, image), (line, digest), ("", image), (line * 2, image),
                       (line.replace(tag, "other"), image), (line.replace(digest, "sha256:bad"), image)]:
    with patch.object(desktop, "docker", side_effect=["", output, "", pulled]) as cmd:
        try:
            ref = desktop.publish(repository, tag, image)
        except ValueError:
            assert pulled != image or output != line
        else:
            assert pulled == image and output == line and ref == repository + "@" + digest
            assert cmd.call_args_list[2].args == ("pull", ref)
print("PASS registry pull verifies config identity and requires exactly one matching digest")
workflow = (ROOT / ".github/workflows/release.yml").read_text()
action = (ROOT / ".github/actions/release-build/action.yml").read_text()
assert "scripts/release_desktop.py build" in action and "docker login" not in action
assert workflow.count("packages: write") == 1
publisher = workflow.split("\n  github-release:")[1]
assert "packages: write" in publisher
assert publisher.index('= "$COMMIT"') < publisher.index("docker login") < publisher.index(
    "scripts/release_desktop.py publish") < publisher.index("uses: actions/attest@")
print("PASS only the gated publisher pushes an image before signing")

# A later checkout edit or local file must not become part of a gated image.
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
    previous = Path.cwd()
    try:
        os.chdir(repo)
        with tarfile.open(fileobj=io.BytesIO(desktop.build_context(sha))) as archive:
            assert set(archive.getnames()) == {"Dockerfile.sandbox", "speech", "speech/fixture"}
            assert archive.extractfile("speech/fixture").read() == b"original"
    finally:
        os.chdir(previous)
    print("PASS build includes tracked COPY inputs from the gated scripts tree only")
