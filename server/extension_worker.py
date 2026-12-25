"""Disposable Docker process for one approved account tool.

Only trusted server code supplies the local image identity and output allowance.
No host directories, workspace, network, package installation or broker tools.

A package's declared resources are a request. The worker states the boundary it
will enforce, and before the container starts it reads that configuration back
from the daemon and refuses to run the package when any control is missing or
weaker than asked, or when the record carries reach the worker never asked for:
a namespace, device, writable path, group or cgroup shared with the host or
with another container. Asking for a limit is not the same as having one, and
checking the limits one asked for does not notice what else was handed over.
The same holds at the end: the worker removes the container and treats a
removal the daemon has not confirmed as a failure, because a package that is
still running has not been stopped. Confirmation is the daemon's own list of
containers, not the exit code of the delete command: a failed delete over a
container the daemon no longer holds has stopped the package, and a daemon that
cannot answer has not.
"""

import json
import re
import subprocess
import tempfile
import threading

from .extension_runtime import Suspended

_LIMITS = ("cpu_millis", "memory_bytes", "processes", "seconds")
_NETWORK = "none"                # no route in or out, whatever a package asks for
_USER = "65534:65534"            # nobody: no image account owns the process
_NO_NEW_PRIVS = "no-new-privileges"
_LOG = "none"                    # untrusted output is never recorded on the host
_WORKDIR = "/"
_TIMEOUT = "/usr/bin/timeout"
_PYTHON = "/usr/bin/python3"
_INTERPRETER = ["-I", "-B", "-"]  # isolated mode, no bytecode, source on stdin

# Namespace settings the worker never asks for. These fields are in every
# Docker record, so a missing one is a record the worker cannot read. "host"
# shares the host's namespace and "container:" or "ns:" joins a namespace that
# already exists; "shareable" lets another container join this one, and "none"
# is not an isolated private namespace. Empty and "private" are the private
# spellings; an empty mode accepts the daemon default (which can be userns-remap
# or, on cgroup v1 hosts, a host cgroup namespace).
_NAMESPACES = (("PidMode", "process", ("", "private")),
               ("IpcMode", "IPC", ("", "private")),
               ("UTSMode", "hostname", ("", "private")),
               ("UsernsMode", "user", ("", "private")),
               ("CgroupnsMode", "cgroup", ("", "private")))
# Reach recorded only when someone asked for it, so an absent or empty entry is
# the private container the worker created. A Go daemon writes an unset list or
# map as null.
_REACH = (("Devices", "a host device would be handed to the package"),
          ("DeviceRequests", "a host device request would be handed to the package"),
          ("DeviceCgroupRules", "device cgroup access would be granted to the package"),
          ("Tmpfs", "a writable path would be handed to the package"),
          ("GroupAdd", "extra groups would be granted to the package"))
# Controls the worker never asks for. A stock daemon records every one of them
# absent, null, empty or zero, so a value in the record means a client, a wrapper
# or an API default put it there. Each is reach, or a resource control that is
# not the quota and bounds the worker declared: host files, a host write, another
# container, host ports, name resolution, kernel parameters, process limits,
# runtime metadata, an injected init process, or CPU, memory and block IO the
# account never requested. Real-time CPU scheduling is refused because it is
# scheduled outside the CFS bandwidth control the declared CPU quota applies to.
# What the daemon sets for itself and cannot be read as a request for this one
# container - shm size, OOM score, storage options, the OCI runtime identity, and
# the container id Docker always appends to the cgroup path - is not reach handed
# to the package. A daemon configured to add something to every container
# (default ulimits, default init, default annotations) is therefore a host this
# dispatcher refuses to run packages on, and the refusal names what it found.
_UNASKED = (("Mounts", "files would be handed to the package"),
            ("ContainerIDFile", "the daemon would write to a path on the host"),
            ("VolumeDriver", "a volume driver the worker never named would be used"),
            ("Links", "the package would be linked to another container"),
            ("PortBindings", "container ports would be published on the host"),
            ("PublishAllPorts", "container ports would be published on the host"),
            ("ExtraHosts", "host names would be handed to the package"),
            ("Dns", "name servers would be handed to the package"),
            ("DnsOptions", "DNS options would be handed to the package"),
            ("DnsSearch", "DNS search domains would be handed to the package"),
            ("Sysctls", "kernel parameters would be set for the package"),
            ("Ulimits", "process resource limits the worker never set would apply"),
            ("Annotations", "the runtime would be handed metadata the worker never declared"),
            ("Init", "an init process the worker never asked for would run as PID 1"),
            ("CpuShares", "CPU weight the worker never asked for would be claimed"),
            ("CpusetCpus", "a CPU set the worker never asked for would be applied"),
            ("CpusetMems", "a memory node set the worker never asked for would be applied"),
            ("CpuRealtimePeriod", "real-time CPU scheduling would bypass the declared quota"),
            ("CpuRealtimeRuntime", "real-time CPU scheduling would bypass the declared quota"),
            ("MemoryReservation", "host memory the account never asked for would be reserved"),
            ("BlkioWeight", "block IO weight would be claimed on host devices"),
            ("BlkioWeightDevice", "block IO weight would be claimed on a host device"),
            ("BlkioDeviceReadBps", "block IO would be throttled on a host device"),
            ("BlkioDeviceWriteBps", "block IO would be throttled on a host device"),
            ("BlkioDeviceReadIOps", "block IO would be throttled on a host device"),
            ("BlkioDeviceWriteIOps", "block IO would be throttled on a host device"))


class WorkerError(RuntimeError):
    """The process or its result did not meet the worker contract."""


def _cpu_bound(host, cpu_millis):
    """True only when the recorded CPU quota equals the declared one.

    CPU shares are a weight, not a bound: a container holding only shares may
    use every idle core, so a quota is the enforceable form.
    """
    nano = host.get("NanoCpus")
    if type(nano) is int and nano > 0:
        return nano == cpu_millis * 1_000_000
    quota, period = host.get("CpuQuota"), host.get("CpuPeriod")
    return (type(quota) is int and quota > 0 and type(period) is int and period > 0
            and quota * 1000 == cpu_millis * period)


class DockerWorker:
    def __init__(self, image, output_bytes, resource_caps=None):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise ValueError("A locally verified image ID is required")
        if type(output_bytes) is not int or output_bytes <= 0:
            raise ValueError("Specify a positive output allowance")
        if resource_caps is not None:
            if (not isinstance(resource_caps, dict)
                    or set(resource_caps) != set(_LIMITS)
                    or any(type(resource_caps[k]) is not int or resource_caps[k] <= 0
                           for k in resource_caps)):
                raise ValueError("Specify positive operator resource maxima")
        self.image = image
        self.output_bytes = output_bytes
        self.resource_caps = resource_caps
        self._lock = threading.Lock()
        self._cancelled = False
        self._cid = None

    def _gone(self):
        """True only when the daemon answers that it holds no such container.

        A failed delete says the command failed, not that the package is still
        running: a container someone else deleted, or one the daemon no longer
        holds, is gone, and an account must not be held in suspension forever
        over a container that does not exist. A daemon that cannot answer has
        not confirmed anything, so this says no.

        The container list is asked rather than `docker inspect`, because the
        difference between "no such container" and "the daemon is unreachable"
        would otherwise be read out of an error message.
        """
        try:
            listed = subprocess.run(
                ["docker", "ps", "-aq", "--no-trunc", "--filter", "id=" + self._cid],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return False
        return listed.returncode == 0 and not listed.stdout.strip()

    def _remove(self):
        """Delete the container, or refuse to claim the package is finished.

        An unconfirmed removal keeps the container ID so a later cancellation
        tries again. A daemon that will not delete the container has not stopped
        the package, and the caller must hear that rather than a package result
        or a raw daemon error. A delete that failed over a container the daemon
        no longer holds has stopped it, and counts as confirmed.
        """
        if self._cid:
            try:
                done = subprocess.run(
                    ["docker", "rm", "-f", self._cid],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                raise WorkerError(
                    "Worker container removal is not confirmed"
                ) from exc
            if done.returncode != 0 and not self._gone():
                raise WorkerError("Worker container removal is not confirmed")
            self._cid = None

    def has_pending_removal(self):
        """True while a created container is still recorded and not confirmed deleted."""
        with self._lock:
            return bool(self._cid)

    def cancel(self):
        with self._lock:
            self._cancelled = True
            self._remove()

    def _command(self, limits):
        """The container this worker will start: one bounded process, no host reach."""
        cpu = limits["cpu_millis"]
        return [
            "docker",
            "create",
            "--pull=never",
            "--interactive",
            "--read-only",
            f"--network={_NETWORK}",
            "--cap-drop=ALL",
            f"--security-opt={_NO_NEW_PRIVS}",
            f"--user={_USER}",
            f"--log-driver={_LOG}",
            f"--workdir={_WORKDIR}",
            "--pids-limit",
            str(limits["processes"]),
            "--memory",
            str(limits["memory_bytes"]),
            "--memory-swap",
            str(limits["memory_bytes"]),
            "--cpus",
            f"{cpu // 1000}.{cpu % 1000:03d}",
            "--entrypoint",
            _TIMEOUT,
            self.image,
            "--signal=KILL",
            str(limits["seconds"]),
            _PYTHON,
            *_INTERPRETER,
        ]

    def _confirm(self, info, limits):
        """Refuse to start a container the daemon recorded with a weaker boundary.

        A daemon, a wrapper or an older API can accept a flag and not apply it.
        Every refusal names the boundary that moved, because the operator has
        to know which line of the isolation contract the host did not honour.
        """
        host, spec = info.get("HostConfig"), info.get("Config")

        def refuse(what):
            raise WorkerError("Worker configuration is not enforced: " + what)

        if not isinstance(host, dict) or not isinstance(spec, dict):
            refuse("the container configuration record is malformed")
        if info.get("Image") != self.image:
            refuse("the image is not the verified local one")
        if info.get("Mounts") or host.get("Binds") or host.get("VolumesFrom"):
            refuse("the container would receive host files")
        if host.get("ReadonlyRootfs") is not True:
            refuse("the root filesystem is writable")
        if host.get("NetworkMode") != _NETWORK:
            refuse(f"the network mode is {host.get('NetworkMode')} instead of {_NETWORK}")
        if host.get("Privileged") or host.get("CapAdd"):
            refuse("the container holds extra privileges")
        cap_drop = host.get("CapDrop")
        if (not isinstance(cap_drop, (list, tuple))
                or "ALL" not in {str(item).upper() for item in cap_drop}):
            refuse("capabilities were not dropped")
        security = host.get("SecurityOpt")
        allowed_security = {_NO_NEW_PRIVS, _NO_NEW_PRIVS + ":true"}
        if (not isinstance(security, (list, tuple)) or not security
                or any(not isinstance(option, str) or option not in allowed_security
                       for option in security)):
            refuse("privilege escalation is not prevented")
        for field, what, own in _NAMESPACES:
            shared = host.get(field)
            if not isinstance(shared, str) or shared not in own:
                refuse(f"the {what} namespace is {shared!r} instead of the container's own")
        for field, what in _REACH:
            extra = host.get(field)
            if extra is not None and (not isinstance(extra, (list, tuple, dict)) or extra):
                refuse(what)
        cgroup = host.get("Cgroup")
        if cgroup is not None and cgroup != "":
            refuse("the container would run in a cgroup the worker did not create")
        if host.get("AutoRemove"):
            refuse("the container would remove itself before its removal could be confirmed")
        restart = host.get("RestartPolicy")
        if not isinstance(restart, dict):
            refuse("the restart policy record is malformed")
        restart_name, restart_count = restart.get("Name"), restart.get("MaximumRetryCount", 0)
        if (restart_name not in ("", "no")
                or type(restart_count) is not int or restart_count != 0):
            refuse("the container would restart instead of running once")
        if spec.get("WorkingDir") != _WORKDIR:
            refuse(f"the working directory is not {_WORKDIR}")
        if spec.get("User") != _USER:
            refuse(f"the container does not run as {_USER}")
        log_config = host.get("LogConfig")
        if not isinstance(log_config, dict) or log_config.get("Type") != _LOG:
            refuse("worker output would be recorded on the host")
        memory = host.get("Memory")
        if type(memory) is not int or memory != limits["memory_bytes"]:
            refuse(f"the Memory limit is not the declared {limits['memory_bytes']} bytes")
        swap = host.get("MemorySwap")
        if type(swap) is not int or swap != limits["memory_bytes"]:
            refuse(f"the MemorySwap limit is not the declared {limits['memory_bytes']} bytes")
        if host.get("OomKillDisable") is not False:
            refuse("the memory limit cannot stop the container")
        pids = host.get("PidsLimit")
        if type(pids) is not int or pids != limits["processes"]:
            refuse(f"the process limit is not the declared {limits['processes']}")
        if not _cpu_bound(host, limits["cpu_millis"]):
            refuse(f"the CPU limit is not the declared {limits['cpu_millis']} millis")
        entry, argv = spec.get("Entrypoint"), spec.get("Cmd")
        wrapper = ["--signal=KILL", str(limits["seconds"]), _PYTHON]
        if (not isinstance(entry, list) or not isinstance(argv, list)
                or entry != [_TIMEOUT] or argv[:3] != wrapper):
            refuse(f"the {limits['seconds']} second duration limit is not applied")
        if argv[3:] != _INTERPRETER:
            refuse("the interpreter does not run isolated with no bytecode")
        for field, what in _UNASKED:
            if host.get(field):
                refuse(what)

    def _create(self, limits):
        if self.resource_caps is not None:
            for key in _LIMITS:
                if limits[key] > self.resource_caps[key]:
                    raise WorkerError("Extension resource exceeds the operator maximum")
        cid = subprocess.check_output(
            self._command(limits), text=True, stderr=subprocess.DEVNULL
        ).strip()
        if not cid:
            raise WorkerError("Cannot confirm the worker configuration: empty container id")
        self._cid = cid
        try:
            listed = json.loads(subprocess.check_output(
                ["docker", "inspect", self._cid], text=True, stderr=subprocess.DEVNULL))
            info = listed[0]
        except (ValueError, IndexError, KeyError, TypeError) as exc:
            raise WorkerError("Cannot confirm the worker configuration") from exc
        if not isinstance(info, dict):
            raise WorkerError("Cannot confirm the worker configuration")
        self._confirm(info, limits)

    def run(self, files, meta, value):
        # The package crosses the container boundary only over stdin. Output
        # is a single untrusted JSON value. Never parse diagnostics as a tool call.
        source = files[meta["entrypoint"]]
        request = json.dumps(value, allow_nan=False)
        script = (
            source
            + "\nimport json\nprint(json.dumps(main(json.loads("
            + repr(request)
            + ")), allow_nan=False))\n"
        )
        try:
            with tempfile.TemporaryFile() as data:
                data.write(script.encode())
                data.seek(0)
                with self._lock:
                    if self._cancelled:
                        raise Suspended("EXTENSIONS_SUSPENDED")
                    self._create(meta["resources"])
                    proc = subprocess.Popen(
                        ["docker", "start", "-ai", self._cid],
                        stdin=data,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                try:
                    with proc.stdout:
                        output = proc.stdout.read(self.output_bytes + 1)
                    if len(output) > self.output_bytes:
                        raise WorkerError("Extension output exceeded its allowance")
                    if proc.wait() != 0:
                        raise WorkerError("Extension failed or timed out")
                    return json.loads(output.decode())
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
        except (OSError, subprocess.SubprocessError, ValueError, RecursionError) as exc:
            raise WorkerError("Extension process or output invalid") from exc
        finally:
            # Removal is the last boundary: a daemon that will not delete the
            # container has not stopped the package, so that refusal outranks
            # whatever the run itself reported.
            with self._lock:
                self._remove()
