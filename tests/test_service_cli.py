"""Check CLI dispatch with private stand-ins. Never start a host service."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "scripts" / "host" / "troubadour"


def run(*args):
    return subprocess.run(["/bin/bash", str(CLI), *args], cwd=root, env={"PATH": str(root)},
                          capture_output=True, text=True, check=False)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    for cmd in ("systemctl", "journalctl", "docker"):
        binary = root / cmd
        binary.write_text("""#!/bin/bash
printf '%s\\n' "${0##*/}" "$@" > log
if [[ $1 == version ]]; then
  echo '{"Client":{"Version":"25"},"Server":{"Version":"25"}}'
  exit 0
fi
echo response
exit 3
""")
        binary.chmod(0o700)
    log = root / "log"
    for action in ("start", "stop", "restart", "status"):
        result = run(action)
        assert result.returncode == 3 and result.stdout.strip() == "response", result
        assert log.read_text().splitlines() == ["systemctl", "--no-pager", action, "troubadour.service"]
        print("PASS", action, "forwards native output and status")
    for extra in ([], ["--follow"]):
        assert run("logs", *extra).returncode == 3
        assert log.read_text().splitlines() == ["journalctl", "--no-pager", "--unit=troubadour.service", *extra]
        print("PASS logs", extra)
    log.unlink()
    for args in ([], ["stop", "another.service"], ["logs", "--unit=other"], ["shell"], ["start;exit"]):
        assert run(*args).returncode == 2 and not log.exists(), args
    assert run("--help").returncode == 0 and not log.exists()
    print("PASS help and malformed requests invoke no service command")
    (root / "systemctl").unlink()
    assert run("status").returncode == 127
    print("PASS missing manager fails visibly")
    (root / "python3").symlink_to(sys.executable)
    result = run("doctor", "--json", "--port", "8123")
    assert json.loads(result.stdout)["port"]["number"] == 8123
    assert log.read_text().splitlines() == ["docker", "version", "--format", "json"]
    print("PASS doctor runs its existing diagnostic from another working directory")
