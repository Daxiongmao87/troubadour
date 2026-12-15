"""Run a staged extension package in a worker process of its own (#170).

The package is data here, never a command: the child is this interpreter
running :mod:`agentcore.extension_child`, and all the package supplies is the
source the child imports *after* it has bounded the process. What a worker
therefore does not have:

* **no network** -- the kernel denies every socket call, and the process moves
  into its own network namespace when the host allows one;
* **no inherited authority** -- an environment the parent composes from three
  entries, no credentials, ``HOME`` and ``TMPDIR`` inside the run directory,
  and no handle on the store, a session or the account;
* **no more than it declared** -- the manifest's ``[resources]`` table is the
  budget: CPU milliseconds, address space, process count and wall-clock
  seconds, enforced by the kernel on the child and by the parent's accounting
  of the whole process tree;
* **no privileges it was not given** -- :func:`authorize` refuses a call whose
  capability the manifest did not declare or the account did not grant, before
  anything is spawned.

This module does not activate an extension, register a tool or record a grant:
#171 wires a worker into the tool loop and #169 owns approval and the emergency
stop. Nothing calls it from a route, so nothing a developer stages can execute
until that exists. A host that cannot enforce the declared limits is reported
by :func:`status` and :func:`run` refuses to start a package there at all.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from . import extension_isolation
from .extension_sdk import SDK_VERSION, PackageError, unpack

#: The worker protocol in the instruction and the result envelope.
PROTOCOL = 1
#: The capability names SDK v1 knows. ``extension_sdk`` validates the manifest
#: against the same list, so this is the caller-facing half of that rule.
CAPABILITIES = ("tool",)
#: How often the parent looks at a running worker. A sampling interval, not a
#: budget: the worker keeps running for all the ``seconds`` and ``cpu_millis``
#: its own manifest declared.
POLL_SECONDS = 0.01
#: Once the worker has exited, everything it wrote is in the channel; this is
#: how long to wait for a pipe that an extension deliberately handed to a
#: process of its own to close before reading what arrived.
EXIT_DRAIN_SECONDS = 0.05
#: How long a killed tree is given to stop running before the result is
#: reported. Not a budget the extension spends: a pending ``SIGKILL`` needs a
#: scheduler slot, so this is the parent being honest about its own report
#: rather than racing it. Whatever is still running is named in `leftover`.
SETTLE_SECONDS = 1.0
#: A worker may start programs, so it gets a PATH. Everything else about its
#: environment is composed here; nothing is inherited from the server.
WORKER_PATH = "/usr/local/bin:/usr/bin:/bin"
#: The entries the parent composes for a worker -- nothing else is passed, so a
#: credential, proxy or ``TROUBADOUR_*`` setting is simply not there to read.
#: ``HOME`` and ``TMPDIR`` point inside the run directory, so nothing an
#: extension reads or writes lands on a real profile path. The interpreter adds
#: its own ``LC_CTYPE`` when it coerces the C locale; that is all.
WORKER_ENV = ("PATH", "HOME", "TMPDIR")
_CHILD = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "extension_child.py")


class WorkerError(RuntimeError):
    """The run was refused before it started, or a worker broke its protocol."""


def status() -> dict:
    """What this host can enforce on a worker, and why not when it cannot."""
    return extension_isolation.status()


def authorize(meta: dict, granted=(), requires: str | None = None) -> None:
    """Check a call against what a package asked for and what the account gave it.

    ``granted`` is the caller's record of the account's decisions, never the
    package's own claim: a grant for a capability the manifest did not ask for
    is refused, so a stale approval cannot hand a package authority it never
    requested. ``requires`` names the capability the operation needs --
    ``"tool"`` once a call registers one (#171). Raises :class:`WorkerError`
    when the call is not permitted, and nothing has been started yet.
    """
    declared = list(meta["capabilities"])
    given = list(granted or ())
    unknown = sorted(set(given) - set(CAPABILITIES))
    if unknown:
        raise WorkerError(f"SDK v1 has no capability named {' '.join(unknown)}")
    extra = sorted(set(given) - set(declared))
    if extra:
        raise WorkerError(f"{meta['id']} did not declare {' '.join(extra)}: "
                          f"the grant is refused")
    if requires is None:
        return
    if requires not in CAPABILITIES:
        raise WorkerError(f"SDK v1 has no capability named {requires}")
    if requires not in declared:
        raise WorkerError(f"{meta['id']} did not declare the {requires} capability")
    if requires not in given:
        raise WorkerError(f"the account has not granted {meta['id']} the "
                          f"{requires} capability")


def _account_tasks() -> int:
    """Tasks (processes and threads) this account already runs.

    Without a private user namespace the kernel counts the account's whole
    total against ``RLIMIT_NPROC``, so this is the offset that makes room for
    exactly the number of tasks the worker declared. With a namespace the
    kernel counts only the worker's own tasks and the offset goes unused.
    """
    uid = os.getuid()
    tasks = 0
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            if os.stat(f"/proc/{entry}").st_uid != uid:
                continue
            tasks += len(os.listdir(f"/proc/{entry}/task"))
        except OSError:
            continue
    return tasks


def _pids() -> list[int]:
    """Every process id this host's ``/proc`` shows right now."""
    try:
        return [int(name) for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return []


class _Tree:
    """The worker's process tree: how many there are and what cpu they used.

    The parent owns this view, and it is only as fresh as the last
    :meth:`sample`: a process that starts and is reaped between two samples is
    not counted, which is what the worker's inherited ``RLIMIT_CPU`` and the
    kernel's process-count limit are there to bound. Membership comes from the
    parent id each new process reports, because ``/proc/<pid>/task/<tid>/children``
    is not available everywhere (it is absent on a kernel built without
    ``CONFIG_PROC_CHILDREN``, and hidden across a user namespace boundary).

    A reaped child's cpu moves into its parent's ``cutime`` and ``cstime``, so
    the total counts every process once: live members by their own fields,
    gone members through the parent that reaped them. A process id the kernel
    hands to somebody else while a member is gone is counted as ours, which
    stops a worker early rather than late.
    """

    def __init__(self, root: int):
        self.root = root
        self.members = {root}
        self.previous = set(_pids())
        self.cpu_millis: float | None = 0.0
        self.processes = 1
        self.available = os.path.isdir("/proc")
        try:
            self._scale = 1000.0 / os.sysconf("SC_CLK_TCK")
        except (ValueError, OSError):
            self.available = False

    def _fields(self, pid: int) -> list[str] | None:
        try:
            with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
                # The command name is in parentheses and may hold spaces and
                # brackets, so everything is read after the last one.
                return fh.read().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            return None

    def _cpu(self, pid: int) -> float | None:
        fields = self._fields(pid)
        if fields is None:
            return None
        # After the state field: utime, stime, cutime, cstime, in clock ticks.
        return sum(int(fields[index]) for index in (11, 12, 13, 14)) * self._scale

    def sample(self) -> dict:
        """Refresh the membership and the totals; the answer is this snapshot."""
        if not self.available:
            self.cpu_millis = None
            self.processes = 0
            return {"cpu_millis": self.cpu_millis, "processes": self.processes}
        fresh = set(_pids())
        for pid in fresh - self.previous:
            fields = self._fields(pid)
            # Field 1 after the state is the parent id.
            try:
                if fields is not None and int(fields[1]) in self.members:
                    self.members.add(pid)
            except IndexError:
                continue
        self.previous = fresh
        total, live = 0.0, set()
        for pid in self.members:
            used = self._cpu(pid)
            if used is None:
                continue
            total += used
            live.add(pid)
        self.members = live
        self.cpu_millis = total
        self.processes = len(live)
        return {"cpu_millis": self.cpu_millis, "processes": self.processes}

    def pids(self) -> list[int]:
        return sorted(self.members)

    def running(self) -> list[int]:
        """Members the kernel still shows as a process, zombies excepted.

        A zombie is a bookkeeping entry: the code stopped running and the
        kernel is only waiting for its parent to collect the exit status. It
        still charges the account's ``RLIMIT_NPROC``, which is why the kernel's
        limit stays the strict one and this method is only about what still
        *runs*.
        """
        live = []
        for pid in self.members:
            fields = self._fields(pid)
            if fields and fields[0] != "Z":
                live.append(pid)
        return sorted(live)

    def settle(self, limit: float = SETTLE_SECONDS) -> list[int]:
        """Wait for a killed tree to stop running; return what is still there.

        A pending ``SIGKILL`` needs a scheduler slot before ``/proc`` stops
        showing the process, so a caller that looks immediately can see a
        process that is already dying. Waiting is what turns "nothing of this
        call is still running" into something the caller can rely on instead of
        a race it has to lose politely.
        """
        deadline = time.monotonic() + limit
        while True:
            live = self.running()
            if not live or time.monotonic() >= deadline:
                return live
            time.sleep(POLL_SECONDS)


def _stage(root: str, meta: dict, files: dict, payload) -> str:
    """Write the package and the instruction into the private run directory."""
    package_dir = os.path.join(root, "package")
    os.mkdir(package_dir, 0o700)
    for name, text in files.items():
        path = os.path.join(package_dir, *name.split("/"))
        # ``extension_sdk`` refuses traversal already; this is the last gate in
        # front of a filesystem write.
        if os.path.commonpath([package_dir, path]) != package_dir:
            raise WorkerError(f"{name} would be written outside the package directory")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o444)
    instruction = {"protocol": PROTOCOL, "entrypoint": meta["entrypoint"],
                   "payload": payload, "resources": dict(meta["resources"]),
                   "process_offset": _account_tasks()}
    path = os.path.join(root, "instruction.json")
    try:
        # allow_nan=False: NaN and Infinity are Python, not JSON, and the child
        # would otherwise read a number back that the caller never sent.
        text = json.dumps(instruction, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise WorkerError(f"the payload is not JSON data: {exc}") from exc
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o400)
    return path


def _spawn(root: str, instruction_path: str, result_fd: int) -> subprocess.Popen:
    """Start the worker: this interpreter, our child module, no inherited state."""
    env = {"PATH": WORKER_PATH, "HOME": root, "TMPDIR": root}
    log = open(os.path.join(root, "worker.log"), "ab")
    # The command is this interpreter, this module's own child file, the
    # instruction path and a file descriptor -- all of them ours. The package
    # is source the child reads after it has bounded the process, and never
    # part of a command line.
    try:
        return subprocess.Popen(
            [sys.executable, "-I", "-B", _CHILD, instruction_path, str(result_fd)],
            cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log,
            stderr=subprocess.STDOUT, start_new_session=True,
            pass_fds=(result_fd,), close_fds=True)
    finally:
        log.close()


def _drain(result_fd: int, out: bytearray) -> bool:
    """Append whatever the worker has sent. True once the channel is closed."""
    while True:
        try:
            chunk = os.read(result_fd, 65536)
        except BlockingIOError:
            return False
        except OSError:
            return True
        if not chunk:
            return True
        out.extend(chunk)


def _watch(proc: subprocess.Popen, result_fd: int, resources: dict) -> dict:
    """Wait for the worker, stopping it the moment it passes a declared limit."""
    started = time.monotonic()
    deadline = started + resources["seconds"]
    out, stop, exit_code = bytearray(), None, None
    closed, exited_at = False, None
    tree = _Tree(proc.pid)
    seen = {"cpu_millis": None, "processes": 0}
    while True:
        closed = _drain(result_fd, out) or closed
        exit_code = proc.poll()
        now = time.monotonic()
        if exit_code is not None and exited_at is None:
            exited_at = now
        if closed and exit_code is not None:
            break
        if exited_at is not None and now - exited_at > EXIT_DRAIN_SECONDS:
            # The worker is gone and only a process it deliberately left with
            # the channel open is still holding it; its own budget ends that.
            break
        if now >= deadline:
            stop = "time-limit"
        elif exit_code is None:
            seen = tree.sample()
            if seen["cpu_millis"] is not None and seen["cpu_millis"] > resources["cpu_millis"]:
                stop = "cpu-limit"
            elif seen["processes"] > resources["processes"]:
                stop = "process-limit"
            else:
                time.sleep(POLL_SECONDS)
                continue
        else:
            time.sleep(POLL_SECONDS)
            continue
        _stop(proc, tree.pids())
        exit_code = proc.wait()
        _drain(result_fd, out)
        break
    left = tree.settle() if stop else tree.running()
    return {"exit_code": exit_code, "envelope": bytes(out), "stop": stop,
            "cpu_millis": seen["cpu_millis"], "processes": seen["processes"],
            "accounted": tree.available, "leftover": left,
            "elapsed_millis": (time.monotonic() - started) * 1000}


def _stop(proc: subprocess.Popen, descendants: list[int]) -> None:
    """Kill the worker's whole process group, then every process in its tree."""
    for pid in descendants:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        pass


def _discard(root: str) -> None:
    """Remove the run directory, whatever the worker left inside it."""
    for current, dirs, _files in os.walk(root):
        for name in dirs:
            try:
                os.chmod(os.path.join(current, name), 0o700)
            except OSError:
                pass
    shutil.rmtree(root, ignore_errors=True)


def _outcome(watched: dict, envelope: dict, meta: dict, resources: dict,
             granted: list, log: str) -> dict:
    """One result dict: what the extension returned, or why it did not."""
    enforced = dict(envelope.get("enforced") or {})
    enforced["wall_clock"] = "parent"
    enforced["cpu_accounting"] = "parent-tree" if watched["accounted"] \
        else "worker-only (no /proc)"
    enforced["process_accounting"] = enforced["cpu_accounting"]
    ok, result, error = False, None, None
    if watched["stop"] == "time-limit":
        error = {"kind": "time-limit",
                 "message": f"the worker was stopped after the declared "
                            f"{resources['seconds']} seconds of wall clock"}
    elif watched["stop"] == "cpu-limit":
        error = {"kind": "cpu-limit",
                 "message": f"the worker's process tree used "
                            f"{watched['cpu_millis']:.0f} of its declared "
                            f"{resources['cpu_millis']} cpu milliseconds and was stopped"}
    elif watched["stop"] == "process-limit":
        error = {"kind": "process-limit",
                 "message": f"the worker grew past its declared "
                            f"{resources['processes']} processes and was stopped"}
    elif watched["exit_code"] == -signal.SIGXCPU:
        # The worker's own RLIMIT_CPU fired first, and RLIMIT_CPU is a whole
        # number of seconds: a declaration under 1000 ms is rounded up, so this
        # is the same budget measured one second coarser than the parent's.
        error = {"kind": "cpu-limit",
                 "message": f"the worker passed its declared "
                            f"{resources['cpu_millis']} cpu milliseconds and the "
                            f"kernel stopped it (SIGXCPU)"}
    elif not envelope:
        note = f"exit code {watched['exit_code']}"
        if watched["exit_code"] is not None and watched["exit_code"] < 0:
            note = f"was killed by {signal.Signals(-watched['exit_code']).name}"
        error = {"kind": "crash",
                 "message": f"the worker exited without reporting ({note}); it "
                            f"could not start, or it died with the limit it hit"}
    elif envelope.get("protocol") != PROTOCOL:
        error = {"kind": "protocol",
                 "message": f"the worker spoke protocol {envelope.get('protocol')!r}, "
                            f"this SDK speaks {PROTOCOL}"}
    elif envelope.get("ok") is True:
        ok, result = True, envelope.get("result")
    elif "error" in envelope:
        error = dict(envelope["error"])
    else:
        error = {"kind": "protocol",
                 "message": f"the worker sent an envelope this SDK does not read: "
                            f"{envelope}"}
    return {"ok": ok, "result": result, "error": error,
            "id": meta["id"], "version": meta["version"], "sdk": meta["sdk"],
            "scope": meta["scope"], "capabilities": list(meta["capabilities"]),
            "granted": granted, "digest": meta["digest"],
            "exit_code": watched["exit_code"], "enforced": enforced,
            "cpu_millis": watched["cpu_millis"], "processes": watched["processes"],
            "leftover": watched["leftover"],
            "elapsed_millis": round(watched["elapsed_millis"], 1), "log": log}


def run(archive: bytes, payload=None, *, granted=(), requires: str | None = None,
        expect_digest: str | None = None) -> dict:
    """Call one staged package once, in a worker process, and return its result.

    ``archive`` is the exact bytes :func:`agentcore.extension_sdk.package`
    produced -- they are revalidated here, so a caller cannot execute source
    that the staged version does not contain. Pass the digest an approval
    covered as ``expect_digest`` and a package that differs by one byte is
    refused. ``granted`` and ``requires`` are the permission pair
    :func:`authorize` checks; ``payload`` is any JSON value, handed to the
    entrypoint's ``call`` function unchanged.

    The return is the worker's envelope with the isolation report attached:
    ``ok``, ``result``, ``error``, ``exit_code``, ``enforced``,
    ``cpu_millis``, ``elapsed_millis``, ``leftover`` (the process ids of its
    tree still running when the call returned, normally none) and ``log``
    (everything the worker printed, whole). A limit the extension ran into -- its own CPU, memory or
    wall-clock budget -- comes back as ``ok`` false with that reason, not as an
    exception: the budget is the package's, and spending it is a result.
    """
    try:
        meta, files = unpack(archive)
    except PackageError as exc:
        raise WorkerError(f"the package is not valid: {exc}") from exc
    if PROTOCOL != SDK_VERSION:
        raise WorkerError(f"this worker speaks protocol {PROTOCOL} but validates "
                          f"SDK {SDK_VERSION}: they are meant to be the same number")
    if meta["sdk"] != PROTOCOL:
        raise WorkerError(f"the package validates SDK {meta['sdk']}, this worker "
                          f"speaks protocol {PROTOCOL}")
    if expect_digest is not None and expect_digest != meta["digest"]:
        raise WorkerError(f"the package bytes do not match the approved digest: "
                          f"{meta['digest']} here, {expect_digest} approved")
    given = list(granted or ())
    authorize(meta, given, requires)
    host = status()
    if not (host["network"] and host["limits"]):
        raise WorkerError("this host cannot enforce the limits a worker declares: "
                          + "; ".join(host["reasons"]))
    resources = dict(meta["resources"])
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    root = tempfile.mkdtemp(prefix="troubadour-extension-")
    try:
        instruction_path = _stage(root, meta, files, payload)
        try:
            proc = _spawn(root, instruction_path, write_fd)
        finally:
            # The worker holds its own copy; the parent must let go of the
            # writer or the channel never reads as closed.
            os.close(write_fd)
            write_fd = -1
        watched = _watch(proc, read_fd, resources)
        try:
            with open(os.path.join(root, "worker.log"), "rb") as fh:
                log = fh.read().decode("utf-8", "replace")
        except OSError:
            log = ""
    finally:
        if write_fd >= 0:
            os.close(write_fd)
        os.close(read_fd)
        _discard(root)
    raw = watched["envelope"]
    envelope: dict = {}
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            envelope = parsed
        else:
            envelope = {"raw": raw.decode("utf-8", "replace")}
    return _outcome(watched, envelope, meta, resources, given, log)
