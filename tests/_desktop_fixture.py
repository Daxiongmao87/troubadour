"""Opt-in CI desktop fixtures. Never resolve a real user's container name."""
import os
import re
import secrets
import shlex
import shutil
import subprocess
from contextlib import contextmanager


@contextmanager
def desktop_fixture(name, env):
    """The runner owns cleanup even if it has to kill the suite process group."""
    env.pop("TB_FIXTURE_CONTAINER", None)
    env.pop("TB_FIXTURE_DOCKER", None)
    image = env.pop("TB_TEST_DESKTOP_IMAGE", "")
    if name == "test_takeover.py" and env.get("TB_TEST_MISSING_DESKTOP") == "1":
        env["TB_FIXTURE_DOCKER"] = docker_cli()
    if name != "issue_fixes.py" or not image:
        yield
        return
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("expected a locally built desktop image ID")
    cli = docker_cli()
    cid = subprocess.check_output(
        [cli, "run", "--pull=never", "--network=none", "-d", "-e", "VNC_PASSWORD", image],
        env=dict(os.environ, VNC_PASSWORD=secrets.token_hex(16)), text=True).strip()
    if not re.fullmatch(r"[a-f0-9]{64}", cid):
        raise ValueError("missing disposable desktop ID")
    try:
        env.update(TB_FIXTURE_DOCKER=cli, TB_FIXTURE_CONTAINER=cid)
        yield
    finally:
        subprocess.run([cli, "rm", "-f", cid], check=True, stdout=subprocess.DEVNULL)


def docker_cli():
    cli = shutil.which("docker")
    if not cli:
        raise RuntimeError("desktop fixture needs Docker")
    return os.path.abspath(cli)


@contextmanager
def missing_desktop(cli):
    """Only inspect one absent fixture. All other Docker commands stay disabled."""
    from journey_kit import Env

    name = "tb-absent-" + secrets.token_hex(16)
    command = [cli, "container", "inspect", name]
    result = subprocess.run(command, check=False, capture_output=True, env=dict(os.environ, LC_ALL="C"))
    if result.returncode != 1 or b"No such" not in result.stderr:
        raise RuntimeError("could not establish an absent Docker fixture")
    server = Env()
    try:
        server.start()
        seen = server.tmp / "missing"
        stub = server.tmp / "bin" / "docker"
        stub.write_text(
            '#!/bin/sh\n[ "$1" = inspect ] && [ "$3" = "{{.State.Status}}" ] || exit 1\n'
            f'error=$(LC_ALL=C {shlex.join(command)} 2>&1)\n'
            'if [ "$?" = 1 ] && echo "$error" | grep -q "No such"; then\n'
            f'  touch {shlex.quote(str(seen))}\nfi\nexit 1\n')
        yield server.base, seen
    finally:
        server.stop()
