"""Run the diagnostic as a process with synthetic Docker responses."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "doctor.py"


def check(name, value):
    print("PASS" if value else "FAIL", name)
    assert value, name


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    cli = root / "docker"
    sentinel = root / ".env"
    sentinel.write_text("PRIVATE_HOST_TOKEN=not-for-output")

    def invoke(port=8123, *args):
        run = subprocess.run([sys.executable, str(SCRIPT), "--json", "--port", str(port), *args],
                             cwd=root, env=dict(os.environ, PATH=directory),
                             text=True, capture_output=True)
        assert "not-for-output" not in run.stdout + run.stderr
        return run

    def docker(text):
        cli.write_text("#!/bin/sh\n" + 'test "$*" = "version --format json" || exit 7\n' + text)
        cli.chmod(0o700)

    run = invoke()
    check("missing executable reported", run.returncode == 1 and json.loads(run.stdout)["docker"]["status"] == "missing")
    docker("echo not-for-output >&2; exit 1")
    run = invoke()
    check("unreachable daemon reported without stderr", run.returncode == 1 and
          json.loads(run.stdout)["docker"]["status"] == "unavailable")
    docker("echo not-for-output")
    check("malformed response rejected", json.loads(invoke().stdout)["docker"]["status"] == "invalid")
    docker("""echo '{"Client":{"Version":"1.0"},"Server":null}'""")
    check("a CLI alone cannot pass", invoke().returncode == 1)
    docker("""echo '{"Client":{"Version":"1.0"},"Server":{"Version":"2.0"},"Other":"not-for-output"}'""")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        run = invoke(port)
        result = json.loads(run.stdout)
        check("occupied loopback port blocks setup", run.returncode == 1 and result["port"]["status"] == "busy")
        check("distinct CLI and daemon versions", result["docker"] == {
            "client": "1.0", "server": "2.0", "status": "available"})
        check("host resources measured", result["disk_free_bytes"] > 0 and result["cpu_count"] > 0)
        check("KVM capability reported separately", result["kvm"] in ("absent", "accessible", "unavailable"))
    check("retry after releasing the port", json.loads(invoke(port).stdout)["port"]["status"] == "available")
    check("invalid port rejected before probing", invoke(65536).returncode == 2)
    check("existing files unchanged", sentinel.read_text() == "PRIVATE_HOST_TOKEN=not-for-output"
          and set(root.iterdir()) == {sentinel, cli})
