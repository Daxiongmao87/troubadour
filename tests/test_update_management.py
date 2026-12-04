"""Comprehensive verification suite for #43:
Integrated server and Android update management with conditional navbar indicators.

Covers:
1. SemVer parsing, cached canonical GitHub Releases polling, graceful offline
   handling, install-method compatibility + safe manual guidance, secret redaction.
2. Owner-only authorization on /api/updates/indicators and /api/system/updates*
   (non-owners never see server update indicators and receive 403 on update APIs).
3. Detached out-of-process durable updater (scripts/apply_update.py) against a
   real temp git repo + bare remote + SQLite DB + release.jks signing key:
   - successful update + DB backup + signing key preservation
   - concurrency lock (exit 2 / HTTP 409)
   - interrupted job reconciliation (dead PID -> interrupted)
   - failed migration rollback + consistent DB backup restoration + secret redaction
   - failed health-check rollback
4. Native Android in-app installer contract checks (REQUEST_INSTALL_PACKAGES,
   UpdateInstallReceiver, AppUpdater PackageInstaller session + verification,
   Signer full SHA-256 matching).
5. Full Playwright behavior matrix, native Android modal progress/permission/error/
   cancel/retry lifecycle, browser session & persistent dismissal + Settings reset,
   zero floating banners, keyboard navigation, accessible labels, and responsive
   visual verification across portrait phone (375x812), landscape phone (667x375),
   tablet (820x1024), and desktop (1280x820) in light and dark modes.
"""
from __future__ import annotations

import fcntl
import hashlib
import http.server
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

import requests  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from server import updater  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
SHOTS = ROOT / "shots" / "issue43"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:140]}]" if detail else ""))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_health_server(healthy: bool = True):
    port = free_port()
    state = {"healthy": healthy}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/healthz" and state["healthy"]:
                body = json.dumps({"ok": True, "store": "ok"}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(503)
                self.end_headers()

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, f"http://127.0.0.1:{port}/healthz", state


def start_fake_github_releases(payload_box: dict):
    port = free_port()

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            payload_box["hits"] = payload_box.get("hits", 0) + 1
            if payload_box.get("fail"):
                self.send_response(503)
                self.end_headers()
                return
            body = json.dumps(payload_box["releases"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, f"http://127.0.0.1:{port}/repos/Daxiongmao87/troubadour/releases"


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "Test")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr or res.stdout}")
    return res


def test_unit_helpers() -> None:
    check("semver parses stable tags", updater.parse_semver("v1.2.3") == (1, 2, 3))
    check("semver rejects prerelease", updater.parse_semver("v2.0.0-rc.1") is None)
    check("semver comparison newer", updater.is_newer_version("1.1.0", "1.0.0") is True)
    check("semver comparison equal", updater.is_newer_version("1.0.0", "1.0.0") is False)
    check("semver comparison older", updater.is_newer_version("0.9.9", "1.0.0") is False)
    parsed_nov = updater._parse_release_payload({"tag_name": "1.2.3", "draft": False, "prerelease": False})
    parsed_v = updater._parse_release_payload({"tag_name": "v1.2.3", "draft": False, "prerelease": False})
    check("release parser preserves exact tag string ('1.2.3' vs 'v1.2.3')",
          parsed_nov is not None and parsed_nov["tag"] == "1.2.3" and parsed_nov["version"] == "1.2.3"
          and parsed_v is not None and parsed_v["tag"] == "v1.2.3")
    # hasattr guard so a tree WITHOUT the helper reports FAIL rows rather than
    # crashing the suite - that is the RED half of this PR's RED->GREEN proof.
    if not hasattr(updater, "db_data_version"):
        check("db_data_version sees another process commit on one open connection",
              False, "updater.db_data_version does not exist")
        check("db_data_version returns None on a closed connection, never a number",
              False, "updater.db_data_version does not exist")
    else:
        with tempfile.TemporaryDirectory() as dvtd:
            dvp = Path(dvtd) / "dv.db"
            dcon = sqlite3.connect(str(dvp))
            dcon.execute("CREATE TABLE t(x)")
            dcon.commit()
            dcon.close()
            # One connection held open across the window the updater wants to
            # observe - the shape production uses, and the only shape where the
            # pragma moves at all (a fresh connection per read reports a static
            # number; measured 2026-12-04 before this was relied on).
            dcon = sqlite3.connect(str(dvp), timeout=15.0)
            v0 = updater.db_data_version(dcon)
            # A SEPARATE PROCESS commits while our connection stays open: the
            # shape the updater uses (the server writes, the updater watches).
            writer = subprocess.run(
                [sys.executable, "-c",
                 "import sqlite3; c = sqlite3.connect(%r); "
                 "c.execute('INSERT INTO t VALUES (1)'); c.commit(); c.close()" % str(dvp)],
                capture_output=True, text=True, timeout=30)
            v1 = updater.db_data_version(dcon)
            v_quiet = updater.db_data_version(dcon)
            check("db_data_version sees another process commit on one open connection",
                  writer.returncode == 0 and v0 is not None and v1 is not None
                  and v1 != v0 and v_quiet == v1,
                  f"rc={writer.returncode} {v0}->{v1}->{v_quiet} err={writer.stderr[:80]}")
            dcon.close()
            dead = sqlite3.connect(str(dvp))
            dead.close()
            check("db_data_version returns None on a closed connection, never a number",
                  updater.db_data_version(dead) is None,
                  repr(updater.db_data_version(dead)))
    check("origin remote verifier accepts canonical repo and rejects forks",
          updater._origin_matches_repo("https://github.com/Daxiongmao87/troubadour.git", "Daxiongmao87/troubadour")
          and updater._origin_matches_repo("git@github.com:Daxiongmao87/troubadour.git", "Daxiongmao87/troubadour")
          and not updater._origin_matches_repo("https://github.com/other/troubadour.git", "Daxiongmao87/troubadour"))

    raw = "Authorization: Bearer ghp_1234567890abcdef1234 api_key=sk-secretvalue123456 password=hunter2 token_count=1024 next_token=abc"
    red = updater.redact_secrets(raw)
    check("secret redaction strips secrets while preserving diagnostic token_count/short labels",
          "ghp_" not in red and "sk-secret" not in red and "hunter2" not in red
          and "[REDACTED]" in red and "token_count=1024" in red and "next_token=abc" in red,
          red)

    tmp = Path(tempfile.mkdtemp(prefix="tbupd-compat-"))
    try:
        non_git = tmp / "tarball"
        non_git.mkdir()
        c_ng = updater.detect_install_method(non_git)
        check("unsupported non-git install returns safe manual guidance",
              c_ng["supported"] is False and len(c_ng.get("manual_guidance") or []) >= 2,
              str(c_ng))

        git_dir = tmp / "dirty"
        git_dir.mkdir()
        git(git_dir, "init")
        (git_dir / "a.txt").write_text("hi\n")
        git(git_dir, "add", "a.txt")
        git(git_dir, "commit", "-m", "init")
        (git_dir / "a.txt").write_text("dirty\n")
        c_dirty = updater.detect_install_method(git_dir)
        check("dirty git checkout blocks destructive update with guidance",
              c_dirty["supported"] is False and "uncommitted" in (c_dirty.get("reason") or "").lower(),
              str(c_dirty))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_out_of_process_updater() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tbupd-e2e-"))
    health_srv, health_url, health_state = start_health_server(True)
    try:
        bare = tmp / "remote.git"
        work = tmp / "checkout"
        upd_dir = tmp / "updates"
        android_dir = tmp / "android"
        android_dir.mkdir()
        keystore = android_dir / "release.jks"
        keystore.write_bytes(b"FAKE-SIGNING-KEY-BYTES-MUST-NOT-CHANGE-43")
        ks_sha = hashlib.sha256(keystore.read_bytes()).hexdigest()
        (android_dir / "build.json").write_text(json.dumps({"version": "1.0.0", "version_code": 100}))

        git(tmp, "init", "--bare", str(bare))
        git(tmp, "clone", str(bare), str(work))
        (work / "pyproject.toml").write_text('[project]\nname = "troubadour"\nversion = "1.0.0"\n')
        (work / "server").mkdir()
        (work / "server" / "__init__.py").write_text("")
        (work / "server" / "db.py").write_text(
            "import sqlite3\nclass Store:\n    def __init__(self, path):\n"
            "        self._conn = sqlite3.connect(path)\n"
            "        self._conn.execute('CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT)')\n"
            "        self._conn.commit()\n"
        )
        (work / "scripts").mkdir()
        android_marker = tmp / "android_rebuilt.txt"
        rebuild_sh = work / "scripts" / "build_android.sh"
        # Publish like the real script does (troubadour.apk + build.json into
        # the persistent android dir) with a build counter that always changes,
        # so a rollback that fails to restore them is observable (#52 review).
        counter = tmp / "build_counter"
        build_fail = tmp / "fail_android_build"
        build_write = tmp / "db_write_during_build"
        write_helper = tmp / "live_write.py"
        write_helper.write_text(
            "import sqlite3, os\n"
            "c = sqlite3.connect(os.environ['TROUBADOUR_DB_PATH'])\n"
            "c.execute(\"INSERT INTO notes (body) VALUES ('written during update')\")\n"
            "c.commit(); c.close()\n")
        rebuild_sh.write_text(
            "#!/usr/bin/env bash\n"
            + f"echo rebuilt > {android_marker}\n"
            + f"n=$(($(cat {counter} 2>/dev/null || echo 0)+1)); echo $n > {counter}\n"
            + f"echo rebuilt-$n > {android_dir}/troubadour.apk\n"
            # Sentinel-armed failure AFTER the APK is replaced and BEFORE the
            # build record is written, i.e. the real script's publish order
            # (#52 review: rollback must still restore both artifacts).
            # A second sentinel simulates the running server committing a write
            # while the Android build is in flight (#52 review). It runs a helper
            # FILE, not python3 -c: the inline form was silently mangled by the
            # quoting nesting and simulated a write that never happened.
            + f"if [ -f {build_write} ]; then python3 {write_helper}; fi\n"
            + f"if [ -f {build_fail} ]; then echo 'disk full writing build record' >&2; exit 1; fi\n"
            + f"echo rebuilt-$n > {android_dir}/build.json\n")
        rebuild_sh.chmod(0o755)
        (work / "web").mkdir()
        (work / "web" / "app.js").write_text("// v1.0.0\n")
        git(work, "add", ".")
        git(work, "commit", "-m", "v1.0.0")
        git(work, "tag", "v1.0.0")
        git(work, "push", "origin", "HEAD", "--tags")
        rev_v100 = git(work, "rev-parse", "HEAD").stdout.strip()

        # Seed real SQLite user data
        db_path = tmp / "troubadour.db"
        import sqlite3
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        conn.execute("INSERT INTO notes (body) VALUES ('precious user data')")
        conn.commit()
        conn.close()

        # Prepare v1.1.0 (clean upgrade + web change -> triggers android rebuild)
        (work / "pyproject.toml").write_text('[project]\nname = "troubadour"\nversion = "1.1.0"\n')
        (work / "web" / "app.js").write_text("// v1.1.0\n")
        git(work, "add", ".")
        git(work, "commit", "-m", "v1.1.0")
        git(work, "tag", "v1.1.0")
        git(work, "push", "origin", "--tags")

        # Prepare v1.2.0 (broken migration that mutates DB then raises secret-bearing error)
        (work / "pyproject.toml").write_text('[project]\nname = "troubadour"\nversion = "1.2.0"\n')
        (work / "server" / "db.py").write_text(
            "import sqlite3\nclass Store:\n    def __init__(self, path):\n"
            "        c = sqlite3.connect(path)\n"
            "        c.execute('DELETE FROM notes')\n"
            "        c.commit()\n"
            "        raise RuntimeError('migration failed token=ghp_supersecret1234567890')\n"
        )
        git(work, "add", ".")
        git(work, "commit", "-m", "v1.2.0 broken migration")
        git(work, "tag", "v1.2.0")
        git(work, "push", "origin", "--tags")

        # Reset working checkout to v1.0.0
        git(work, "checkout", "--detach", rev_v100)

        base_env = dict(os.environ)
        base_env.update({
            # This fixture creates UNSIGNED local tags, and release-tag
            # signature verification is required by default (#52 review: the
            # update path executes target-revision code, so verification must
            # be on unless an operator opts out). The signed/unsigned/trusted
            # behaviour is covered by tests/test_signed_tag_verification.py;
            # here we exercise the update pipeline, so the fixture opts out.
            "TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS": "false",
            "TROUBADOUR_UPDATE_DIR": str(upd_dir),
            "TROUBADOUR_DB_PATH": str(db_path),
            "TROUBADOUR_ANDROID_DIR": str(android_dir),
            "TROUBADOUR_UPDATE_HEALTH_URL": health_url,
            "TROUBADOUR_UPDATE_HEALTH_TIMEOUT_S": "3",
            "TROUBADOUR_UPDATE_SKIP_DEPS": "1",
            "TROUBADOUR_UPDATE_ALLOW_NO_RESTART": "1",
            "TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE": "1",
        })

        # 0a. Unverified fork/local remote rejected when ALLOW_LOCAL_REMOTE is unset
        no_local_env = {k: v for k, v in base_env.items() if k != "TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE"}
        r_rem = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-badremote"],
            env=no_local_env, capture_output=True, text=True, timeout=30,
        )
        st_rem = json.loads((upd_dir / "state.json").read_text())
        check("unverified non-canonical git origin remote rejected safely",
              r_rem.returncode == 1 and "does not match configured release repository" in (st_rem.get("error") or ""),
              f"rc={r_rem.returncode} err={st_rem.get('error')}")

        # 0a2. Running under systemd without TROUBADOUR_UPDATE_LAUNCHER_CMD rejected safely
        sd_env = {k: v for k, v in base_env.items()
                  if k not in ("TROUBADOUR_UPDATE_ALLOW_NO_RESTART", "TROUBADOUR_UPDATE_LAUNCHER_CMD")}
        sd_env["TROUBADOUR_UPDATE_RESTART_CMD"] = "true"
        sd_env["INVOCATION_ID"] = "test-systemd-unit-invocation"
        r_sd = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-systemd"],
            env=sd_env, capture_output=True, text=True, timeout=30,
        )
        st_sd = json.loads((upd_dir / "state.json").read_text())
        check("systemd service without TROUBADOUR_UPDATE_LAUNCHER_CMD rejected safely",
              r_sd.returncode == 1 and "TROUBADOUR_UPDATE_LAUNCHER_CMD" in (st_sd.get("error") or ""),
              f"rc={r_sd.returncode} err={st_sd.get('error')}")

        # 0. Missing restart command blocks automated update with safe guidance
        no_restart_env = {k: v for k, v in base_env.items()
                          if k not in ("TROUBADOUR_UPDATE_RESTART_CMD", "TROUBADOUR_UPDATE_ALLOW_NO_RESTART")}
        r_nr = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-norestart"],
            env=no_restart_env, capture_output=True, text=True, timeout=30,
        )
        st_nr = json.loads((upd_dir / "state.json").read_text())
        check("missing TROUBADOUR_UPDATE_RESTART_CMD rejects automated update safely",
              r_nr.returncode == 1 and "TROUBADOUR_UPDATE_RESTART_CMD" in (st_nr.get("error") or ""),
              f"rc={r_nr.returncode} err={st_nr.get('error')}")

        # 0b. Pre-migration fetch failure does NOT replace live SQLite DB file
        db_ino_before = db_path.stat().st_ino
        r_fetch_fail = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v9.9.9", "--job-id", "job-badtag"],
            env=base_env, capture_output=True, text=True, timeout=30,
        )
        check("pre-migration fetch failure leaves live DB inode untouched",
              r_fetch_fail.returncode == 1 and db_path.stat().st_ino == db_ino_before,
              f"rc={r_fetch_fail.returncode} ino={db_ino_before}->{db_path.stat().st_ino}")

        # 1. Successful update v1.0.0 -> v1.1.0
        r_ok = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-ok"],
            env=base_env, capture_output=True, text=True, timeout=60,
        )
        st_ok = json.loads((upd_dir / "state.json").read_text())
        check("out-of-process update v1.0.0 -> v1.1.0 succeeds",
              r_ok.returncode == 0 and st_ok.get("status") == "succeeded"
              and updater.installed_version(work) == "1.1.0",
              f"rc={r_ok.returncode} status={st_ok.get('status')} ver={updater.installed_version(work)}")
        check("successful update creates DB backup & triggers APK rebuild preserving signing key",
              bool(st_ok.get("backup_path")) and Path(st_ok["backup_path"]).is_file()
              and android_marker.is_file()
              and hashlib.sha256(keystore.read_bytes()).hexdigest() == ks_sha)

        # 2. Concurrency lock prevents overlapping update
        lp = upd_dir / "updater.lock"
        fd = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            r_lock = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
                 "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-lock"],
                env=base_env, capture_output=True, text=True, timeout=30,
            )
            check("concurrency lock rejects overlapping updater with rc=2", r_lock.returncode == 2, str(r_lock.returncode))
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

        # 3. Interrupted update reconciliation (dead PID)
        old_env_dir = os.environ.get("TROUBADOUR_UPDATE_DIR")
        os.environ["TROUBADOUR_UPDATE_DIR"] = str(upd_dir)
        try:
            updater.write_state({"job_id": "job-dead", "status": "running", "phase": "checkout", "pid": 999999})
            reconciled = updater.read_state()
            check("interrupted update with dead PID transitions to interrupted",
                  reconciled.get("status") == "interrupted", str(reconciled.get("status")))
        finally:
            if old_env_dir is None:
                os.environ.pop("TROUBADOUR_UPDATE_DIR", None)
            else:
                os.environ["TROUBADOUR_UPDATE_DIR"] = old_env_dir

        # 4. Failed migration -> automatic git rollback + DB restore + secret redaction
        r_mig = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.2.0", "--job-id", "job-mig"],
            env=base_env, capture_output=True, text=True, timeout=60,
        )
        st_mig = json.loads((upd_dir / "state.json").read_text())
        c2 = sqlite3.connect(str(db_path))
        rows = [r[0] for r in c2.execute("SELECT body FROM notes").fetchall()]
        c2.close()
        raw_state_txt = (upd_dir / "state.json").read_text()
        check("failed migration rolls back git checkout & restores consistent DB backup",
              r_mig.returncode == 1 and st_mig.get("status") == "rolled_back"
              and updater.installed_version(work) == "1.1.0"
              and rows == ["precious user data"]
              and hashlib.sha256(keystore.read_bytes()).hexdigest() == ks_sha,
              f"rc={r_mig.returncode} status={st_mig.get('status')} ver={updater.installed_version(work)} rows={rows}")
        check("failed update state/logs redact secrets",
              "ghp_supersecret" not in raw_state_txt and "[REDACTED]" in raw_state_txt)

        # 5. Failed health check -> automatic rollback
        git(work, "checkout", "--detach", rev_v100)
        health_state["healthy"] = False
        apk_before = (android_dir / "troubadour.apk").read_bytes() \
            if (android_dir / "troubadour.apk").is_file() else None
        json_before = (android_dir / "build.json").read_text() \
            if (android_dir / "build.json").is_file() else None
        r_hc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-hc"],
            env=base_env, capture_output=True, text=True, timeout=60,
        )
        st_hc = json.loads((upd_dir / "state.json").read_text())
        check("failed health check triggers automatic rollback to prior version",
              r_hc.returncode == 1 and st_hc.get("status") == "rolled_back"
              and updater.installed_version(work) == "1.0.0",
              f"rc={r_hc.returncode} status={st_hc.get('status')} ver={updater.installed_version(work)}")

        # The rebuild published a NEW apk/build.json before the health check
        # failed; /api/android and /android/troubadour.apk must not keep
        # offering the rejected release after a rolled-back update (#52 review).
        apk_after = (android_dir / "troubadour.apk").read_bytes() \
            if (android_dir / "troubadour.apk").is_file() else None
        json_after = (android_dir / "build.json").read_text() \
            if (android_dir / "build.json").is_file() else None
        check("rolled-back update restores the previously published APK and build record",
              apk_after == apk_before and json_after == json_before,
              f"apk {apk_before!r}->{apk_after!r} json {json_before!r}->{json_after!r}")

        # And a SUCCESSFUL update must keep its new artifacts (the restore must
        # not fire on the happy path).
        health_state["healthy"] = True
        git(work, "checkout", "--detach", rev_v100)
        r_ok2 = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-keep2"],
            env=base_env, capture_output=True, text=True, timeout=60,
        )
        json_ok = (android_dir / "build.json").read_text()
        check("successful update keeps its newly published APK record (no spurious restore)",
              r_ok2.returncode == 0 and json_ok != json_before,
              f"rc={r_ok2.returncode} json={json_ok!r}")

        # Build dies AFTER replacing the APK and BEFORE writing build.json
        # (#52 review). The rejected APK must not stay published next to the
        # OLD build record: /api/android would advertise the old version while
        # serving the new file, and the app would never offer the fix.
        build_fail.touch()
        git(work, "checkout", "--detach", rev_v100)
        apk_bf = (android_dir / "troubadour.apk").read_text()
        json_bf = (android_dir / "build.json").read_text()
        r_bf = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-buildfail"],
            env=base_env, capture_output=True, text=True, timeout=60,
        )
        st_bf = json.loads((upd_dir / "state.json").read_text())
        apk_af = (android_dir / "troubadour.apk").read_text()
        json_af = (android_dir / "build.json").read_text()
        check("APK replaced by a build that then fails is restored with its build record",
              r_bf.returncode == 1 and st_bf.get("status") == "rolled_back"
              and apk_af == apk_bf and json_af == json_bf,
              f"rc={r_bf.returncode} status={st_bf.get('status')} "
              f"apk {apk_bf!r}->{apk_af!r} json {json_bf!r}->{json_af!r}")
        build_fail.unlink(missing_ok=True)

        # A user/worker write that lands while the update is still running is
        # NOT in the snapshot, so rollback reverts acknowledged data (#52
        # review). It must be archived and disclosed, not silently dropped.
        build_write.touch()
        build_fail.touch()
        git(work, "checkout", "--detach", rev_v100)
        r_w = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "apply_update.py"),
             "--repo", str(work), "--tag", "v1.1.0", "--job-id", "job-live-write"],
            env=base_env, capture_output=True, text=True, timeout=90,
        )
        st_w = json.loads((upd_dir / "state.json").read_text())
        # Proof the simulated write existed at all comes from the archive below;
        # the live DB is read after rollback, so it must NOT contain the row.
        live_after = sqlite3.connect(str(db_path))
        try:
            rows_after = [r[0] for r in live_after.execute("SELECT body FROM notes ORDER BY id")]
        finally:
            live_after.close()
        archived = Path(st_w.get("pre_rollback_backup") or "")
        rows_arch = []
        if archived.is_file():
            arc = sqlite3.connect(str(archived))
            try:
                rows_arch = [r[0] for r in arc.execute("SELECT body FROM notes ORDER BY id")]
            finally:
                arc.close()
        warned = bool(st_w.get("rollback_warnings")) or "reverted" in str(st_w.get("message", ""))
        check("rollback archives and discloses writes made during the update",
              r_w.returncode == 1 and st_w.get("status") == "rolled_back"
              and "written during update" not in rows_after
              and "written during update" in rows_arch
              and warned and archived.is_file(),
              f"rc={r_w.returncode} status={st_w.get('status')} live={rows_after} "
              f"archived={rows_arch} warned={warned}")
        build_write.unlink(missing_ok=True)
    finally:
        health_srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def test_android_native_contract() -> None:
    manifest = (ROOT / "android/app/src/main/AndroidManifest.xml").read_text()
    app_updater = (ROOT / "android/app/src/main/java/org/troubadour/app/AppUpdater.java").read_text()
    receiver = (ROOT / "android/app/src/main/java/org/troubadour/app/UpdateInstallReceiver.java").read_text()
    signer = (ROOT / "android/app/src/main/java/org/troubadour/app/Signer.java").read_text()
    main_act = (ROOT / "android/app/src/main/java/org/troubadour/app/MainActivity.java").read_text()

    check("Android manifest declares REQUEST_INSTALL_PACKAGES and non-exported receiver",
          "android.permission.REQUEST_INSTALL_PACKAGES" in manifest
          and 'android:name=".UpdateInstallReceiver"' in manifest
          and 'android:exported="false"' in manifest)
    check("AppUpdater downloads to private cache, verifies pkg/ver/sig/sha256, and uses PackageInstaller",
          "getCacheDir()" in app_updater
          and "PackageInstaller.SessionParams" in app_updater
          and "USER_ACTION_REQUIRED" in app_updater
          and "ACTION_MANAGE_UNKNOWN_APP_SOURCES" in app_updater
          and "canRequestPackageInstalls()" in app_updater
          and "Signer.signaturesMatch(" in app_updater
          and "getPackageArchiveInfo(" in app_updater
          and "DIRECTORY_DOWNLOADS" not in app_updater)
    # Source contract (same convention as the Java checks above; the give-up
    # branch needs ~5 min of failed polls to reach live, so it is pinned here):
    # when polling gives up, the message tells the owner to click "Check for
    # updates", so that button must be re-enabled (#52 review).
    ujs = (ROOT / "web" / "updates.js").read_text()
    giveup = ujs[ujs.index("POLL_RETRY_MAX"):]
    giveup = giveup[:giveup.index("Server not responding") + 400] \
        if "Server not responding" in giveup else giveup
    # A plain same-origin APK link carries no digest, and AppUpdater refuses a
    # download it cannot verify, so both interception points must fetch the
    # published metadata first and fall back to the browser when there is none
    # (#52 review: the Settings update link was intercepted and then rejected).
    check("plain APK links fetch published verification metadata before installing",
          "startVerifiedApkUpdate(" in main_act
          and 'appUpdater.start(u.toString(), "",' not in main_act
          and 'appUpdater.start(url, "",' not in main_act,
          [ln.strip() for ln in main_act.splitlines()
           if "appUpdater.start(" in ln][:3])
    helper = main_act[main_act.index("startVerifiedApkUpdate(String url)"):] \
        if "startVerifiedApkUpdate(String url)" in main_act else ""
    helper = helper[:helper.index("private void openOutside")] if "private void openOutside" in helper else helper
    check("APK-link metadata comes from /api/android and falls back to the browser",
          "/api/android" in helper and 'optString("sha256"' in helper
          and "dig.isEmpty()" in helper and "openOutside(Uri.parse(url))" in helper,
          helper[:120])
    # Turning the signature gate off must be visible where the Update button is
    # rendered, not only in .env.example (#52 review: with the gate off, an
    # update runs the fetched release's own code as the service user). The field
    # must be read defensively so an older server that omits it is not reported
    # as insecure.
    ujs_src = (ROOT / "web" / "updates.js").read_text()
    check("Settings warns when release signature verification is off",
          "data.require_signed_tags === false" in ujs_src
          and "sys-update__insecure" in ujs_src
          and "Release signature verification is OFF" in ujs_src,
          [ln.strip()[:80] for ln in ujs_src.splitlines()
           if "require_signed_tags" in ln][:2])
    css_src = (ROOT / "web" / "css" / "shell.css").read_text()
    check("the insecure-mode warning is styled with the repo danger tokens",
          ".sys-update__insecure" in css_src
          and "var(--danger)" in css_src.split(".sys-update__insecure", 1)[1][:220],
          css_src.split(".sys-update__insecure", 1)[1][:90] if ".sys-update__insecure" in css_src else "missing")
    check("update poll give-up re-enables the manual Check-for-updates button",
          "sys-update__check" in ujs and "stuck.disabled = false" in giveup,
          giveup[:160])

    check("UpdateInstallReceiver handles PackageInstaller status callbacks",
          "PackageInstaller.EXTRA_STATUS" in receiver and "Intent.EXTRA_INTENT" in receiver)
    # commit() starts an ASYNCHRONOUS install (#52 review): the session must not
    # be closed on the path that committed, only on the paths that still own it.
    commit_at = app_updater.index("session.commit(")
    tail = app_updater[commit_at:commit_at + 1400]
    check("PackageInstaller session is not closed after commit (async install)",
          "committed = true" in tail and "session != null && !committed" in tail,
          tail[:200])
    check("Signer verifies full SHA-256 certificate digests",
          "signaturesMatch(" in signer and "fullSha256(" in signer)
    check("MainActivity routes same-origin APK updates to AppUpdater and handles permission return",
          "AppUpdater.INSTALL_PERM_REQUEST" in main_act
          and "appUpdater.onPermissionReturn()" in main_act
          and "appUpdater.onActivityResumed()" in main_act
          and "__troubadourAppUpdateState" in main_act
          and "return appUpdater.start(" in main_act
          and "currentPageUrl" in main_act)

    # Verify start_update serializes concurrent launches via start.lock (TOCTOU guard)
    tmp_lock = Path(tempfile.mkdtemp(prefix="tbupd-startlock-"))
    prev_upd = os.environ.get("TROUBADOUR_UPDATE_DIR")
    prev_no_rst = os.environ.get("TROUBADOUR_UPDATE_ALLOW_NO_RESTART")
    prev_local = os.environ.get("TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE")
    try:
        os.environ["TROUBADOUR_UPDATE_DIR"] = str(tmp_lock)
        os.environ["TROUBADOUR_UPDATE_ALLOW_NO_RESTART"] = "1"
        os.environ["TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE"] = "1"
        slp = updater.start_lock_path()
        fd = os.open(str(slp), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        orig_check = updater.check_latest_release
        orig_compat = updater.detect_install_method
        updater.check_latest_release = lambda force=False, root=None: {
            "installed_version": "1.0.0",
            "update_available": True,
            "release": {"version": "1.4.0", "tag": "v1.4.0"},
        }
        updater.detect_install_method = lambda root=None: {"supported": True, "reason": ""}
        try:
            got_conflict = False
            try:
                updater.start_update(target_version="1.4.0")
            except updater.UpdateConflictError:
                got_conflict = True
            check("start_update rejects concurrent launch while start.lock is held", got_conflict)
        finally:
            updater.check_latest_release = orig_check
            updater.detect_install_method = orig_compat
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
    finally:
        for k, v in (
            ("TROUBADOUR_UPDATE_DIR", prev_upd),
            ("TROUBADOUR_UPDATE_ALLOW_NO_RESTART", prev_no_rst),
            ("TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE", prev_local),
        ):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp_lock, ignore_errors=True)


def test_live_api_and_ui() -> None:
    SHOTS.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="tbupd-ui-"))
    gh_box = {
        "hits": 0,
        "fail": False,
        "releases": [
            {"tag_name": "v2.0.0-rc1", "prerelease": True, "draft": False, "body": "rc"},
            {"tag_name": "v1.4.0", "prerelease": False, "draft": False,
             "html_url": "https://github.com/Daxiongmao87/troubadour/releases/tag/v1.4.0",
             "published_at": "2026-12-03T00:00:00Z",
             "body": "## Highlights\n- Integrated update management\n- Faster sandboxes"},
        ],
    }
    gh_srv, gh_tpl = start_fake_github_releases(gh_box)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    db_path = tmp / "troubadour.db"
    android_dir = tmp / "android"
    android_dir.mkdir()
    apk_bytes = b"PK\x03\x04dummy-apk-payload-for-http-serve"
    apk_sha = hashlib.sha256(apk_bytes).hexdigest()
    (android_dir / "troubadour.apk").write_bytes(apk_bytes)
    (android_dir / "build.json").write_text(json.dumps({
        "version": "1.0.0",
        "version_code": 200,
        "web_build": "build-apk-200",
        "signer": "aabbccdd11223344",
        "size": len(apk_bytes),
        "sha256": apk_sha,
        "built_at": time.time(),
    }))

    env = dict(os.environ)
    env.update({
        "TROUBADOUR_BIND": "127.0.0.1",
        "TROUBADOUR_PORT": str(port),
        "TROUBADOUR_DB_PATH": str(db_path),
        "TROUBADOUR_SANDBOX_ROOT": str(tmp / "sandboxes"),
        "TROUBADOUR_UPLOAD_ROOT": str(tmp / "uploads"),
        "TROUBADOUR_ANDROID_DIR": str(android_dir),
        "TROUBADOUR_UPDATE_DIR": str(tmp / "updates"),
        "TROUBADOUR_UPDATE_API_URL": gh_tpl,
        "TROUBADOUR_UPDATE_CHECK_TTL_S": "3600",
        "TROUBADOUR_REGISTRATION": "open",
        "TROUBADOUR_CRON_ENABLED": "false",
    })
    srv = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        # Wait for /healthz
        ready = False
        for _ in range(60):
            try:
                if requests.get(f"{base}/healthz", timeout=2).status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(0.25)
        check("live server boots cleanly", ready)
        if not ready:
            return

        # Unauthenticated requests rejected
        check("unauthenticated /api/updates/indicators -> 401",
              requests.get(f"{base}/api/updates/indicators", timeout=5).status_code == 401)
        check("unauthenticated /api/system/updates -> 401",
              requests.get(f"{base}/api/system/updates", timeout=5).status_code == 401)

        # Register owner (first user) and member (second user)
        owner_s = requests.Session()
        r_o = owner_s.post(f"{base}/api/register",
                           json={"email": "owner@example.com", "password": "owner-password-123"},
                           timeout=10)
        me_o = owner_s.get(f"{base}/api/me", timeout=10).json()
        check("owner registered", r_o.status_code == 201 and me_o.get("role") == "owner", str(me_o)[:100])

        member_s = requests.Session()
        r_m = member_s.post(f"{base}/api/register",
                            json={"email": "member@example.com", "password": "member-password-123"},
                            timeout=10)
        me_m = member_s.get(f"{base}/api/me", timeout=10).json()
        check("member registered", r_m.status_code == 201 and me_m.get("role") == "member", str(me_m)[:100])

        # Owner sees server update; prerelease ignored; cached on second call
        ind_o = owner_s.get(f"{base}/api/updates/indicators", timeout=10).json()
        hits_after_1 = gh_box["hits"]
        ind_o2 = owner_s.get(f"{base}/api/updates/indicators", timeout=10).json()
        check("owner /api/updates/indicators reports stable v1.4.0 (ignores rc) and caches",
              ind_o.get("server_update_available") is True
              and ind_o.get("available_version") == "1.4.0"
              and ind_o2.get("available_version") == "1.4.0"
              and gh_box["hits"] == hits_after_1,
              f"ind={ind_o} hits={hits_after_1}->{gh_box['hits']}")

        # Member NEVER sees server update indicator and gets 403 on all system update APIs
        ind_m = member_s.get(f"{base}/api/updates/indicators", timeout=10).json()
        check("member /api/updates/indicators hides server update",
              ind_m.get("server_update_available") is False and ind_m.get("available_version") is None,
              str(ind_m))
        check("member GET /api/system/updates -> 403",
              member_s.get(f"{base}/api/system/updates", timeout=10).status_code == 403)
        check("member POST /api/system/updates/check -> 403",
              member_s.post(f"{base}/api/system/updates/check", json={}, timeout=10).status_code == 403)
        check("member POST /api/system/updates/apply -> 403",
              member_s.post(f"{base}/api/system/updates/apply", json={"version": "1.4.0"}, timeout=10).status_code == 403)

        # Owner /api/system/updates returns release notes & compatibility
        sys_o = owner_s.get(f"{base}/api/system/updates", timeout=10).json()
        check("owner GET /api/system/updates returns versions & release notes",
              sys_o.get("update_available") is True
              and (sys_o.get("release") or {}).get("version") == "1.4.0"
              and "Integrated update management" in ((sys_o.get("release") or {}).get("notes") or ""),
              str(sys_o.get("installed_version")))

        # Graceful network failure on forced check
        gh_box["fail"] = True
        chk_fail = owner_s.post(f"{base}/api/system/updates/check", json={}, timeout=10)
        check("graceful network failure on check returns 200 with check_error",
              chk_fail.status_code == 200 and bool(chk_fail.json().get("check_error")),
              str(chk_fail.json().get("check_error")))
        gh_box["fail"] = False
        owner_s.post(f"{base}/api/system/updates/check", json={}, timeout=10)

        # /api/android includes version_code, app_build, signer, sha256
        a_info = owner_s.get(f"{base}/api/android", timeout=10).json()
        check("/api/android exposes version_code, app_build, signer, sha256",
              a_info.get("available") is True and a_info.get("version_code") == 200
              and a_info.get("signer") == "aabbccdd11223344" and a_info.get("sha256") == apk_sha)

        # --- Playwright UI + Behavior Matrix + Responsive Visual QA ---
        owner_cookie = owner_s.cookies.get("tb_session")
        member_cookie = member_s.cookies.get("tb_session")

        def open_ctx(browser, *, cookie, ua, viewport, dark=False, init_js=None):
            ctx = browser.new_context(
                viewport=viewport,
                user_agent=ua,
                color_scheme="dark" if dark else "light",
            )
            ctx.add_cookies([{"name": "tb_session", "value": cookie, "url": base}])
            if init_js:
                ctx.add_init_script(init_js)
            page = ctx.new_page()
            if dark:
                page.add_init_script("localStorage.setItem('tb-theme', 'dark');")
            else:
                page.add_init_script("localStorage.setItem('tb-theme', 'light');")
            page.goto(base, wait_until="networkidle")
            page.wait_for_selector(".header", timeout=10000)
            page.wait_for_timeout(400)
            return ctx, page

        def check_layout(page, label):
            metrics = page.evaluate("""() => {
                const ov = document.scrollingElement.scrollWidth - window.innerWidth;
                const hdr = document.querySelector('.header');
                const hdrOv = hdr ? hdr.scrollWidth - hdr.clientWidth : 0;
                const btns = [...document.querySelectorAll('.header__update-btn:not([hidden])')];
                const avatar = document.querySelector('.avatar');
                const toggle = document.querySelector('.header__toggle');
                const rects = btns.map(b => b.getBoundingClientRect());
                const avR = avatar ? avatar.getBoundingClientRect() : null;
                const tgR = toggle ? toggle.getBoundingClientRect() : null;
                let overlap = false;
                const all = [...rects, ...(avR ? [avR] : []), ...(tgR && tgR.width > 0 ? [tgR] : [])];
                for (let i = 0; i < all.length; i++) {
                    for (let j = i + 1; j < all.length; j++) {
                        const a = all[i], b = all[j];
                        if (a.right > b.left + 1 && a.left < b.right - 1 && a.bottom > b.top + 1 && a.top < b.bottom - 1) {
                            overlap = true;
                        }
                    }
                }
                const orderOk = (!rects.length || !avR) ? true : rects.every(r => r.right <= avR.left + 2);
                const minTouch = rects.length ? Math.min(...rects.map(r => Math.min(r.width, r.height))) : 40;
                return {
                    ov, hdrOv, overlap, orderOk, minTouch,
                    floatingOffer: document.querySelectorAll('.app-offer').length,
                    visibleCount: btns.length,
                };
            }""")
            check(f"layout [{label}]: no overflow, no overlap, before avatar, no .app-offer",
                  metrics["ov"] <= 1 and metrics["hdrOv"] <= 1 and not metrics["overlap"]
                  and metrics["orderOk"] and metrics["floatingOffer"] == 0
                  and metrics["minTouch"] >= 32,
                  str(metrics))

        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                desktop_ua = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"
                android_browser_ua = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/126.0.0.0 Mobile Safari/537.36"
                ios_ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"
                native_ua_behind = (
                    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Mobile Safari/537.36 "
                    "TroubadourAndroid/build-apk-150 TroubadourSigner/aabbccdd11223344 "
                    "TroubadourAppCode/150 TroubadourAppVersion/1.0.0"
                )
                native_ua_current = (
                    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Mobile Safari/537.36 "
                    "TroubadourAndroid/build-apk-200 TroubadourSigner/aabbccdd11223344 "
                    "TroubadourAppCode/200 TroubadourAppVersion/1.0.0"
                )
                native_ua_foreign = (
                    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Mobile Safari/537.36 "
                    "TroubadourAndroid/build-apk-150 TroubadourSigner/deadbeef99999999 "
                    "TroubadourAppCode/150 TroubadourAppVersion/1.0.0"
                )

                # 1. Owner on Desktop (1280x820, light): Server glyph only, no phone glyph; keyboard Enter -> Settings -> System
                c1, p1 = open_ctx(browser, cookie=owner_cookie, ua=desktop_ua, viewport={"width": 1280, "height": 820})
                srv_btn = p1.locator('.header__update-btn[data-update-kind="server"]')
                app_btn = p1.locator('.header__update-btn[data-update-kind="app"]')
                check("owner desktop: server glyph visible, app glyph hidden",
                      srv_btn.is_visible() and not app_btn.is_visible())
                check("owner desktop: accessible aria-label & title on server glyph",
                      "Server update available" in (srv_btn.get_attribute("aria-label") or "")
                      and "System" in (srv_btn.get_attribute("title") or ""))
                check_layout(p1, "owner-desktop-1280-light")
                p1.screenshot(path=str(SHOTS / "01-desktop-owner-header-light.png"))

                # Keyboard activate server glyph -> deep-links to Settings -> System
                srv_btn.focus()
                p1.keyboard.press("Enter")
                p1.wait_for_selector(".settings-system .sys-update__versions", timeout=8000)
                p1.wait_for_timeout(300)
                sys_txt = p1.locator(".settings-system").inner_text()
                check("server glyph deep-links to Settings -> System with versions & release notes",
                      "Installed: v1.0.0" in sys_txt and "Latest stable: v1.4.0" in sys_txt
                      and "Integrated update management" in sys_txt, sys_txt[:180])
                p1.screenshot(path=str(SHOTS / "02-desktop-settings-system-light.png"))

                # Signature gate OFF must be stated on this same screen. The
                # suite's server runs with the default (on), so the owner's own
                # status response is served with the field flipped - that renders
                # the shipped renderer, not a copy of it (#52 review).
                def _unsigned_status(route):
                    payload = route.fetch().json()
                    payload["require_signed_tags"] = False
                    route.fulfill(status=200, json=payload)

                # Context-level on purpose: a page-level route never sees this
                # fetch (the SPA's request is issued through the service worker)
                # and silently leaves the real response in place - measured
                # 2026-12-04, alert count 0 vs 1.
                c1.route("**/api/system/updates", _unsigned_status)
                p1.goto(f"{base}/#chat", wait_until="networkidle")
                p1.goto(f"{base}/#settings/system", wait_until="networkidle")
                p1.wait_for_selector(".sys-update__versions", timeout=8000)
                warn = p1.locator(".sys-update__insecure")
                warn_txt = warn.inner_text() if warn.count() else ""
                warn_box = warn.bounding_box() if warn.count() else None
                check("desktop 1280: signature-OFF alert renders inside Settings -> System",
                      warn.count() == 1 and "signature verification is OFF" in warn_txt
                      and warn_box is not None and warn_box["height"] > 24,
                      f"count={warn.count()} box={warn_box} txt={warn_txt[:120]!r}")
                p1.screenshot(path=str(SHOTS / "02b-desktop-settings-system-unsigned.png"))
                # Negative control: with the field true the alert must not render.
                c1.unroute("**/api/system/updates")
                p1.goto(f"{base}/#chat", wait_until="networkidle")
                p1.goto(f"{base}/#settings/system", wait_until="networkidle")
                p1.wait_for_selector(".sys-update__versions", timeout=8000)
                check("desktop 1280: no alert when signature verification is on",
                      p1.locator(".sys-update__insecure").count() == 0)
                c1.close()

                # 1b. The signature-OFF alert at phone width in dark mode: the
                # repo standard is to LOOK at mobile and dark, not only assert.
                c1b, p1b = open_ctx(browser, cookie=owner_cookie, ua=desktop_ua,
                                    viewport={"width": 375, "height": 812}, dark=True)

                def _unsigned(route):
                    payload = route.fetch().json()
                    payload["require_signed_tags"] = False
                    route.fulfill(status=200, json=payload)

                c1b.route("**/api/system/updates", _unsigned)
                p1b.goto(f"{base}/#settings/system", wait_until="networkidle")
                p1b.wait_for_selector(".sys-update__versions", timeout=8000)
                w = p1b.locator(".sys-update__insecure")
                box = w.bounding_box() if w.count() else None
                innead = w.evaluate(
                    "e => { const cs = getComputedStyle(e);"
                    " const st = getComputedStyle(e.querySelector('strong'));"
                    " return {bg: cs.backgroundColor, border: cs.borderLeftColor,"
                    "  strong: st.color, w: e.getBoundingClientRect().width}; }"
                ) if w.count() else {}
                check("mobile 375 dark: signature-OFF alert renders with danger colours",
                      w.count() == 1 and box is not None and box["height"] > 24
                      and innead.get("w", 0) > 200 and innead.get("bg") not in ("", "rgba(0, 0, 0, 0)")
                      and innead.get("strong", "").startswith("rgb"),
                      f"count={w.count()} box={box} styles={innead}")
                p1b.screenshot(path=str(SHOTS / "02c-mobile-settings-system-unsigned-dark.png"))
                c1b.close()

                # 2. Non-owner on Desktop & Android browser: NO server glyph, NO Settings -> System
                c2, p2 = open_ctx(browser, cookie=member_cookie, ua=desktop_ua, viewport={"width": 1280, "height": 820})
                wrap_hidden = p2.evaluate("() => { const w = document.querySelector('.header__updates'); return !w || w.hidden || w.getBoundingClientRect().width === 0; }")
                check("non-owner desktop (no-update state): zero update glyphs & zero reserved space", wrap_hidden)
                p2.goto(f"{base}/#settings/system", wait_until="networkidle")
                p2.wait_for_timeout(300)
                check("non-owner cannot see Settings -> System panel",
                      p2.locator(".settings-system").count() == 0)
                c2.close()

                # 3. Owner + Native Android BEHIND on Portrait Phone (375x812, light + dark):
                # Both server & app glyphs coexist; full native modal install lifecycle!
                bridge_init = """
                window.__installCalls = [];
                window.TroubadourApp = {
                  installedVersionCode: () => 150,
                  installedVersionName: () => '1.0.0',
                  installedWebBuild: () => 'build-apk-150',
                  installedSigner: () => 'aabbccdd11223344',
                  canInstallUpdates: () => true,
                  updateState: () => JSON.stringify(window.__bridgeState || {status: 'idle'}),
                  installUpdate: (url, sha, signer, code) => {
                    window.__installCalls.push({url, sha, signer, code});
                    return true;
                  },
                };
                """
                c3, p3 = open_ctx(browser, cookie=owner_cookie, ua=native_ua_behind,
                                  viewport={"width": 375, "height": 812}, dark=False, init_js=bridge_init)
                check("native Android behind + owner: both server and app glyphs visible",
                      p3.locator('.header__update-btn[data-update-kind="server"]').is_visible()
                      and p3.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                check_layout(p3, "portrait-phone-375-both-glyphs-light")
                p3.screenshot(path=str(SHOTS / "03-portrait-phone-both-glyphs-light.png"))

                # Open native modal, verify mockup copy, click Close -> badge RETAINED
                p3.locator('.header__update-btn[data-update-kind="app"]').click()
                p3.wait_for_selector(".update-modal", timeout=4000)
                modal_txt = p3.locator(".update-modal").inner_text()
                check("native modal matches approved title/copy/actions",
                      "App update available" in modal_txt
                      and "A newer version is available from your server." in modal_txt
                      and "Install" in modal_txt and "Close" in modal_txt, modal_txt)
                p3.screenshot(path=str(SHOTS / "04-portrait-phone-native-modal-light.png"))
                p3.locator(".update-modal button:has-text('Close')").click()
                p3.wait_for_timeout(200)
                check("native Close retains navbar badge",
                      p3.locator('.header__update-btn[data-update-kind="app"]').is_visible())

                # Reopen modal, tap Install -> drives native download progress, permission denied, signature mismatch, cancel, retry!
                p3.locator('.header__update-btn[data-update-kind="app"]').click()
                p3.wait_for_selector(".update-modal", timeout=4000)
                p3.locator(".update-modal button:has-text('Install')").click()
                calls = p3.evaluate("() => window.__installCalls")
                check("native Install invokes TroubadourApp.installUpdate with url/sha256/signer/versionCode",
                      len(calls) == 1 and calls[0]["url"] == "/android/troubadour.apk"
                      and calls[0]["sha"] == apk_sha and calls[0]["signer"] == "aabbccdd11223344"
                      and calls[0]["code"] == 200, str(calls))

                # Drive live progress -> verifying -> permission_required -> permission_denied
                p3.evaluate("() => window.__troubadourAppUpdateState({status:'downloading', message:'Downloading update… 62%', percent:62})")
                p3.wait_for_timeout(150)
                check("native modal shows download progress bar",
                      p3.locator(".update-modal__bar").is_visible()
                      and "62%" in p3.locator(".update-modal__status-text").inner_text())
                p3.screenshot(path=str(SHOTS / "05-portrait-phone-native-downloading.png"))

                # Dismissing modal during download MUST stay closed on subsequent progress ticks,
                # while keeping the navbar badge live and reopenable on click!
                p3.locator(".update-modal button:has-text('Close')").click()
                p3.wait_for_timeout(150)
                p3.evaluate("() => window.__troubadourAppUpdateState({status:'downloading', message:'Downloading update… 78%', percent:78})")
                p3.wait_for_timeout(150)
                check("native modal stays closed on progress callbacks after explicit Close",
                      p3.locator(".update-modal").count() == 0
                      and p3.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                p3.locator('.header__update-btn[data-update-kind="app"]').click()
                p3.wait_for_selector(".update-modal", timeout=4000)

                p3.evaluate("() => window.__troubadourAppUpdateState({status:'permission_denied', message:'Install permission was not granted.', percent:-1, retryable:true})")
                p3.wait_for_timeout(150)
                check("permission denied shows retryable feedback and retains badge",
                      "Retry install" in p3.locator(".update-modal").inner_text()
                      and p3.locator('.header__update-btn[data-update-kind="app"]').is_visible())

                p3.evaluate("() => window.__troubadourAppUpdateState({status:'signature_mismatch', message:'APK signing certificate does not match.', percent:-1, retryable:true})")
                p3.wait_for_timeout(150)
                check("signature mismatch shows error feedback and retains badge",
                      "signing certificate" in p3.locator(".update-modal__status-text").inner_text()
                      and p3.locator('.header__update-btn[data-update-kind="app"]').is_visible())

                p3.evaluate("() => window.__troubadourAppUpdateState({status:'cancelled', message:'Installation was cancelled.', percent:-1, retryable:true})")
                p3.wait_for_timeout(150)
                check("installer cancellation shows retryable feedback and retains badge",
                      "cancelled" in p3.locator(".update-modal__status-text").inner_text().lower()
                      and p3.locator(".update-modal button:has-text('Retry install')").is_enabled()
                      and p3.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                c3.close()

                # 4. Native Android CURRENT (same version_code=200 even though live server web_build differs!): NO app glyph!
                c4, p4 = open_ctx(browser, cookie=member_cookie, ua=native_ua_current,
                                  viewport={"width": 375, "height": 812})
                check("native Android current APK (live web_build differs): NO app update glyph",
                      not p4.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                c4.close()

                # 5. Native Android FOREIGN SIGNER: NO app update glyph!
                c5, p5 = open_ctx(browser, cookie=member_cookie, ua=native_ua_foreign,
                                  viewport={"width": 375, "height": 812})
                check("native Android foreign signer: NO app update glyph",
                      not p5.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                c5.close()

                # 6. Landscape Phone (667x375, max-height <= 520px, dark mode) + owner + native behind
                c6, p6 = open_ctx(browser, cookie=owner_cookie, ua=native_ua_behind,
                                  viewport={"width": 667, "height": 375}, dark=True, init_js=bridge_init)
                check_layout(p6, "landscape-phone-667x375-dark")
                p6.screenshot(path=str(SHOTS / "06-landscape-phone-both-glyphs-dark.png"))
                c6.close()

                # 7. Tablet (820x1024, dark mode) + owner + Android browser promo modal (Download / Dismiss / Never show again + reset)
                c7, p7 = open_ctx(browser, cookie=owner_cookie, ua=android_browser_ua,
                                  viewport={"width": 820, "height": 1024}, dark=True)
                check("Android mobile browser + owner: both server and promo glyphs visible",
                      p7.locator('.header__update-btn[data-update-kind="server"]').is_visible()
                      and p7.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                check_layout(p7, "tablet-820x1024-dark")
                p7.screenshot(path=str(SHOTS / "07-tablet-android-browser-dark.png"))

                # Open browser promo modal -> Dismiss suppresses for session only, server glyph untouched
                p7.locator('.header__update-btn[data-update-kind="app"]').click()
                p7.wait_for_selector(".update-modal", timeout=4000)
                bm_txt = p7.locator(".update-modal").inner_text()
                check("browser modal shows Download / Dismiss / Never show again",
                      "Get the Android app" in bm_txt and "Download" in bm_txt
                      and "Dismiss" in bm_txt and "Never show again" in bm_txt, bm_txt)
                p7.screenshot(path=str(SHOTS / "08-tablet-browser-promo-modal-dark.png"))
                p7.locator(".update-modal button:has-text('Dismiss')").click()
                p7.wait_for_timeout(200)
                check("browser Dismiss hides promo for current session while keeping server glyph",
                      not p7.locator('.header__update-btn[data-update-kind="app"]').is_visible()
                      and p7.locator('.header__update-btn[data-update-kind="server"]').is_visible())

                # New tab (fresh sessionStorage) -> promo returns; tap Never show again -> persists across reload!
                p7b = c7.new_page()
                p7b.goto(base, wait_until="networkidle")
                p7b.wait_for_timeout(400)
                check("browser promo reappears in new session after session Dismiss",
                      p7b.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                p7b.locator('.header__update-btn[data-update-kind="app"]').click()
                p7b.wait_for_selector(".update-modal", timeout=4000)
                p7b.locator(".update-modal button:has-text('Never show again')").click()
                p7b.wait_for_timeout(200)
                p7b.reload(wait_until="networkidle")
                p7b.wait_for_timeout(400)
                check("Never show again persists across reload",
                      not p7b.locator('.header__update-btn[data-update-kind="app"]').is_visible())

                # Reset in Settings -> Android app restores promo glyph!
                p7b.goto(f"{base}/#settings", wait_until="networkidle")
                p7b.wait_for_selector("button:has-text('Show mobile app prompt again')", timeout=6000)
                p7b.locator("button:has-text('Show mobile app prompt again')").click()
                p7b.wait_for_timeout(400)
                check("Settings reset button restores Android browser promo glyph",
                      p7b.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                c7.close()

                # 8. Unsupported mobile platform (iOS Safari): NO Android promo glyph!
                c8, p8 = open_ctx(browser, cookie=member_cookie, ua=ios_ua, viewport={"width": 390, "height": 844})
                check("iOS Safari does not show Android promotion glyph",
                      not p8.locator('.header__update-btn[data-update-kind="app"]').is_visible())
                c8.close()
            finally:
                browser.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        gh_srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    test_unit_helpers()
    test_out_of_process_updater()
    test_android_native_contract()
    test_live_api_and_ui()
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
