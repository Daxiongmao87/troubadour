"""Runs one extension package inside a worker process. Started by
``agentcore/extension_worker.py``; never imported by the server. #170.

Standard library only, and the order of ``main`` is the security contract:

1. read the instruction file the server wrote, which contains no extension
   source;
2. enforce the package's own ``[resources]`` declarations on this process
   (:mod:`agentcore.extension_isolation`);
3. only then read, import and call the entrypoint.

So a package that declares more than this host can enforce, or whose
entrypoint does abusive things at import time, is stopped before its code runs.
The interpreter is started with ``-I -B`` by the parent, which ignores
``PYTHON*`` variables and the user site directory, and the environment is one
the parent composed: no credentials, no proxy, ``HOME`` and ``TMPDIR`` inside
the run directory.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys

PROTOCOL = 1
#: The one entrypoint convention in SDK v1: ``def call(payload)`` in the
#: module named by ``entrypoint`` in ``extension.toml``.
ENTRY_ATTRIBUTE = "call"


def _load_isolation():
    """Load ``extension_isolation`` by path, without importing ``agentcore``.

    Importing the package would run ``agentcore/__init__.py``, which pulls in
    the LLM client and its third-party dependencies: a worker must start from
    the standard library alone.
    """
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "extension_isolation.py")
    spec = importlib.util.spec_from_file_location("extension_isolation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_all(fd: int, data: bytes) -> None:
    while data:
        written = os.write(fd, data)
        data = data[written:]


def _report(fd: int, envelope: dict) -> None:
    _write_all(fd, json.dumps(envelope, sort_keys=True).encode())


def _fail(fd: int, kind: str, message: str, enforced: dict, **extra) -> int:
    error = dict({"kind": kind, "message": message}, **extra)
    _report(fd, {"protocol": PROTOCOL, "ok": False, "enforced": enforced,
                 "error": error})
    return 1


def _load_entrypoint(package_dir: str, entrypoint: str):
    """Import the extension's entrypoint module from its own directory."""
    path = os.path.realpath(os.path.join(package_dir, entrypoint))
    if os.path.commonpath([package_dir, path]) != package_dir:
        raise ValueError("entrypoint escapes the package directory")
    # The package directory is appended, not prepended: a file named json.py
    # inside a package must not replace the standard library for the runner.
    if package_dir not in sys.path:
        sys.path.append(package_dir)
    spec = importlib.util.spec_from_file_location("extension_entry", path)
    if spec is None or spec.loader is None:
        raise ValueError("entrypoint is not importable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv: list) -> int:
    instruction_path, result_fd = argv[1], int(argv[2])
    sys.dont_write_bytecode = True
    try:
        with open(instruction_path, encoding="utf-8") as fh:
            instruction = json.load(fh)
    except (OSError, ValueError) as exc:
        return _fail(result_fd, "instruction", str(exc), {})
    if instruction.get("protocol") != PROTOCOL:
        return _fail(result_fd, "protocol",
                     f"worker protocol {instruction.get('protocol')!r} is not {PROTOCOL}", {})
    resources = dict(instruction["resources"])
    # The parent measured how many tasks this account already runs. The
    # isolation module only needs it when the kernel gives no private user
    # namespace, because then RLIMIT_NPROC counts the account's whole total.
    if instruction.get("process_offset"):
        resources["process_offset"] = int(instruction["process_offset"])
    enforced = {}
    try:
        enforced = _load_isolation().enforce(resources)
    except Exception as exc:  # IsolationError, and anything a kernel call raises
        return _fail(result_fd, "isolation", str(exc), enforced)
    package_dir = os.path.join(os.getcwd(), "package")
    try:
        module = _load_entrypoint(package_dir, instruction["entrypoint"])
    except MemoryError as exc:
        # Importing runs top-level code, and the budget covers that too.
        return _fail(result_fd, "memory",
                     f"importing {instruction['entrypoint']} passed the declared "
                     f"{resources['memory_bytes']} bytes of address space: {exc}",
                     enforced)
    except BaseException as exc:  # a module that raises at import time is not trusted
        print(f"entrypoint import failed: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        return _fail(result_fd, "entry", f"{type(exc).__name__}: {exc}", enforced)
    entry = getattr(module, ENTRY_ATTRIBUTE, None)
    if not callable(entry):
        return _fail(result_fd, "entry",
                     f"{instruction['entrypoint']} defines no {ENTRY_ATTRIBUTE}()"
                     f" function", enforced)
    try:
        result = entry(instruction["payload"])
    except MemoryError as exc:
        return _fail(result_fd, "memory",
                     f"the extension exceeded its declared {resources['memory_bytes']} "
                     f"bytes of address space: {exc}", enforced)
    except BaseException as exc:  # the extension's own failure is a result, not a crash
        print(f"extension raised: {type(exc).__name__}: {exc}", file=sys.stderr)
        return _fail(result_fd, "extension-error", f"{type(exc).__name__}: {exc}",
                     enforced, type=type(exc).__name__)
    if hasattr(result, "__await__"):
        return _fail(result_fd, "result",
                     f"{ENTRY_ATTRIBUTE}() returned an awaitable; SDK v1 entrypoints "
                     f"are synchronous", enforced)
    try:
        json.dumps(result)
    except (TypeError, ValueError) as exc:
        return _fail(result_fd, "result",
                     f"{ENTRY_ATTRIBUTE}() returned a value that is not JSON data: {exc}",
                     enforced)
    _report(result_fd, {"protocol": PROTOCOL, "ok": True, "result": result,
                        "enforced": enforced})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
