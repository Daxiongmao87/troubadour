"""Canonical GitHub Releases checking, install compatibility, and durable updates (#43).

Owns:
- Stable SemVer comparison against installed ``pyproject.toml`` version.
- Cached canonical GitHub Releases API check with graceful network degradation.
- Install-method validation (git checkout vs unsupported installation) with safe
  manual upgrade guidance when automated updates cannot safely proceed.
- Consistent online SQLite backup (``sqlite3.Connection.backup``) and atomic
  restoration for rollback.
- Cross-process lock + durable JSON job state (``state.json``) with secret
  redaction and interrupted-job reconciliation on server boot.
- Launching the detached out-of-process updater (``scripts/apply_update.py``).
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
import uuid
from pathlib import Path

import requests

from . import config
from .write_fence import (
    WRITE_FENCE_MAX_MINUTES,
    pid_alive,
    write_fence_active,
    write_fence_path,
)

log = logging.getLogger("troubadour.updater")

REPO_ROOT = Path(__file__).resolve().parent.parent
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
_SECRET_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*)(?:bearer\s+)?\S+"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)\S+"),
    re.compile(r"(?i)\b((?:access|auth|refresh|api|session|github|gh)[_-]?token|token)(\s*[:=]\s*)\S{8,}"),
    re.compile(r"(?i)(password\s*[:=]\s*)\S+"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"),
)

_CACHE_LOCK = threading.Lock()
_START_LOCK = threading.Lock()
_release_cache: dict | None = None
_latest_check: object | None = None
_completed_check: object | None = None

_SAFE_ERROR_CODES = {
    "conflict": "An update is already in progress.",
    "unsupported": "Automated self-update is not supported for this installation; see manual guidance.",
    "check_failed": "Could not confirm the latest release. Try again.",
    "no_update": "No newer stable release is available to install.",
    "version_mismatch": "Requested version does not match the latest verified stable release.",
    "launch_failed": "Could not start the detached updater process.",
}


class UpdateError(RuntimeError):
    """Base error for rejected update requests with a static safe error code."""

    def __init__(self, message: str, *, code: str = "unsupported"):
        super().__init__(message)
        self.code = code if code in _SAFE_ERROR_CODES else "unsupported"


class UpdateConflictError(UpdateError):
    """Raised when another update job already holds the updater lock."""

    def __init__(self, message: str = "An update is already in progress."):
        super().__init__(message, code="conflict")


def public_error_message(code: str | None) -> str:
    """Return a static, non-exception-derived message for API error responses."""
    return _SAFE_ERROR_CODES.get(str(code or ""), "Update request could not be completed.")


def installed_version(root: Path | None = None) -> str:
    """Read the installed package version from ``pyproject.toml``."""
    base = Path(root) if root is not None else REPO_ROOT
    try:
        data = tomllib.loads((base / "pyproject.toml").read_text(encoding="utf-8"))
        return str((data.get("project") or {}).get("version") or "0.0.0").strip()
    except (OSError, ValueError):
        return "0.0.0"


def parse_semver(raw: str | None) -> tuple[int, int, int] | None:
    """Parse a strict stable X.Y.Z SemVer tag; reject prereleases/drafts/junk."""
    if not isinstance(raw, str):
        return None
    m = _SEMVER_RE.match(raw.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def is_newer_version(candidate: str | None, current: str | None) -> bool:
    """True iff ``candidate`` is a valid stable SemVer strictly greater than ``current``."""
    cand = parse_semver(candidate)
    cur = parse_semver(current)
    if cand is None or cur is None:
        return False
    return cand > cur


def redact_secrets(text: str) -> str:
    """Strip credentials, tokens, and secrets before persisting update logs."""
    out = str(text or "")
    for pat in _SECRET_PATTERNS:
        def _sub(m):
            if m.lastindex and m.lastindex >= 2:
                return f"{m.group(1)}{m.group(2)}[REDACTED]"
            if m.lastindex:
                return f"{m.group(1)}[REDACTED]"
            return "[REDACTED]"
        out = pat.sub(_sub, out)
    return out


def update_dir() -> Path:
    """Durable directory for updater lock, state, cache, and DB backups.

    Always absolute (#52 review): .env.example documents the default as the
    relative ./data/updates, and start_update() launches the detached updater
    with cwd=checkout. A relative path here would resolve against the server's
    working directory in the API and against the checkout in the child, so the
    two would use different state and lock files -- the API's job would go
    "interrupted" while the child kept updating, and a second update could be
    accepted without ever seeing the child's lock. Same reason the DB and
    Android dirs are resolved before being handed over.
    """
    raw = os.environ.get("TROUBADOUR_UPDATE_DIR", "").strip()
    if raw:
        d = Path(raw)
    else:
        d = Path(config.DB_PATH).resolve().parent / "updates"
    d = d.expanduser().resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d


def state_path() -> Path:
    return update_dir() / "state.json"


def lock_path() -> Path:
    return update_dir() / "updater.lock"


def start_lock_path() -> Path:
    return update_dir() / "start.lock"


def cache_path() -> Path:
    return update_dir() / "release_cache.json"


def is_lock_held() -> bool:
    """Non-blocking probe of whether an out-of-process updater holds the lock."""
    lp = lock_path()
    try:
        fd = os.open(str(lp), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def write_state(payload: dict) -> dict:
    """Atomically persist durable update job state with redacted logs."""
    clean = dict(payload)
    if "error" in clean and clean["error"]:
        clean["error"] = redact_secrets(str(clean["error"]))[:500]
    if "message" in clean and clean["message"]:
        clean["message"] = redact_secrets(str(clean["message"]))[:500]
    if isinstance(clean.get("logs"), list):
        clean["logs"] = [redact_secrets(str(ln))[:400] for ln in clean["logs"][-40:]]
    clean["updated_at"] = time.time()
    p = state_path()
    tmp = p.parent / f".{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(clean, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return clean


def read_state() -> dict:
    """Read durable job state, reconciling an interrupted job if its PID died."""
    p = state_path()
    if not p.is_file():
        return {"status": "idle", "phase": "idle", "progress": 0}
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "idle", "phase": "idle", "progress": 0}
    if not isinstance(st, dict):
        return {"status": "idle", "phase": "idle", "progress": 0}
    if st.get("status") in ("starting", "running", "rolling_back"):
        pid = st.get("pid")
        age = time.time() - float(st.get("started_at") or 0)
        starting_grace = st.get("status") == "starting" and pid is None and age < 10.0
        if not starting_grace and not is_lock_held() and not pid_alive(pid):
            st["status"] = "interrupted"
            st["phase"] = "interrupted"
            st["error"] = (
                "Previous update process stopped unexpectedly before completing. "
                "Verify server health and backup state before retrying."
            )
            st = write_state(st)
    return st


def reset_cache() -> None:
    """Clear in-memory release cache (tests)."""
    global _release_cache
    with _CACHE_LOCK:
        _release_cache = None


def _release_api_url() -> str:
    override = os.environ.get("TROUBADOUR_UPDATE_API_URL", "").strip()
    if override:
        # https anywhere, plain http only to this host (tests, a local mirror);
        # anything else falls back to the canonical feed (#102 review).
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(override)
            scheme = parts.scheme
        except ValueError:
            scheme = ""
        if scheme == "https" and parts.hostname:
            return override
        if scheme == "http" and health_url_problem(override) is None:
            return override
        log.warning("Ignoring TROUBADOUR_UPDATE_API_URL %r: it must be https, "
                       "or http to localhost.", override)
    repo = os.environ.get("TROUBADOUR_UPDATE_REPO", config.UPDATE_REPO).strip()
    return f"https://api.github.com/repos/{repo}/releases/latest"


def _parse_release_payload(data: dict | list) -> dict | None:
    """Validate canonical GitHub Release JSON: stable, non-draft, SemVer only."""
    if isinstance(data, list):
        best = None
        best_ver = None
        for item in data:
            parsed = _parse_release_payload(item)
            if parsed is None:
                continue
            pv = parse_semver(parsed["version"])
            if pv is not None and (best_ver is None or pv > best_ver):
                best_ver = pv
                best = parsed
        return best
    if not isinstance(data, dict):
        return None
    if data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "").strip()
    ver = parse_semver(tag)
    if ver is None:
        return None
    normalized = f"{ver[0]}.{ver[1]}.{ver[2]}"
    html_url = str(data.get("html_url") or "").strip()
    if html_url and not html_url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        html_url = ""
    return {
        "tag": tag,
        "version": normalized,
        "name": str(data.get("name") or f"Troubadour v{normalized}")[:120],
        "notes": str(data.get("body") or "")[:8000],
        "published_at": str(data.get("published_at") or ""),
        "url": html_url,
    }


def check_latest_release(*, force: bool = False, root: Path | None = None) -> dict:
    """Check canonical GitHub Releases for a newer stable release, with caching."""
    global _release_cache, _latest_check, _completed_check
    now = time.time()
    ttl = max(60, int(os.environ.get("TROUBADOUR_UPDATE_CHECK_TTL_S",
                                     str(config.UPDATE_CHECK_TTL_S))))
    cur_ver = installed_version(root)

    def for_installed_version(cached):
        out = dict(cached)
        out["installed_version"] = cur_ver
        rel = out.get("release")
        out["update_available"] = bool(
            not out.get("error") and rel and is_newer_version(rel.get("version"), cur_ver)
        )
        return out

    with _CACHE_LOCK:
        cached = _release_cache
        if cached is None and cache_path().is_file():
            try:
                cached = json.loads(cache_path().read_text(encoding="utf-8"))
                _release_cache = cached
            except (OSError, ValueError):
                cached = None
        if not force and cached and (now - float(cached.get("checked_at") or 0)) < ttl:
            return for_installed_version(cached)
        _latest_check = request = object()

    url = _release_api_url()
    rel = None
    err = ""
    try:
        resp = requests.get(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"Troubadour/{cur_ver}",
            },
            timeout=10,
            allow_redirects=True,
        )
        if resp.status_code == 200:
            rel = _parse_release_payload(resp.json())
            if rel is None:
                err = "Latest release is not a stable semantic version."
        elif resp.status_code == 404:
            err = "No published stable release found yet."
        else:
            err = f"Release check returned HTTP {resp.status_code}."
    except requests.RequestException:
        log.warning("release check request failed for %s", url)
        err = "Could not reach release server."
    except ValueError:
        err = "Release server returned invalid JSON."

    # On transient error, retain previously known release metadata if present
    if err and cached and cached.get("release") and rel is None:
        rel = cached.get("release")

    result = {
        "installed_version": cur_ver,
        "release": rel,
        "update_available": bool(not err and rel and is_newer_version(rel.get("version"), cur_ver)),
        "checked_at": now,
        "error": err or None,
    }
    with _CACHE_LOCK:
        # A newer check may have discovered a withdrawal while we waited.
        if request is not _latest_check:
            if _release_cache is not None and _completed_check is _latest_check:
                return for_installed_version(_release_cache)
            return dict(result, update_available=False, error="Newer release check pending.")
        _completed_check = request
        _release_cache = dict(result)
        try:
            tmp = cache_path().with_suffix(".json.tmp")
            tmp.write_text(json.dumps(result, indent=2), encoding="utf-8")
            os.replace(tmp, cache_path())
        except OSError:
            pass
    return result


def _origin_matches_repo(remote_url: str, repo: str) -> bool:
    """True when ``remote_url`` points to canonical GitHub ``owner/repo``."""
    raw = str(remote_url or "").strip().rstrip("/")
    if raw.endswith(".git"):
        raw = raw[:-4]
    target = str(repo or "").strip().strip("/").lower()
    if not target or "/" not in target:
        return False
    accepted = {
        f"https://github.com/{target}",
        f"http://github.com/{target}",
        f"git@github.com:{target}",
        f"ssh://git@github.com/{target}",
    }
    return raw.lower() in accepted


def health_url_problem(url: str) -> str | None:
    """Why the post-restart health URL is unacceptable, or None (#102 review).

    The updater polls it after every restart, so only this host may answer:
    http(s) to localhost, 127.0.0.0/8 or ::1."""
    import ipaddress
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
    except ValueError:
        return f"TROUBADOUR_UPDATE_HEALTH_URL is not a valid URL: {url!r}."
    if parts.scheme not in ("http", "https") or not host:
        return f"TROUBADOUR_UPDATE_HEALTH_URL must be an http(s) URL: {url!r}."
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host.lower() == "localhost"
    if not loopback:
        return ("TROUBADOUR_UPDATE_HEALTH_URL must point at this host (localhost, "
                f"127.0.0.1 or ::1); {host!r} is refused.")
    return None


def detect_install_method(root: Path | None = None) -> dict:
    """Validate whether this installation supports automated self-update."""
    base = (Path(root) if root is not None else REPO_ROOT).resolve()
    manual = [
        "Back up your database (TROUBADOUR_DB_PATH) and the Android signing key in your Android directory (TROUBADOUR_ANDROID_DIR, default data/android/release.jks).",
        "Pull or download the new verified release tag from GitHub Releases.",
        "Update Python dependencies (pip install -r requirements.txt) and restart the Troubadour service.",
        "If you distribute the Android app, rebuild it with scripts/build_android.sh.",
    ]
    if os.environ.get("TROUBADOUR_UPDATE_FORCE_UNSUPPORTED", "").strip():
        # The kill switch's name before #102 (#102 review): an operator who set
        # it must not get an Update button back silently after the rename.
        log.warning("TROUBADOUR_UPDATE_FORCE_UNSUPPORTED was renamed to "
                       "TROUBADOUR_UPDATE_DISABLE_SELF_UPDATE; self-update stays off.")
        return {
            "method": "unsupported",
            "supported": False,
            "reason": ("Automated self-update is disabled: TROUBADOUR_UPDATE_FORCE_UNSUPPORTED "
                       "is set. That name was replaced by TROUBADOUR_UPDATE_DISABLE_SELF_UPDATE; "
                       "set the new one (or unset both to allow updates)."),
            "manual_guidance": manual,
        }
    if os.environ.get("TROUBADOUR_UPDATE_DISABLE_SELF_UPDATE", "").lower() in ("1", "true", "yes"):
        return {
            "method": "unsupported",
            "supported": False,
            "reason": "Automated self-update is disabled for this deployment mode.",
            "manual_guidance": manual,
        }
    if not (base / ".git").exists():
        return {
            "method": "unsupported",
            "supported": False,
            "reason": "This installation is not a git checkout (for example, a container image or unpacked tarball).",
            "manual_guidance": manual,
        }
    if not shutil.which("git"):
        return {
            "method": "unsupported",
            "supported": False,
            "reason": "The git executable is not available on this host.",
            "manual_guidance": manual,
        }
    if not os.access(str(base), os.W_OK):
        return {
            "method": "unsupported",
            "supported": False,
            "reason": "The installation directory is read-only for the server process.",
            "manual_guidance": manual,
        }
    try:
        st = subprocess.run(
            ["git", "-C", str(base), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, timeout=10,
        )
        if st.returncode != 0:
            return {
                "method": "unsupported",
                "supported": False,
                "reason": "Git repository state could not be verified.",
                "manual_guidance": manual,
            }
        dirty = [ln for ln in st.stdout.splitlines() if ln.strip()]
        if dirty and os.environ.get("TROUBADOUR_UPDATE_ALLOW_DIRTY", "").lower() not in ("1", "true"):
            return {
                "method": "git",
                "supported": False,
                "reason": "Tracked files have uncommitted changes in the installation checkout; resolve them before updating.",
                "manual_guidance": manual,
            }
        rem = subprocess.run(
            ["git", "-C", str(base), "remote", "get-url", "origin"],
            capture_output=True, text=True, timeout=10,
        )
        if rem.returncode != 0 or not rem.stdout.strip():
            return {
                "method": "unsupported",
                "supported": False,
                "reason": "No canonical git origin remote is configured.",
                "manual_guidance": manual,
            }
        allow_local = os.environ.get("TROUBADOUR_UPDATE_ALLOW_LOCAL_REMOTE", "").lower() in ("1", "true", "yes")
        configured_repo = os.environ.get("TROUBADOUR_UPDATE_REPO", config.UPDATE_REPO).strip()
        if not allow_local and not _origin_matches_repo(rem.stdout.strip(), configured_repo):
            return {
                "method": "unsupported",
                "supported": False,
                "reason": (
                    f"Git origin remote does not match configured release repository "
                    f"({configured_repo}); refusing to fetch tags from an unverified remote."
                ),
                "manual_guidance": manual,
            }
    except (OSError, subprocess.SubprocessError):
        return {
            "method": "unsupported",
            "supported": False,
            "reason": "Could not inspect git installation state.",
            "manual_guidance": manual,
        }
    restart_cmd = os.environ.get("TROUBADOUR_UPDATE_RESTART_CMD", "").strip()
    allow_no_restart = os.environ.get("TROUBADOUR_UPDATE_ALLOW_NO_RESTART", "").lower() in ("1", "true", "yes")
    if not restart_cmd and not allow_no_restart:
        return {
            "method": "git",
            "supported": False,
            "reason": (
                "TROUBADOUR_UPDATE_RESTART_CMD is not configured. Configure an explicit "
                "service restart command (executable + literal arguments, shell=False) "
                "so updates restart into the new code cleanly, or update manually."
            ),
            "manual_guidance": [
                "Optional: set TROUBADOUR_UPDATE_RESTART_CMD (e.g. 'sudo systemctl restart troubadour.service') to enable in-app automated updates.",
                *manual,
            ],
        }
    launcher_cmd = os.environ.get("TROUBADOUR_UPDATE_LAUNCHER_CMD", "").strip()
    if os.environ.get("INVOCATION_ID") and not launcher_cmd and not allow_no_restart:
        return {
            "method": "git",
            "supported": False,
            "reason": (
                "Running inside a systemd service (KillMode=control-group) without "
                "TROUBADOUR_UPDATE_LAUNCHER_CMD. Configure an unprivileged external scope "
                "launcher (for example 'sudo systemd-run --uid=<service-user> --collect --no-block') "
                "so restarting the service does not terminate the updater mid-rollback."
            ),
            "manual_guidance": [
                "Set TROUBADOUR_UPDATE_LAUNCHER_CMD (e.g. 'sudo systemd-run --uid=<service-user> --collect --no-block') so the updater runs as the unprivileged service user in an independent transient unit.",
                *manual,
            ],
        }
    health = os.environ.get("TROUBADOUR_UPDATE_HEALTH_URL", "").strip()
    problem = health_url_problem(health) if health else None
    if problem:
        return {"method": "unsupported", "supported": False, "reason": problem,
                "manual_guidance": manual}
    result = {
        "method": "git",
        "supported": True,
        "reason": "Git checkout with verified canonical origin remote and restart configuration.",
        "manual_guidance": manual,
    }
    if os.environ.get("TROUBADOUR_UPDATE_LAUNCHER_CMD", "").strip():
        # The checks above ran as the server's user; a launcher such as
        # systemd-run --uid runs the updater as another (#102 review).
        result["note"] = ("Checked as the server's user. The updater runs through "
                          "TROUBADOUR_UPDATE_LAUNCHER_CMD and checks again as its own "
                          "user before it changes anything.")
    return result


def backup_database(db_path: Path, dest_path: Path) -> Path:
    """Create a consistent online WAL-safe SQLite backup using sqlite3.backup()."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest_path.with_suffix(".db.tmp")
    if tmp_dest.exists():
        tmp_dest.unlink()
    # Create owner-only BEFORE anything is written (#52 review): with the usual
    # 022 umask sqlite3.connect() creates the file 0644, so the whole database --
    # plaintext API keys, password hashes -- is readable by other local users for
    # the duration of the copy, and a chmod afterwards cannot undo a descriptor
    # already opened for read, nor clean up an interrupted 0644 temp file.
    fd = os.open(str(tmp_dest), os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
    os.close(fd)
    src = sqlite3.connect(str(db_path), timeout=30.0)
    dst = sqlite3.connect(str(tmp_dest))
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()
    os.chmod(tmp_dest, 0o600)
    os.replace(tmp_dest, dest_path)
    return dest_path


def db_data_version(conn: sqlite3.Connection) -> int | None:
    """SQLite's ``data_version`` counter, read on an ALREADY-OPEN connection.

    The CALLER must hold one connection open across the window it wants to
    observe. Measured here on 2026-12-04, because the obvious shape is useless:
    with a fresh connection per read the counter does not move even when another
    process committed in between (fresh connections reported ``2 -> 2`` across a
    real commit, while one held-open connection reported ``2 -> 3``, in WAL and
    rollback-journal modes alike). A path argument would also silently create a
    junk database file, which is why this takes a connection and nothing else.

    ``None`` means unknown - a read failure - and callers must never read it as
    "nothing changed".

    Known blind spot, stated rather than hidden: migrations that leave writes
    uncommitted on another connection can be attributed to the server's own
    activity, so this can over-report, never under-report, and it only ever ADDS
    a data-loss warning plus an archived copy. Full quiesce of writers is the
    larger design change this deliberately stops short of.
    """
    try:
        row = conn.execute("PRAGMA data_version").fetchone()
    except sqlite3.Error:
        return None
    return int(row[0]) if row and row[0] is not None else None


def restore_database(backup_path: Path, db_path: Path,
                     conn: sqlite3.Connection | None = None,
                     wait_s: float = 30.0) -> None:
    """Restore a consistent SQLite backup INTO the live database file.

    The server keeps its own connections open while a rollback runs, so the
    file must not be swapped underneath it (#102 review). Replacing it with
    ``os.replace`` and deleting the WAL left those connections on the old,
    unlinked inode: measured here, a write the server committed after such a
    swap was acknowledged and then absent from the restored database. SQLite's
    backup API writes the snapshot through the live file's own locks instead,
    so open connections read the restored pages on their next transaction and
    any later write lands in the restored database, not in a ghost file.

    ``conn`` is an already-open connection to ``db_path`` to use as the
    destination; a dedicated one is opened when it is None, which is what the
    updater does. The copy waits up to ``wait_s`` seconds in total for the
    server's locks. Python's backup has no deadline of its own: measured here,
    it kept waiting while another connection held a write lock, so the wait is
    bounded through the progress callback and a timeout raises UpdateError
    naming the backup to restore by hand.
    """
    if not backup_path.is_file():
        raise UpdateError(f"backup file missing: {backup_path}")
    if not db_path.is_file():
        # Nothing live to protect: place the snapshot as the database file.
        tmp_restore = db_path.with_suffix(".db.restore")
        shutil.copy2(str(backup_path), str(tmp_restore))
        os.chmod(tmp_restore, 0o600)
        os.replace(tmp_restore, db_path)
        return
    own = conn is None
    # A short busy wait per step, so the deadline below is what bounds it.
    dst = sqlite3.connect(str(db_path), timeout=1.0) if own else conn
    src = sqlite3.connect(backup_path.resolve().as_uri() + "?mode=ro", uri=True,
                          timeout=30.0)
    deadline = time.monotonic() + wait_s

    def _bounded(_status: int, _remaining: int, _total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError(f"database still locked after {wait_s:.0f}s")

    try:
        src.backup(dst, sleep=0.25, progress=_bounded)
    except (TimeoutError, sqlite3.OperationalError) as exc:
        raise UpdateError(
            f"could not restore the database from {backup_path}: {exc}. The code "
            "was rolled back but the database was not; stop the server and copy "
            f"that file over {db_path} (and delete its -wal and -shm files) before "
            "starting it again.") from exc
    finally:
        src.close()
        if own:
            dst.close()


def require_signed_tags() -> bool:
    """Whether release tags must carry a trusted signature before an update runs.

    Mirrors ``scripts/apply_update._require_signed_tags`` - the child process that
    actually enforces it - and fails CLOSED the same way: only an explicit
    ``0/false/no/off`` disables it. Kept here because the owner UI must show the
    SAME answer the updater will act on; a second divergent default would let the
    screen claim safety the code does not provide.
    """
    return os.environ.get("TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS", "true").strip().lower() \
        not in ("0", "false", "no", "off")


def _fence_with_path() -> dict | None:
    """The live write fence, with its file path when corrupt (#110 r5).

    The corrupt record is synthetic (``job_id: "unknown"``, ``fenced_at``
    = the file's mtime), so without the path the Settings screen could
    not tell the owner which file to remove. A healthy fence needs no
    path: its job releases it.
    """
    fence = write_fence_active()
    if fence is not None and fence.get("corrupt"):
        fence = {**fence, "path": str(write_fence_path())}
    return fence


def system_status(*, force_check: bool = False, root: Path | None = None) -> dict:
    """Full owner-facing update status for Settings -> System."""
    rel_info = check_latest_release(force=force_check, root=root)
    compat = detect_install_method(root=root)
    job = read_state()
    return {
        "installed_version": rel_info["installed_version"],
        "update_available": rel_info["update_available"],
        "release": rel_info["release"],
        "checked_at": rel_info["checked_at"],
        "check_error": rel_info["error"],
        "compatibility": compat,
        "job": job,
        # The detached updater executes the fetched release's code (pip install,
        # migrations, build_android.sh) as the service user, so the signature
        # gate is the control that limits what code runs. Surface its state.
        "require_signed_tags": require_signed_tags(),
        # #97: the write fence bound (minutes) the Settings screen states
        # before the owner clicks Update, and the live fence while one is
        # set, so the screen shows "writes paused" with its start time.
        # #110 review, round 5: a corrupt fence (unreadable file, treated
        # as active) also carries its path, so the Settings screen can
        # tell the owner which file to remove if no update is running.
        "write_fence_max_minutes": WRITE_FENCE_MAX_MINUTES,
        "write_fence": _fence_with_path(),
    }


def start_update(*, target_version: str | None = None, root: Path | None = None) -> dict:
    """Validate and launch the detached out-of-process updater (#43)."""
    base = (Path(root) if root is not None else REPO_ROOT).resolve()
    compat = detect_install_method(root=base)
    if not compat["supported"]:
        raise UpdateError(compat["reason"], code="unsupported")

    rel_info = check_latest_release(force=True, root=base)
    if rel_info.get("error"):
        raise UpdateError(public_error_message("check_failed"), code="check_failed")
    rel = rel_info.get("release")
    if not rel or not rel_info.get("update_available"):
        raise UpdateError("No newer stable release is available to install.", code="no_update")

    if target_version:
        want = parse_semver(target_version)
        avail = parse_semver(rel.get("version"))
        if want is None or want != avail:
            raise UpdateError(
                f"Target version {target_version!r} does not match the verified "
                f"stable release {rel.get('version')}.",
                code="version_mismatch",
            )

    if not _START_LOCK.acquire(blocking=False):
        raise UpdateConflictError("An update is already in progress.")
    start_fd: int | None = None
    try:
        slp = start_lock_path()
        try:
            start_fd = os.open(str(slp), os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(start_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpdateConflictError("An update is already in progress.")

        cur_job = read_state()
        if is_lock_held() or cur_job.get("status") in ("starting", "running", "rolling_back"):
            raise UpdateConflictError("An update is already in progress.")

        job_id = f"upd-{int(time.time())}-{uuid.uuid4().hex[:8]}"
        initial = write_state({
            "job_id": job_id,
            "status": "starting",
            "phase": "preflight",
            "progress": 5,
            "from_version": rel_info["installed_version"],
            "target_version": rel["version"],
            "target_tag": rel["tag"],
            "started_at": time.time(),
            "finished_at": None,
            "pid": None,
            "backup_path": None,
            "message": f"Starting update to v{rel['version']}…",
            "error": None,
            "logs": [f"Queued update {job_id}: v{rel_info['installed_version']} -> {rel['tag']}"],
        })

        script = base / "scripts" / "apply_update.py"
        env = dict(os.environ)
        upd_dir_str = str(update_dir())
        db_path_str = str(Path(config.DB_PATH).resolve())
        android_dir_str = str(Path(config.ANDROID_DIR).resolve())
        health_url_str = os.environ.get(
            "TROUBADOUR_UPDATE_HEALTH_URL", f"http://127.0.0.1:{config.PORT}/healthz"
        ).strip()
        restart_cmd_str = os.environ.get("TROUBADOUR_UPDATE_RESTART_CMD", "").strip()
        require_signed = os.environ.get("TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS", "").strip()
        allowed_signers = os.environ.get("TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE", "").strip()
        update_repo_str = os.environ.get("TROUBADOUR_UPDATE_REPO", config.UPDATE_REPO).strip()
        env.setdefault("TROUBADOUR_UPDATE_DIR", upd_dir_str)
        env.setdefault("TROUBADOUR_DB_PATH", db_path_str)
        env.setdefault("TROUBADOUR_ANDROID_DIR", android_dir_str)
        env.setdefault("TROUBADOUR_UPDATE_HEALTH_URL", health_url_str)

        launcher_cmd = os.environ.get("TROUBADOUR_UPDATE_LAUNCHER_CMD", "").strip()
        # Pass runtime paths and restart config explicitly as CLI args so an external
        # launcher such as `sudo systemd-run` never drops required environment state.
        cmd = [
            sys.executable, str(script),
            "--repo", str(base),
            "--tag", rel["tag"],
            "--job-id", job_id,
            "--update-dir", upd_dir_str,
            "--db-path", db_path_str,
            "--android-dir", android_dir_str,
            "--health-url", health_url_str,
            "--update-repo", update_repo_str,
        ]
        if restart_cmd_str:
            cmd.extend(["--restart-cmd", restart_cmd_str])
        # Forward signed-tag policy explicitly (a systemd-run transient unit
        # does not inherit arbitrary env). Private key never forwarded; only
        # trusted PUBLIC allowed-signers file path + on/off flag.
        if require_signed:
            cmd.extend(["--require-signed-tags", require_signed])
        if allowed_signers:
            cmd.extend(["--allowed-signers-file", allowed_signers])
        if launcher_cmd:
            prefix = shlex.split(launcher_cmd)
            if any(os.path.basename(tok) == "systemd-run" for tok in prefix):
                if not any(tok.startswith("--working-directory") for tok in prefix):
                    prefix.append(f"--working-directory={base}")
                # systemd-run drops ambient env into the transient unit; forward
                # signed-tag policy + paths explicitly (no private key).
                # TROUBADOUR_UPDATE_LAUNCHER_CMD is forwarded too (#52 review):
                # the updater's own preflight calls detect_install_method(), and
                # a transient systemd unit carries INVOCATION_ID without
                # inheriting this variable, so the child rejected a
                # configuration the parent had just accepted.
                for _k in ("TROUBADOUR_UPDATE_REQUIRE_SIGNED_TAGS",
                           "TROUBADOUR_UPDATE_ALLOWED_SIGNERS_FILE",
                           "TROUBADOUR_UPDATE_DIR", "TROUBADOUR_DB_PATH",
                           "TROUBADOUR_ANDROID_DIR", "TROUBADOUR_UPDATE_HEALTH_URL",
                           "TROUBADOUR_UPDATE_RESTART_CMD", "TROUBADOUR_UPDATE_REPO",
                           "TROUBADOUR_UPDATE_LAUNCHER_CMD"):
                    if os.environ.get(_k):
                        prefix.append(f"--setenv={_k}={os.environ[_k]}")
                prefix.append("--")
            cmd = [*prefix, *cmd]

        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(base),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                close_fds=True,
            )
        except OSError:
            write_state({**initial, "status": "failed", "phase": "launch",
                         "error": "Could not start the detached updater process."})
            raise UpdateError("Could not start the detached updater process.", code="launch_failed")
        # Persist the launch intent before the lock drops (#52 review): a state
        # file reading "starting" with pid=null is reconciled only after the
        # 10 s grace in read_state(), so a parent killed in this window leaves a
        # job that looks alive-but-stuck to every other reader. Fill the pid
        # without touching anything else, and only while it is still null, so a
        # child that has already begun writing progress is never clobbered.
        # With a launcher (e.g. `systemd-run --no-block`) proc is the launcher,
        # which can exit before the updater has started; recording its PID
        # skipped the startup grace and marked a starting job interrupted
        # (#102 review). Then the pid stays null until the updater writes its own.
        updater_pid = None if launcher_cmd else proc.pid
        if updater_pid is not None:
            try:
                cur = read_state()
                if cur.get("job_id") == job_id and cur.get("pid") is None:
                    write_state({**cur, "pid": updater_pid})
            except Exception:  # noqa: BLE001 - the child is running; never undo that
                pass
        return {**initial, "pid": updater_pid}
    finally:
        if start_fd is not None:
            try:
                fcntl.flock(start_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(start_fd)
            except OSError:
                pass
        _START_LOCK.release()
