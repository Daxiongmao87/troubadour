"""Per-account Docker container lifecycle for a Troubadour user.

SandboxManager owns exactly one Linux-desktop container per account. It
talks to the Docker *CLI* via subprocess only (no docker SDK) and exposes
container create/start/stop/status, per-user exec, dynamic port mapping,
an idle reaper, and per-account takeover. The agent drives the desktop
inside the container by running xdotool/scrot commands through
:meth:`SandboxManager.run` and :meth:`SandboxManager.exec_detached`.

Container identity and flags follow the binding contract:

* container name ``troubadour-<user_id>``
* host volume ``SANDBOX_ROOT/<user_id>/config`` -> ``/config``
* published only on loopback: ``-p 127.0.0.1:0:6080``
* limits ``--shm-size=1g --memory=4g --cpus=4 --pids-limit=1024``
* ``--restart unless-stopped`` on the custom ``troubadour`` bridge

The default bridge network is intentionally *not* used: ``docker0`` may be
absent or restricted, so containers are attached to the custom
``troubadour`` bridge, created idempotently on first use.

Runtime configuration comes from the constructor arguments (or the
documented environment fallbacks), never from module-level singletons, so
the server can inject values and tests can pass their own.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

_CONTAINER_PREFIX = "troubadour-"
_NETWORK = "troubadour"
_VNCPATH = "/vnc.html?autoconnect=true"

# Documented environment fallbacks. The server's config.py supplies these
# explicitly; these exist so the manager is usable and testable standalone.
_DEFAULT_IMAGE = "troubadour-sandbox:latest"
_DEFAULT_ROOT = "./data/sandboxes"
_DEFAULT_IDLE_S = 1800
_DEFAULT_DISK_FLOOR_GB = 30
_REAPER_MIN_S = 5.0
_REAPER_MAX_S = 30.0
_ACTIVITY_FILE = "activity.json"
_PERSIST_MIN_GAP_S = 1.0


class SandboxError(RuntimeError):
    """Raised for sandbox lifecycle failures (create, disk floor, docker)."""


@dataclass(frozen=True)
class SandboxInfo:
    """Snapshot of a running sandbox returned by :meth:`SandboxManager.ensure`.

    ``vnc_url`` embeds the dynamically assigned host port read back from
    the container's port bindings.
    """

    name: str
    status: str
    vnc_url: str


class SandboxManager:
    """Owns one persistent Linux-desktop container per account.

    :meth:`ensure` creates and starts the container on first need and
    refuses when the host volume root is below the disk floor. With
    ``idle_s > 0`` idle containers are stopped by a background reaper
    thread once untouched for :attr:`idle_s` seconds; ``idle_s <= 0``
    (gh #39 always-on) turns the reaper off - the server warm-starts
    every sandbox instead and stops one only on the user's Pause.
    """

    def __init__(
        self,
        image: Optional[str] = None,
        root: Optional[str] = None,
        idle_s: Optional[int] = None,
        disk_floor_gb: Optional[int] = None,
        is_agent_active: Optional[Callable[[int], bool]] = None,
        cron_due_within: Optional[Callable[[int, float], bool]] = None,
    ) -> None:
        """Configure the manager.

        Any argument left ``None`` falls back to its environment variable,
        then to the module default. ``idle_s`` and ``disk_floor_gb`` are
        coerced to int so callers may pass strings. ``is_agent_active``
        (gh #40) answers "is this user's agent driving right now" for the
        reaper guard; the takeover flag stays the manager's own state.
        ``cron_due_within`` (gh #40) answers "does this user have a cron
        due within the given horizon seconds"; True keeps the container
        up so the next fire does not pay a stop/start cycle.
        """
        self.image = image or os.getenv("SANDBOX_IMAGE", _DEFAULT_IMAGE)
        # absolute: docker bind mounts reject a relative host path
        self.root = Path(root or os.getenv("SANDBOX_ROOT", _DEFAULT_ROOT)).resolve()
        # gh #39: idle_s <= 0 means the reaper is OFF. An explicit 0 must
        # not fall through to the env/default (``0 or env`` would).
        self.idle_s = int(idle_s if idle_s is not None
                          else os.getenv("SANDBOX_IDLE_S", _DEFAULT_IDLE_S))
        self.disk_floor_gb = int(
            disk_floor_gb or os.getenv("DISK_FLOOR_GB", _DEFAULT_DISK_FLOOR_GB)
        )
        self._lock = threading.Lock()
        self._takeovers: dict[int, bool] = {}
        self._last_active: dict[int, float] = {}
        self._status_cache: dict[int, tuple[float, str]] = {}
        # gh #51: per-user locks serializing ensure()'s check->act.
        self._ensure_locks: dict[int, threading.Lock] = {}
        self._status_ttl = float(os.getenv("SANDBOX_STATUS_TTL_S", "1.5"))
        self._network_ensured = False
        self._is_agent_active = is_agent_active or (lambda uid: False)
        self._cron_due_within = cron_due_within or (
            lambda uid, horizon: False)
        self._activity_path = self.root / _ACTIVITY_FILE
        self._persist_at = 0.0
        self._clock_dirty = False
        self._load_activity()
        self._reaper_stop = threading.Event()
        self._reaper_interval = max(
            _REAPER_MIN_S, min(_REAPER_MAX_S, self.idle_s / 10.0)
        )
        self._reaper = threading.Thread(
            target=self._reaper_loop, name="tb-reaper", daemon=True
        )
        self._reaper.start()

    # ------------------------------------------------------------------ #
    # Public lifecycle
    # ------------------------------------------------------------------ #
    def ensure(self, user_id: int) -> SandboxInfo:
        """Create+start (or restart) the sandbox and return its info.

        Refuses to create when SANDBOX_ROOT is below the disk floor. If the
        container is missing it is created; if present but stopped it is
        started; if already running its idle timer is reset.

        gh #51: ensure() runs concurrently from the request threadpool,
        agent turn threads, and the warm-start pass, so the
        status-check -> create/start decision is serialized per user. A
        create that loses the container-name race to a creator outside
        this process is adopted, not surfaced as an error.
        """
        self._check_disk()
        with self._user_lock(user_id):
            state = self.status(user_id)
            if state == "missing":
                try:
                    self._create(user_id)
                except SandboxError as exc:
                    if not self._race_lost(user_id, exc):
                        raise
                ports = self._wait_ports(user_id)
            elif state == "stopped":
                self.start(user_id)
                ports = self._wait_ports(user_id)
            else:
                self._touch(user_id)
                ports = self.port_map(user_id)
            return self._info(user_id, ports)

    def _user_lock(self, user_id: int) -> threading.Lock:
        """Per-user lock guarding lifecycle transitions (gh #51).

        Lock objects are created lazily; ``self._lock`` is held only to
        fetch one, never while a per-user lock is acquired, so the
        ordering per-user-lock -> ``self._lock`` (taken inside
        ``_touch``) can never invert.

        It is a plain (non-reentrant) ``Lock``: nothing running while
        it is held may re-enter ``ensure()`` for the same uid.  Every
        call site (turn path, routes, warm pass) enters once; an inner
        re-entry would self-deadlock, a strictly worse failure than
        the transient conflict this serialization removes.
        """
        with self._lock:
            lock = self._ensure_locks.get(user_id)
            if lock is None:
                lock = threading.Lock()
                self._ensure_locks[user_id] = lock
            return lock

    def _race_lost(self, user_id: int, exc: SandboxError) -> bool:
        """True when a create failed only because the name is live now.

        docker's conflict means another creator won *at create time*;
        if the container now answers as present, this request's goal is
        met and losing the race is irrelevant. The status cache is
        popped first: this call's own pre-create check cached ``missing``
        moments ago and must not veto the adopt (gh #51).
        """
        if "already in use" not in str(exc):
            return False
        self._status_cache.pop(user_id, None)
        return self.status(user_id) != "missing"

    def run(
        self,
        user_id: int,
        cmd: str,
        cwd: Optional[str] = None,
        timeout: int = 120,
        stdin: Optional[str] = None,
        secrets: Optional[dict] = None,
    ) -> dict:
        """Run cmd inside the container as root; return {rc,out,err}.

        ``stdin`` (a string) is piped to the command's standard input;
        use it instead of embedding large payloads in ``cmd`` (a single
        exec arg above ~128KB raises OSError E2BIG on the host).
        Mirrors ``docker exec -i --user root <name> bash -lc <cmd>``. This
        is the contract's ``exec`` (``exec`` is a reserved word and cannot be
        a method name). A nonzero command exit is reported as ``rc``, not
        raised; only docker-invocation failures raise SandboxError.

        ``secrets`` maps secret-name -> plaintext value; every occurrence
        of a value in stdout/stderr (raw, base64, urlsafe, URL-encoded)
        is replaced by ``[redacted:<name>]`` before returning (gh #1).
        This is the masking boundary for every tool path.
        """
        name = self._container(user_id)
        self._touch(user_id)  # agent tool work resets the idle clock (#40)
        args = ["docker", "exec", "-i", "--user", "root", name]
        if cwd:
            args += ["-w", cwd]
        args += ["bash", "-lc", cmd]
        try:
            proc = subprocess.run(
                args, capture_output=True, text=True, timeout=timeout,
                input=stdin
            )
        except FileNotFoundError:
            raise SandboxError("docker CLI not found on host")
        except subprocess.TimeoutExpired as exc:
            return {
                "rc": 124,
                "out": self._mask(exc.stdout or "", secrets),
                "err": self._mask(exc.stderr or "timeout", secrets),
            }
        return {
            "rc": proc.returncode,
            "out": self._mask(proc.stdout or "", secrets),
            "err": self._mask(proc.stderr or "", secrets),
        }

    @staticmethod
    def _mask(text: str, secrets: Optional[dict]) -> str:
        """Replace every occurrence of a secret value in ``text``.

        Forms masked: the plaintext, standard base64 (padded and bare),
        URL-safe base64, and percent-encoded. Each becomes
        ``[redacted:<name>]``. Longer forms are replaced first so a
        masked plaintext cannot break a base64 form of the same value.
        """
        if not secrets or not text:
            return text
        forms = []
        for name, value in secrets.items():
            if not value:
                continue
            raw = value.encode()
            forms += [
                (value, f"[redacted:{name}]"),
                (base64.b64encode(raw).decode(), f"[redacted:{name}]"),
                (base64.b64encode(raw).decode().rstrip("="),
                 f"[redacted:{name}]"),
                (base64.urlsafe_b64encode(raw).decode().rstrip("="),
                 f"[redacted:{name}]"),
                (urllib.parse.quote(value, safe=""), f"[redacted:{name}]"),
            ]
        forms.sort(key=lambda pair: -len(pair[0]))
        for form, marker in forms:
            if form:
                text = text.replace(form, marker)
        return text

    def exec_detached(self, user_id: int, cmd: str) -> None:
        """Run cmd inside the container detached (``docker exec -d``).

        Used to fire chromium and other long-running processes without
        blocking the agent loop.
        """
        name = self._container(user_id)
        self._touch(user_id)  # detached tool work is activity too (#40)
        self._run(
            ["docker", "exec", "-d", "--user", "root", name, "bash", "-lc", cmd]
        )

    def stop(self, user_id: int) -> None:
        """Stop the container if running, and forget its idle state."""
        if self.status(user_id) == "running":
            self._run(["docker", "stop", self._container(user_id)])
        self._forget_idle(user_id)
        self._status_cache.pop(user_id, None)

    def destroy(self, user_id: int, whole: bool = False) -> None:
        """Stop and remove the container, then DELETE its volume files.

        gh #39 VM-admin: ``whole=False`` (reset) removes the ``/config``
        volume so the next ensure() builds a fresh sandbox; ``whole=True``
        (delete) removes the account's entire sandbox dir. Irreversible:
        callers must have the user's explicit confirmation.
        """
        self.stop(user_id)
        try:
            self._run(["docker", "rm", "-f", self._container(user_id)])
        except SandboxError as exc:
            if "no such container" not in str(exc).lower():
                raise
        self._status_cache.pop(user_id, None)
        target = self.root / str(int(user_id))
        if not whole:
            target = target / "config"
        shutil.rmtree(target, ignore_errors=True)
        if target.exists():
            raise SandboxError("could not remove sandbox files")

    def start(self, user_id: int) -> None:
        """Start a stopped container and reset its idle timer."""
        self._run(["docker", "start", self._container(user_id)])
        self._status_cache.pop(user_id, None)
        self._touch(user_id)

    def status(self, user_id: int) -> str:
        """Return ``running``, ``stopped``, or ``missing`` for the account.

        Cached for ``SANDBOX_STATUS_TTL_S`` seconds (gh #20): every
        pane poll shelled a ``docker inspect`` inside the request;
        lifecycle actions (create/start/stop) invalidate the entry.
        """
        now = time.monotonic()
        hit = self._status_cache.get(user_id)
        if hit and now - hit[0] < self._status_ttl:
            return hit[1]
        state = self._status_uncached(user_id)
        self._status_cache[user_id] = (now, state)
        return state

    def _status_uncached(self, user_id: int) -> str:
        """Shell ``docker inspect`` for the live container state."""
        name = self._container(user_id)
        try:
            proc = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Status}}", name],
                capture_output=True,
                text=True,
            )
        except FileNotFoundError:
            raise SandboxError("docker CLI not found on host")
        if proc.returncode != 0:
            return "missing"
        state = proc.stdout.strip()
        return "running" if state == "running" else "stopped"

    def touch(self, user_id: int) -> None:
        """Reset this account's idle timer so the reaper will not stop it."""
        self._touch(user_id)

    def last_active(self, user_id: int) -> Optional[float]:
        """Wall-clock epoch of the last touch, or None if untracked (#40).

        Surfaced through GET /api/sandbox so the client can show when
        the reaper will next consider this sandbox stale.
        """
        with self._lock:
            return self._last_active.get(user_id)

    def set_takeover(self, user_id: int, on: bool) -> None:
        """Record whether the user has taken interactive control."""
        with self._lock:
            self._takeovers[user_id] = bool(on)

    def get_takeover(self, user_id: int) -> bool:
        """Return whether the user currently holds interactive control."""
        with self._lock:
            return self._takeovers.get(user_id, False)

    def port_map(self, user_id: int) -> dict:
        """Map container ports to the host ports docker published.

        Reads ``docker port <name>``; keys are container ports
        (e.g. ``"6080"``), values are the host ports as strings.
        Empty if the container is not running.
        """
        proc = subprocess.run(
            ["docker", "port", self._container(user_id)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            return {}
        ports: dict[str, str] = {}
        for line in proc.stdout.splitlines():
            if "->" not in line:
                continue
            local, _remote = line.strip().split("->", 1)
            container_port = local.strip().split("/", 1)[0]
            host = _remote.strip().rsplit(":", 1)[-1]
            ports[container_port] = host
        return ports

    # ------------------------------------------------------------------ #
    # Internals: names, disk, network, create
    # ------------------------------------------------------------------ #
    def _container(self, user_id: int) -> str:
        return _CONTAINER_PREFIX + str(user_id)

    def _volume(self, user_id: int) -> str:
        return str(self.root / str(user_id) / "config")

    def _check_disk(self) -> None:
        """Refuse to create when SANDBOX_ROOT is below the disk floor."""
        usage = shutil.disk_usage(self.root)
        free_gb = usage.free // (1024 ** 3)
        if usage.free < self.disk_floor_gb * 1024 ** 3:
            raise SandboxError(
                "refusing to create sandbox: "
                f"{self.root} has {free_gb} GB free, "
                f"needs at least {self.disk_floor_gb} GB"
            )

    def _ensure_network(self) -> None:
        """Create the custom bridge once; ignore 'already exists'."""
        if self._network_ensured:
            return
        try:
            self._run(["docker", "network", "create", _NETWORK])
        except SandboxError as exc:
            if "already exists" not in str(exc).lower():
                raise
        self._network_ensured = True

    def _create(self, user_id: int) -> None:
        """Create the volume dir and start a fresh container."""
        self._ensure_network()
        os.makedirs(os.path.join(self._volume(user_id), "workspace"),
                    exist_ok=True)
        self._run(
            [
                "docker",
                "run",
                "-d",
                "-e",
                f"VNC_PASSWORD={self.vnc_password(user_id)}",
                "--name",
                self._container(user_id),
                "--restart",
                "unless-stopped",
                "--network",
                _NETWORK,
                "--shm-size",
                "1g",
                "--memory",
                "4g",
                "--cpus",
                "4",
                "--pids-limit",
                "1024",
                "-p",
                "127.0.0.1:0:6080",
                "-v",
                f"{self._volume(user_id)}:/config",
                self.image,
            ]
        )
        self._touch(user_id)
        self._status_cache.pop(user_id, None)

    def vnc_password(self, user_id: int) -> str:
        """Per-container x11vnc password, created on first use (0600).

        Gates the published loopback 6080 port (gh #1): x11vnc starts
        with -passwd and only the authenticated owner-scoped route
        GET /api/desktop/password hands the value to the viewer. Lives
        under root/<uid>/, outside the /config mount, so the sandbox
        itself never carries the file.
        """
        path = self.root / str(user_id) / "vnc.pass"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(secrets.token_hex(16))
            except FileExistsError:
                pass  # concurrent create won; read the winner
        return path.read_text().strip()

    # ------------------------------------------------------------------ #
    # Internals: ports, reaper, idle bookkeeping
    # ------------------------------------------------------------------ #
    def _info(self, user_id: int, ports: dict) -> SandboxInfo:
        return SandboxInfo(
            name=self._container(user_id),
            status=self.status(user_id),
            vnc_url=(
                f"http://127.0.0.1:{ports.get('6080', '')}{_VNCPATH}"
            ),
        )

    def _wait_ports(self, user_id: int, timeout: float = 60.0) -> dict:
        """Poll until the noVNC port is published and answers.

        Docker publishes the port map seconds before supervisor's websockify
        binds 6080; returning early lets callers proxy to a refused socket.
        """
        deadline = time.monotonic() + timeout
        while True:
            ports = self.port_map(user_id)
            if (ports.get("6080")
                    and self._novnc_ready(ports["6080"])
                    and self._vncd_ready(user_id)):
                return ports
            if time.monotonic() > deadline:
                return ports
            time.sleep(0.25)

    @staticmethod
    def _novnc_ready(port: str) -> bool:
        """GET the published noVNC port; 200 only once websockify serves."""
        try:
            with urllib.request.urlopen(  # fixed http://127.0.0.1 URL; the port comes from docker  # nosec B310
                    f"http://127.0.0.1:{port}/vnc.html", timeout=1.0) as r:
                return r.status == 200
        except (OSError, ValueError):
            return False

    def _vncd_ready(self, user_id: int) -> bool:
        """True once x11vnc listens on 5900 inside the container.

        websockify answers HTTP before x11vnc binds its display, so an
        early client handshake is closed with no banner.
        """
        proc = subprocess.run(
            ["docker", "exec", self._container(user_id), "sh", "-c",
             "(ss -ltn 2>/dev/null || netstat -ltn 2>/dev/null)"
             " | grep -q ':5900 '"],
            capture_output=True,
        )
        return proc.returncode == 0

    def _reaper_loop(self) -> None:
        """Stop idle containers on a timer; flush the persisted clock."""
        while not self._reaper_stop.wait(self._reaper_interval):
            self._reap_once()
            if self._clock_dirty:
                self._persist_clock()

    def _reap_once(self) -> None:
        """One sweep (gh #40): past idle AND neither human nor agent on.

        Takeover is the manager's own flag; agent activity arrives as
        an injected callable so sandboxctl never imports the server.
        A cron due inside the idle window also skips: stopping now only
        means the next fire pays the start cycle (churn guard).
        ``idle_s <= 0`` (gh #39 always-on) disables sweeping entirely;
        the loop still runs so the activity clock keeps flushing.
        """
        if self.idle_s <= 0:
            return
        now = time.time()
        with self._lock:
            idle = {uid: now - last for uid, last in self._last_active.items()}
        for uid, age in idle.items():
            if age < self.idle_s:
                continue
            if self.get_takeover(uid) or self._is_agent_active(uid):
                continue
            if self._cron_due_within(uid, self.idle_s):
                continue
            if self.status(uid) == "running":
                self.stop(uid)

    def _touch(self, user_id: int) -> None:
        with self._lock:
            self._last_active[user_id] = time.time()
        self._persist_clock()

    def _forget_idle(self, user_id: int) -> None:
        with self._lock:
            self._last_active.pop(user_id, None)
        self._persist_clock(force=True)

    def _persist_clock(self, force: bool = False) -> None:
        """Write <root>/activity.json, at most one write per second (#40).

        A throttled skip marks the clock dirty; the next reaper tick
        flushes it. stop/forget force. A failed write also marks dirty:
        the worst case re-degrades to age=now adoption, never to an
        untracked orphan.
        """
        if (not force
                and time.monotonic() - self._persist_at < _PERSIST_MIN_GAP_S):
            self._clock_dirty = True
            return
        with self._lock:
            snap = {str(uid): last
                    for uid, last in self._last_active.items()}
        tmp = self.root / (_ACTIVITY_FILE + ".tmp")
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(snap))
            tmp.replace(self._activity_path)
        except OSError:
            self._clock_dirty = True
            return
        self._persist_at = time.monotonic()
        self._clock_dirty = False

    def _load_activity(self) -> None:
        """Seed the idle clock from activity.json (gh #40).

        Future-dated records clamp to now (a clock jump must not make a
        container immortal). Containers seen running with no record
        adopt age = now: full grace, then the normal rule - reaped
        per rules, never orphan-kept. The docker call runs before the
        reaper thread exists, so holding the lock over it is safe.
        """
        try:
            data = json.loads(self._activity_path.read_text())
        except (OSError, ValueError):
            data = {}
        now = time.time()
        try:
            proc = subprocess.run(
                ["docker", "ps", "--format", "{{.Names}}"],
                capture_output=True, text=True, timeout=10)
            names = proc.stdout.split() if proc.returncode == 0 else []
        except (OSError, subprocess.TimeoutExpired):
            names = []
        with self._lock:
            for key, val in data.items():
                try:
                    uid, stamp = int(key), float(val)
                except ValueError:
                    continue
                self._last_active[uid] = stamp if stamp <= now else now
            for name in names:
                if not name.startswith(_CONTAINER_PREFIX):
                    continue
                try:
                    uid = int(name[len(_CONTAINER_PREFIX):])
                except ValueError:
                    continue
                self._last_active.setdefault(uid, now)

    def _run(self, args: list[str]) -> subprocess.CompletedProcess:
        """Run a docker command; raise SandboxError on any nonzero exit."""
        try:
            proc = subprocess.run(
                args, capture_output=True, text=True
            )
        except FileNotFoundError:
            raise SandboxError("docker CLI not found on host")
        if proc.returncode != 0:
            raise SandboxError(
                f"command failed ({proc.returncode}): "
                f"{' '.join(args)}\n{proc.stderr.strip()}"
            )
        return proc
