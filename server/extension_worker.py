"""Disposable Docker process for one approved account tool.

Only trusted server code supplies the local image identity and output allowance.
No host directories, workspace, network, package installation or broker tools.
"""

import json
import re
import subprocess
import tempfile
import threading

from .extension_runtime import Suspended


class WorkerError(RuntimeError):
    """The process or its result did not meet the worker contract."""


class DockerWorker:
    def __init__(self, image, output_bytes, resource_caps=None):
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            raise ValueError("A locally verified image ID is required")
        if type(output_bytes) is not int or output_bytes <= 0:
            raise ValueError("Specify a positive output allowance")
        if resource_caps is not None:
            if (not isinstance(resource_caps, dict)
                    or set(resource_caps) != {"cpu_millis", "memory_bytes", "processes", "seconds"}
                    or any(type(resource_caps[k]) is not int or resource_caps[k] <= 0
                           for k in resource_caps)):
                raise ValueError("Specify positive operator resource maxima")
        self.image = image
        self.output_bytes = output_bytes
        self.resource_caps = resource_caps
        self._lock = threading.Lock()
        self._cancelled = False
        self._cid = None

    def _remove(self):
        if self._cid:
            subprocess.run(
                ["docker", "rm", "-f", self._cid],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self._cid = None

    def cancel(self):
        with self._lock:
            self._cancelled = True
            self._remove()

    def _create(self, limits):
        if self.resource_caps is not None:
            for key in ("cpu_millis", "memory_bytes", "processes", "seconds"):
                if limits[key] > self.resource_caps[key]:
                    raise WorkerError("Extension resource exceeds the operator maximum")
        cpu = limits["cpu_millis"]
        command = [
            "docker",
            "create",
            "--pull=never",
            "--interactive",
            "--read-only",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            "--log-driver=none",
            "--workdir=/",
            "--pids-limit",
            str(limits["processes"]),
            "--memory",
            str(limits["memory_bytes"]),
            "--memory-swap",
            str(limits["memory_bytes"]),
            "--cpus",
            f"{cpu // 1000}.{cpu % 1000:03d}",
            "--entrypoint",
            "/usr/bin/timeout",
            self.image,
            "--signal=KILL",
            str(limits["seconds"]),
            "/usr/bin/python3",
            "-I",
            "-B",
            "-",
        ]
        self._cid = subprocess.check_output(
            command, text=True, stderr=subprocess.DEVNULL
        ).strip()
        info = json.loads(subprocess.check_output(["docker", "inspect", self._cid]))[0]
        if info["Mounts"] or info["Image"] != self.image:
            raise WorkerError("Unexpected mounts or image")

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
            with self._lock:
                self._remove()
