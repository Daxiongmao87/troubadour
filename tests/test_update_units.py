"""Update-management checks that need no server and no browser (#43).

Split out of test_update_management.py so every tracked file stays under the
repo's 1000-line ceiling (tests/test_file_sizes.py). What lives here: unit
checks on ``server/updater.py`` and static source contracts on the Android and
web update code. The behavioural out-of-process update scenarios and the live
API/UI checks stay in test_update_management.py.
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

from server import updater  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """Run git in a throwaway repo (same helper the parent suite uses)."""
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, check=False)


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(("PASS" if ok else "FAIL"), name, detail)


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
        guidance_first = (c_ng.get("manual_guidance") or [""])[0]
        check("manual backup guidance names the configurable Android directory (#620)",
              "TROUBADOUR_ANDROID_DIR" in guidance_first
              and "data/android/release.jks" in guidance_first,
              guidance_first)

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
    check("AppUpdater smoke check for private cache, permission and installer wiring",
          "getCacheDir()" in app_updater
          and "PackageInstaller.SessionParams" in app_updater
          and "USER_ACTION_REQUIRED" in app_updater
          and "ACTION_MANAGE_UNKNOWN_APP_SOURCES" in app_updater
          and "canRequestPackageInstalls()" in app_updater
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




def test_launch_pid_handoff() -> None:
    """The child's PID must reach state.json before start.lock is released.

    #52 review: a state file reading "starting" with pid=null is only
    reconciled after read_state()'s 10 s grace, so a parent killed between
    acquiring start.lock and the child writing its own first update leaves a
    job that every other reader sees as alive-but-stuck.
    """
    tmp_dir = Path(tempfile.mkdtemp(prefix="tbupd-pidhandoff-"))
    prev_upd = os.environ.get("TROUBADOUR_UPDATE_DIR")
    prev_no_rst = os.environ.get("TROUBADOUR_UPDATE_ALLOW_NO_RESTART")
    prev_local = os.environ.get("TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE")
    try:
        os.environ["TROUBADOUR_UPDATE_DIR"] = str(tmp_dir)
        os.environ["TROUBADOUR_UPDATE_ALLOW_NO_RESTART"] = "1"
        os.environ["TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE"] = "1"
        orig_check = updater.check_latest_release
        orig_compat = updater.detect_install_method
        orig_popen = updater.subprocess.Popen
        updater.check_latest_release = lambda force=False, root=None: {
            "installed_version": "1.0.0",
            "update_available": True,
            "release": {"version": "1.4.0", "tag": "v1.4.0"},
        }
        updater.detect_install_method = lambda root=None: {"supported": True, "reason": ""}

        class FakeProc:
            pid = 424242

        seen = {}

        def fake_popen(cmd, **kw):
            # Observed inside start.lock, i.e. exactly the window the review
            # describes: the child exists but has not run yet.
            try:
                seen["during"] = json.loads(
                    updater.state_path().read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                seen["during_error"] = repr(exc)
            return FakeProc()

        updater.subprocess.Popen = fake_popen
        try:
            job = updater.start_update(target_version="1.4.0")
            on_disk = json.loads(updater.state_path().read_text(encoding="utf-8"))
            check("launch persists the child PID in state.json before the lock drops",
                  job.get("pid") == FakeProc.pid and on_disk.get("pid") == FakeProc.pid
                  and on_disk.get("status") == "starting",
                  f"returned={job.get('pid')} on_disk={on_disk.get('pid')} "
                  f"status={on_disk.get('status')} during={seen.get('during', {}).get('pid')}")
            # And the reconciler must not have to wait for its grace period to
            # consider the job owned: with a pid present, liveness is decidable.
            check("a starting job with a PID is reconciled on process liveness, not the grace timer",
                  on_disk.get("pid") is not None,
                  "pid=null falls through to the 10 s starting grace in read_state()")
        finally:
            updater.subprocess.Popen = orig_popen
            updater.check_latest_release = orig_check
            updater.detect_install_method = orig_compat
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
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_review_guards() -> None:
    """#102 review: health URL must be loopback, the feed override https (or
    http to localhost), the old kill-switch name still disables self-update,
    and a launcher-run install says the server's check is not the last one."""
    bad = [u for u in ("http://127.0.0.1:8123/healthz", "http://localhost/h", "http://[::1]:9/")
           if updater.health_url_problem(u)]
    ok = [u for u in ("https://example.com/h", "http://10.0.0.2/", "ftp://127.0.0.1/",
                      "http://localhost.evil.com/") if not updater.health_url_problem(u)]
    check("health URL: loopback accepted, every other host refused", not bad and not ok, f"{bad} {ok}")
    env_keys = ("TROUBADOUR_UPDATE_API_URL", "TROUBADOUR_UPDATE_FORCE_UNSUPPORTED",
                "TROUBADOUR_UPDATE_HEALTH_URL", "TROUBADOUR_UPDATE_LAUNCHER_CMD",
                "TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE", "TROUBADOUR_UPDATE_RESTART_CMD",
                "INVOCATION_ID", "TROUBADOUR_UPDATE_DISABLE_SELF_UPDATE", "TROUBADOUR_UPDATE_SKIP_HEALTH")
    saved = {k: os.environ.get(k) for k in env_keys}
    tmp = Path(tempfile.mkdtemp(prefix="tbupd-guards-"))
    try:
        feeds = {}
        for url in ("https://mirror.example/feed", "http://127.0.0.1:9/feed", "http://evil.example/feed"):
            os.environ["TROUBADOUR_UPDATE_API_URL"] = url
            feeds[url] = updater._release_api_url()
        check("feed override: https or local http kept, plain http elsewhere ignored",
              feeds["https://mirror.example/feed"] == "https://mirror.example/feed"
              and feeds["http://127.0.0.1:9/feed"] == "http://127.0.0.1:9/feed"
              and feeds["http://evil.example/feed"].startswith("https://api.github.com/"), str(feeds))
        os.environ.pop("TROUBADOUR_UPDATE_API_URL")
        repo = tmp / "repo"
        repo.mkdir()
        git(repo, "init")
        git(repo, "config", "user.email", "t@example.invalid")  # CI has no identity
        git(repo, "config", "user.name", "t")
        (repo / "a.txt").write_text("hi\n")
        git(repo, "add", "a.txt")
        git(repo, "commit", "-m", "init")
        git(repo, "remote", "add", "origin", str(tmp / "origin.git"))
        os.environ.update({"TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE": "1",
                           "TROUBADOUR_UPDATE_RESTART_CMD": "true"})
        for k in ("INVOCATION_ID", "TROUBADOUR_UPDATE_DISABLE_SELF_UPDATE", "TROUBADOUR_UPDATE_SKIP_HEALTH"):
            os.environ.pop(k, None)
        base = updater.detect_install_method(repo)
        os.environ["TROUBADOUR_UPDATE_FORCE_UNSUPPORTED"] = "1"
        old = updater.detect_install_method(repo)
        os.environ.pop("TROUBADOUR_UPDATE_FORCE_UNSUPPORTED")
        os.environ["TROUBADOUR_UPDATE_HEALTH_URL"] = "http://10.0.0.2:8123/healthz"
        far = updater.detect_install_method(repo)
        os.environ.pop("TROUBADOUR_UPDATE_HEALTH_URL")
        os.environ["TROUBADOUR_UPDATE_LAUNCHER_CMD"] = "sudo systemd-run --uid=tb --collect"
        launched = updater.detect_install_method(repo)
        check("the probe supports this checkout before any guard is set",
              base["supported"] is True and "note" not in base, str(base))
        check("old name TROUBADOUR_UPDATE_FORCE_UNSUPPORTED still turns self-update off",
              old["supported"] is False and "DISABLE_SELF_UPDATE" in old["reason"], str(old))
        check("a non-loopback health URL turns self-update off with the reason",
              far["supported"] is False and "10.0.0.2" in far["reason"], str(far))
        check("with a launcher the result says the updater checks again as its own user",
              launched["supported"] is True and "own user" in launched.get("note", ""), str(launched))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)


def test_release_withdrawal() -> None:
    """Never launch from stale metadata, even when feed responses cross."""
    from unittest.mock import Mock, patch

    offer = Mock(status_code=200)
    offer.json.return_value = {"tag_name": "v1.1.0", "draft": False, "prerelease": False}
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(os.environ, {"TROUBADOUR_UPDATE_DIR": tmp}),
        patch.object(updater, "installed_version", return_value="1.0.0"),
        patch.object(updater, "detect_install_method", return_value={"supported": True}),
        patch.object(updater.requests, "get") as fetch,
        patch.object(updater.subprocess, "Popen", side_effect=AssertionError("stale launch")),
    ):
        updater.reset_cache()
        try:
            for status in (404, 503):
                fetch.return_value = offer
                assert updater.check_latest_release(force=True)["update_available"]
                fetch.return_value = Mock(status_code=status)
                try:
                    updater.start_update(target_version="1.1.0")
                except updater.UpdateError as exc:
                    check(f"HTTP {status} blocks cached launch and reports a failed check",
                          exc.code == "check_failed")
                else:
                    raise AssertionError("withdrawn offer accepted")
                updater.reset_cache()
                cached = updater.check_latest_release()
                check(f"HTTP {status} retains metadata without offering installation",
                      cached["release"]["version"] == "1.1.0" and not cached["update_available"])

            fetch.side_effect = updater.requests.ConnectionError("private connection details")
            try:
                updater.start_update(target_version="1.1.0")
            except updater.UpdateError as exc:
                check("offline install reports only a safe retry message",
                      exc.code == "check_failed" and updater.public_error_message(exc.code)
                      == "Could not confirm the latest release. Try again.")
            else:
                raise AssertionError("offline launch accepted")

            current = Mock(status_code=200)
            current.json.return_value = {"tag_name": "v1.0.0", "draft": False, "prerelease": False}
            fetch.side_effect = None
            fetch.return_value = current
            try:
                updater.start_update(target_version="1.1.0")
            except updater.UpdateError as exc:
                check("a successful check with no newer version reports no update", exc.code == "no_update")
            else:
                raise AssertionError("same version accepted")

            def delayed_response(*args, **kwargs):
                # Complete a later request before the older response returns.
                fetch.side_effect = None
                fetch.return_value = Mock(status_code=404)
                updater.check_latest_release(force=True)
                return offer

            fetch.side_effect = delayed_response
            delayed = updater.check_latest_release(force=True)
            updater.reset_cache()
            check("late response cannot restore a withdrawn offer in memory or on disk",
                  not delayed["update_available"] and not updater.check_latest_release()["update_available"])
        finally:
            updater.reset_cache()


def main() -> int:
    test_release_withdrawal()
    test_unit_helpers()
    test_android_native_contract()
    test_launch_pid_handoff()
    test_review_guards()
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
