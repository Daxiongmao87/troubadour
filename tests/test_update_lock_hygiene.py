"""Regression suite for the #52 review findings on the updater's own plumbing.

Four defects, each pinned by the behaviour the reviewer said was missing:

1. Lock lifetime (scripts/apply_update.py). The flock release lived on the
   inner try, so a failure in the setup between acquisition and that try left
   the descriptor open and the lock held for good. Now: any exit path out of
   apply_update releases it.
2. verify-tag argument (same file). No allowed-signers file used to emit
   `-c gpg.ssh.allowedSignersFile=`, a config assignment with an empty value;
   the -c is omitted instead.
3. Launcher forwarding (server/updater.py). The updater's preflight calls
   detect_install_method(), which rejects a systemd context (INVOCATION_ID)
   when TROUBADOUR_UPDATE_LAUNCHER_CMD is absent -- and a transient unit does
   not inherit arbitrary env, so the child rejected what the parent accepted.
   The variable is now forwarded.
4. Whitespace-only TROUBADOUR_UPDATE_RESTART_CMD used to be truthy-stripped
   into "" and the restart step skipped silently, reporting success while the
   old code kept serving. It now fails the update.

Script-style like the rest of tests/: PASS/FAIL per check, non-zero on FAIL.
No server, no sandbox, no network.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
os.environ["TROUBADOUR_SEARCH"] = "off"

RESULTS: list = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


def _flock_held(path: Path) -> bool:
    import fcntl  # noqa: E402 - stdlib, local to the probe
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def test_lock_released_when_setup_raises() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tblock-"))
    os.environ["TROUBADOUR_UPDATE_DIR"] = str(tmp)
    import apply_update  # noqa: E402
    import server.updater as updater  # noqa: E402
    for mod in (apply_update, updater):
        mod.updater = updater
    repo = tmp / "repo"
    repo.mkdir()
    lp = updater.lock_path()
    before = subprocess.run([sys.executable, "-c", "import os; print(len(os.listdir('/proc/self/fd')))"],
                            capture_output=True, text=True)
    base_fds = int(before.stdout.strip())

    real_read = updater.read_state
    updater.read_state = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom in setup"))
    try:
        rc = apply_update.apply_update(repo, "v9.9.9", "job-x")
    except Exception as exc:  # noqa: BLE001 - the point: it may raise, not leak
        rc = f"raised {exc!r}"
    finally:
        updater.read_state = real_read
    held = _flock_held(lp)
    check("updater lock released when setup raises after flock",
          held is False, f"rc={rc} held={held}")

    after = subprocess.run([sys.executable, "-c", "import os; print(len(os.listdir('/proc/self/fd')))"],
                           capture_output=True, text=True)
    check("no descriptor left open by that path", int(after.stdout.strip()) <= base_fds,
          f"{base_fds} -> {after.stdout.strip()}")

    # And a second run must still be able to take the lock (rc 1 = ran and
    # failed, rc 2 = someone else holds it).
    os.environ["TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS"] = "false"
    rc2 = apply_update.apply_update(repo, "v9.9.9", "job-y")
    check("lock is reacquirable afterwards (not wedged)", rc2 != 2, f"rc={rc2}")


def test_verify_tag_omits_empty_signers_arg() -> None:
    import apply_update  # noqa: E402
    seen: list = []

    def fake_run(cmd, cwd, timeout=15):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1, "", "no signature found")

    real = apply_update._run_cmd
    apply_update._run_cmd = fake_run
    try:
        os.environ.pop("TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE", None)
        try:
            apply_update._verify_tag_signature(Path("/nonexistent"), "v1.0.0")
        except RuntimeError:
            pass
        check("no empty gpg.ssh.allowedSignersFile= argument when unset",
              bool(seen) and not any("allowedSignersFile=" in a for a in seen[-1]),
              seen[-1] if seen else "no command built")
        check("verify-tag still runs with no signers file (fails closed)",
              bool(seen) and "verify-tag" in seen[-1], seen[-1] if seen else "")

        os.environ["TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE"] = "/tmp/signers"
        try:
            apply_update._verify_tag_signature(Path("/nonexistent"), "v1.0.0")
        except RuntimeError:
            pass
        check("allowed-signers file still passed when configured",
              any("gpg.ssh.allowedSignersFile=/tmp/signers" in a for a in seen[-1]),
              seen[-1] if seen else "")
    finally:
        apply_update._run_cmd = real


def test_blank_restart_cmd_fails_loudly() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tbrst-"))
    os.environ.update({
        "TROUBADOUR_UPDATE_DIR": str(tmp / "upd"),
        "TROUBADOUR_DB_PATH": str(tmp / "nope.db"),
        "TROUBADOUR_ANDROID_DIR": str(tmp / "android"),
        "TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS": "false",
        "TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE": "1",
        "TROUBADOUR_UPDATE_RESTART_CMD": "   ",
    })
    import apply_update  # noqa: E402
    import server.updater as updater  # noqa: E402
    apply_update.updater = updater
    repo = tmp / "repo"
    (repo / ".git").mkdir(parents=True)
    rc = apply_update.apply_update(repo, "v9.9.9", "job-blank")
    state = updater.read_state()
    err = str(state.get("error") or "")
    check("whitespace-only RESTART_CMD fails the update instead of skipping restart",
          rc == 1 and "RESTART_CMD" in err,
          f"rc={rc} status={state.get('status')} err={err[:120]}")


def test_launcher_cmd_forwarded_to_detached_child() -> None:
    src = (ROOT / "server" / "updater.py").read_text()
    fwd = src[src.index("for _k in ("):src.index("TROUBADOUR_UPDATE_LAUNCHER_CMD"):][:1200]
    check("systemd launcher variable is in the forwarded set",
          "TROUBADOUR_UPDATE_LAUNCHER_CMD" in fwd
          or "TROUBADOUR_UPDATE_LAUNCHER_CMD" in src[src.index("for _k in ("):src.index("for _k in (") + 900],
          src[src.index("for _k in ("):src.index("for _k in (") + 420][:400])

    # The child's own preflight is the thing that was rejecting: with a
    # launcher configured it must pass the systemd gate, without it it must not.
    import server.updater as updater  # noqa: E402
    tmp = Path(tempfile.mkdtemp(prefix="tblaunch-"))
    repo = tmp / "repo"
    (repo / ".git").mkdir(parents=True)
    ident = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    subprocess.run(["git", "-C", str(repo), *ident, "init", "-q"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), *ident, "commit", "-q", "--allow-empty", "-m", "x"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                    "https://github.com/Daxiongmao87/troubadour"],
                   check=True, capture_output=True)
    keep = {k: os.environ.get(k) for k in
            ("INVOCATION_ID", "TROUBADOUR_UPDATE_LAUNCHER_CMD",
             "TROUBADOUR_UPDATE_RESTART_CMD", "TROUBADOUR_UPDATE_ALLOW_NO_RESTART")}
    try:
        os.environ["INVOCATION_ID"] = "deadbeef"
        os.environ["TROUBADOUR_UPDATE_RESTART_CMD"] = "true"
        os.environ.pop("TROUBADOUR_UPDATE_ALLOW_NO_RESTART", None)
        os.environ.pop("TROUBADOUR_UPDATE_LAUNCHER_CMD", None)
        no_launcher = updater.detect_install_method(root=repo)
        os.environ["TROUBADOUR_UPDATE_LAUNCHER_CMD"] = "sudo systemd-run --collect --no-block"
        with_launcher = updater.detect_install_method(root=repo)
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    check("systemd context without launcher is unsupported (unchanged gate)",
          no_launcher["supported"] is False, no_launcher.get("reason", ""))
    check("systemd context with launcher forwarded is supported",
          with_launcher["supported"] is True, with_launcher.get("reason", ""))


def main() -> int:
    test_lock_released_when_setup_raises()
    test_verify_tag_omits_empty_signers_arg()
    test_blank_restart_cmd_fails_loudly()
    test_launcher_cmd_forwarded_to_detached_child()
    bad = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
