"""Boot the server archive twice in disposable storage on a read-only runner."""
import argparse
import asyncio
import contextlib
import os
from pathlib import Path
import re
import secrets
import site
import socket
import subprocess
import sys
import sysconfig
import tarfile
import tempfile

#: Per-probe request timeout: the 10 s the journey suites pass to requests, so a
#: handler blocked on the store lock fails a named check instead of holding the
#: dry-run job open for GitHub's six-hour default.
REQUEST_TIMEOUT_S = 10
#: The readiness window the sandbox manager waits for its containers
#: (``SandboxManager._wait_ports``: 60 s at 0.25 s), reused rather than invented.
STARTUP_WINDOW_S = 60
STARTUP_POLL_S = 0.25
#: Each phase subprocess is bounded so a wedged child cannot hold the dry-run
#: job to GitHub's six-hour limit: the 60 s readiness window plus its probes.
PHASE_TIMEOUT_S = 120
#: Bounded server shutdown after the probes finish or fail.
SHUTDOWN_TIMEOUT_S = 10


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def probe(port, restart, source):
    import requests
    from server import config
    from server.deps import store

    source = Path(source).resolve()
    for module in ("server.app", "server.config", "server.deps"):
        origin = Path(sys.modules[module].__file__).resolve()
        require(origin.is_relative_to(source),
                f"{module} imported from the checkout, not the archive: {origin}")

    email = "archive@example.invalid"
    password = os.environ.get("TROUBADOUR_SMOKE_PASSWORD")
    require(bool(password), "smoke password missing from the phase environment")
    row = store.get_user_by_email(email)
    require(bool(row) == restart, "unexpected account state after boot")
    if restart:
        uid = row["id"]
    else:
        uid = store.create_user(email, password)

    base = f"http://127.0.0.1:{port}"
    with requests.Session() as client:
        client.trust_env = False

        def get(path):
            return client.get(base + path, allow_redirects=False, timeout=REQUEST_TIMEOUT_S)

        health = get("/healthz")
        require(health.status_code == 200 and health.json() == {"ok": True, "store": "ok"},
                "archive database not healthy")
        home = get("/")
        page = Path("web/index.html")
        require(home.status_code == 200 and page.is_file()
                and home.content == page.read_bytes(),
                "packaged web entry point missing")
        for ref in sorted(set(re.findall(r'(?:src|href)="([^"]+)"', home.text))):
            if ref.startswith(("http://", "https://", "//", "#", "data:")):
                continue
            asset = get("/" + ref.lstrip("/"))
            require(asset.status_code == 200, f"packaged web asset missing: {ref}")

        # The packaged sign-in path, not a session minted in the harness: the
        # response is what applies the cookie attributes a browser checks.
        login = client.post(base + "/api/login", json={"email": email, "password": password},
                            allow_redirects=False, timeout=REQUEST_TIMEOUT_S)
        require(login.status_code == 200 and login.cookies.get(config.COOKIE_NAME)
                and "httponly" in (login.headers.get("set-cookie") or "").lower(),
                "packaged sign-in did not issue an httponly session cookie")
        current = get("/api/me")
        require(current.status_code == 200 and current.json()["email"] == email,
                "fresh session rejected")
        private = client.put(base + "/api/settings",
                             json={"base_url": "http://127.0.0.1:11434/v1"},
                             allow_redirects=False, timeout=REQUEST_TIMEOUT_S)
        require(private.status_code == 400,
                "packaged server accepted a private model endpoint by default")
        with store._lock:
            store._conn.execute("UPDATE sessions SET created_at = 0 WHERE user_id = ?", (uid,))
            store._conn.commit()
        require(get("/api/me").status_code == 401, "expired session did not return 401")


async def boot(restart, source):
    import uvicorn
    from server.app import app

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))

        async def wait_started():
            while not server.started and not task.done():
                await asyncio.sleep(STARTUP_POLL_S)

        try:
            try:
                await asyncio.wait_for(wait_started(), timeout=STARTUP_WINDOW_S)
            except asyncio.TimeoutError:
                require(False, "server did not start within the sandbox readiness window")
            require(server.started, "server did not start")
            await asyncio.to_thread(probe, listener.getsockname()[1], restart, source)
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, timeout=SHUTDOWN_TIMEOUT_S)
            except asyncio.TimeoutError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                raise RuntimeError(
                    f"server did not shut down within {SHUTDOWN_TIMEOUT_S}s")


# The archive is a `git archive` of the whole commit, tests/ included; what keeps
# the checkout off the import path is -I plus cwd=source, so server, agentcore
# and sandboxctl resolve inside the extracted tree. -I also drops the user
# site-packages, where this host keeps the server dependencies, and the phase
# children get a disposable HOME, so main() passes this interpreter's
# site-packages directories to CHILD explicitly instead of relying on either.
# probe()'s import-origin check is the backstop for a leaked checkout.
CHILD = """
import asyncio
import os
import runpy
import sys

sys.path.insert(0, os.getcwd())
# Insert ahead of the system dist-packages, not at the end: a stale system
# typing_extensions would otherwise shadow the user-site one pydantic needs.
for entry in reversed(sys.argv[4].split(os.pathsep)):
    if entry and entry not in sys.path:
        sys.path.insert(1, entry)
smoke = runpy.run_path(sys.argv[1])
asyncio.run(smoke['boot'](sys.argv[2] == 'restart', sys.argv[3]))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        with tarfile.open(args.archive, "r:gz") as archive:
            archive.extractall(root, filter="data")
        source = root / args.archive.name.removesuffix(".tar.gz")
        require(source.is_dir() and not source.is_symlink(), "unexpected archive root")
        state = root / "state"
        state.mkdir()
        env = dict(HOME=str(state), PATH=str(state), TROUBADOUR_ENV_FILE="",
                   TROUBADOUR_DB_PATH=str(state / "db.sqlite"),
                   TROUBADOUR_SANDBOX_ROOT=str(state / "sandboxes"),
                   TROUBADOUR_SANDBOX_MODE="elastic", TROUBADOUR_BIND="127.0.0.1",
                   TROUBADOUR_SEARCH="off", TROUBADOUR_CRON_ENABLED="false",
                   TROUBADOUR_NIGHTLY_ENABLED="false", TROUBADOUR_HEARTBEAT_ENABLED="false",
                   TROUBADOUR_SMOKE_PASSWORD=secrets.token_urlsafe())
        # -I keeps the checkout off the import path but drops the user
        # site-packages, and the disposable HOME hides them anyway, so hand
        # CHILD this interpreter's site-packages directories explicitly.
        site_dirs = [sysconfig.get_paths()["purelib"]]
        try:
            user_site = site.getusersitepackages()
        except Exception:
            user_site = ""
        if user_site:
            site_dirs.append(user_site)
        for phase in ("initial", "restart"):
            try:
                completed = subprocess.run(
                    [sys.executable, "-I", "-c", CHILD,
                     str(Path(__file__).resolve()), phase, str(source),
                     os.pathsep.join(site_dirs)],
                    check=False, cwd=source, env=env, timeout=PHASE_TIMEOUT_S,
                    capture_output=True, text=True)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(
                    f"archive smoke phase {phase!r} timed out after {PHASE_TIMEOUT_S}s") from exc
            if completed.stdout:
                print(completed.stdout, end="")
            if completed.stderr:
                print(completed.stderr, end="", file=sys.stderr)
            if completed.returncode != 0:
                raise RuntimeError(
                    f"archive smoke phase {phase!r} failed with exit {completed.returncode}")
            require((state / "db.sqlite").is_file(),
                    "the configured database path was not used")
            require(not (source / "data").exists(),
                    "the archive wrote state into the extracted tree")
            print(f"PASS {phase}: database, web assets, sign-in, session expiry, default policy")


if __name__ == "__main__":
    main()
