"""Boot the already verified release archive twice in the read-only CI dry run."""
import argparse
import asyncio
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tarfile
import tempfile


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def probe(port, restart):
    import requests
    from agentcore.account_settings import can_use_private_endpoints, check_public_endpoint
    from server import config
    from server.deps import store
    from server.storage.base import StoreError

    require(not can_use_private_endpoints("owner"), "private model access enabled")
    try:
        check_public_endpoint("http://127.0.0.1/")
    except StoreError:
        pass
    else:
        raise RuntimeError("loopback model endpoint accepted by default")

    email = "archive@example.invalid"
    row = store.get_user_by_email(email)
    require(bool(row) == restart, "unexpected account state after boot")
    uid = row["id"] if restart else store.create_user(email, secrets.token_urlsafe())
    base = f"http://127.0.0.1:{port}"
    with requests.Session() as client:
        client.trust_env = False

        def get(path):
            return client.get(base + path, allow_redirects=False)

        health = get("/healthz")
        require(health.status_code == 200 and health.json() == {"ok": True, "store": "ok"},
                "archive database not healthy")
        home = get("/")
        require(home.status_code == 200 and home.content == Path("web/index.html").read_bytes(),
                "packaged web entry point missing")
        client.cookies.set(config.COOKIE_NAME, store.new_session(uid))
        current = get("/api/me")
        require(current.status_code == 200 and current.json()["email"] == email, "fresh session rejected")
        with store._lock:
            store._conn.execute("UPDATE sessions SET created_at = 0 WHERE user_id = ?", (uid,))
            store._conn.commit()
        require(get("/api/me").status_code == 401, "expired session did not return 401")


async def boot(restart):
    import uvicorn
    from server.app import app

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started and not task.done():
                await asyncio.sleep(0)
            require(server.started, "server did not start")
            await asyncio.to_thread(probe, listener.getsockname()[1], restart)
        finally:
            server.should_exit = True
            await task


# Only the extracted application is on the child import path besides Python
# and the server dependencies. The test harness stays outside the archive.
CHILD = """
import asyncio
import os
import runpy
import sys

sys.path.insert(0, os.getcwd())
smoke = runpy.run_path(sys.argv[1])
asyncio.run(smoke['boot'](sys.argv[2] == 'restart'))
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
                   TROUBADOUR_NIGHTLY_ENABLED="false", TROUBADOUR_HEARTBEAT_ENABLED="false")
        for phase in ("initial", "restart"):
            subprocess.run([sys.executable, "-I", "-c", CHILD, str(Path(__file__).resolve()), phase],
                           check=True, cwd=source, env=env)
            print(f"PASS {phase}: database, web, account, session expiry, default endpoint policy")


if __name__ == "__main__":
    main()
