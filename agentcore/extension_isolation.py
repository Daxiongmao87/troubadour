"""The kernel limits an extension worker puts on itself, and what this host can do.

Part of #170. The worker child calls :func:`enforce` before it reads a byte of
package source, so nothing an author wrote is ever running in a process that is
wider than the ``[resources]`` table of their own manifest. The child applies
them rather than the parent: ``preexec_fn`` is documented unsafe in a
multi-threaded process, and the server runs turns, sockets and schedulers on
threads. Applied from inside the child the calls are still one-way, which is
what makes them a boundary:

* a resource limit's hard ceiling can only be lowered without
  ``CAP_SYS_RESOURCE``, which the worker does not have;
* a seccomp filter cannot be removed once ``NO_NEW_PRIVS`` is set;
* a process cannot rejoin the user or network namespace it left.

Standard library and libc through ``ctypes`` only, and no relative imports, so
the worker can load it by path without importing ``agentcore`` (and with it the
server's third-party dependencies). Linux only: :func:`status` says so out loud
and the worker refuses to run a package it cannot bound.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import platform
import resource

#: Two groups of calls, each with the ``__NR_`` number the kernel's own table
#: gives it for that ABI -- ``asm/unistd_64.h`` for x86_64, the asm-generic table
#: aarch64 uses.
#:
#: *everything that can create or drive a network socket*, because the manifest
#: cannot ask for network access: not only ``socket``, so a socket that arrived
#: by some other route still cannot be bound, connected, listened on, read or
#: written; and the three ``io_uring`` calls, because ``IORING_OP_SOCKET`` makes
#: a socket without the ``socket`` syscall and the other operations drive one.
#:
#: *the calls a process uses to reach past its own boundary*: ``ptrace`` and
#: ``process_vm_readv``/``process_vm_writev``, which read and write another
#: process's memory, ``kcmp``, which compares their objects, ``userfaultfd``,
#: ``perf_event_open`` and ``bpf``, which observe or hook the kernel, and the
#: privileged machinery -- modules, keyring, mounts and namespaces, reboot,
#: kexec, swap, accounting, syslog -- none of which an extension needs and most
#: of which the kernel would only let a namespace root try anyway. A worker keeps
#: ``clone`` and ``clone3``: creating a namespace nested inside its own grants
#: nothing over this host, since the filter and the rlimits are inherited and
#: neither can be removed from inside.
#:
#: A name an ABI does not have is absent from its row -- ``send`` and ``recv``
#: belong to the 32-bit x86 table, and ``socketcall``, the multiplexer obsolete
#: 32-bit x86 used to reach all of these, has no number on either ABI here at
#: all. A call made under another ABI's numbers is stopped by the architecture
#: check below, and one carrying the x32 alias bit by the range check in
#: :func:`_deny_program`.
_DENY = {
    "x86_64": (41, 42, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53, 54, 55, 101,
               103, 155, 161, 163, 165, 166, 167, 168, 169, 175, 176, 246, 248,
               249, 250, 272, 288, 298, 299, 307, 308, 310, 311, 312, 313, 320,
               321, 323, 425, 426, 427),
    "aarch64": (39, 40, 41, 51, 89, 97, 104, 105, 106, 116, 117, 142, 198, 199,
                200, 201, 202, 203, 204, 205, 206, 207, 208, 209, 210, 211, 212,
                217, 218, 219, 224, 225, 241, 242, 243, 268, 269, 270, 271, 272,
                273, 280, 282, 294, 425, 426, 427),
}
#: ``AUDIT_ARCH_*`` from ``linux/audit.h``, compared with ``seccomp_data.arch``
#: so a foreign-ABI call (i386 or x32 on an x86_64 kernel) cannot slip past a
#: filter written for this ABI. Unknown architectures are denied too.
_AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}

CLONE_NEWUSER = 0x10000000
CLONE_NEWNET = 0x40000000
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_SECCOMP = 22
_SECCOMP_MODE_FILTER = 2
_SECCOMP_RET_ERRNO = 0x00050000
_SECCOMP_RET_ALLOW = 0x7FFF0000
_EPERM = 1
_BPF_LD, _BPF_W, _BPF_ABS = 0x00, 0x00, 0x20
_BPF_JMP, _BPF_JEQ, _BPF_K = 0x05, 0x10, 0x00
_BPF_JGE = 0x30
#: The x32 alias bit. A 64-bit syscall number with it set asks for the 32-bit
#: pointer ABI, whose numbers are the i386 ones: a filter written for the
#: 64-bit table would not recognise ``__X32_NR_socket`` and would allow it. The
#: audit architecture check catches it on a kernel that labels such a call as
#: another ABI; this catches it on one that does not.
_X32_ALIAS_BIT = 0x40000000
_BPF_RET = 0x06
#: ``seccomp_data``: ``{ nr, arch, instruction_pointer, args[6] }``.
_NR_OFFSET, _ARCH_OFFSET = 0, 4


class IsolationError(RuntimeError):
    """A declared limit cannot be enforced here, so nothing is executed."""


class _SockFilter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_ushort), ("jt", ctypes.c_ubyte),
                ("jf", ctypes.c_ubyte), ("k", ctypes.c_uint)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_uint), ("filter", ctypes.c_void_p)]


def _libc():
    """The process's own libc, or ``None`` when it cannot be reached."""
    try:
        return ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6",
                           use_errno=True)
    except OSError:
        return None


def status() -> dict:
    """What this host can enforce, and why not when it cannot.

    A capability report, not an attestation: whether the kernel lets this
    process create namespaces is only settled when :func:`enforce` tries it,
    and the child reports what it actually did in its result envelope.
    """
    system, machine = platform.system(), platform.machine()
    libc = _libc()
    reasons = []
    if system != "Linux":
        reasons.append(f"{system} is not Linux: no seccomp filter or namespace path here")
    if machine not in _DENY:
        reasons.append(f"no socket syscall table for {machine}")
    if libc is None:
        reasons.append("libc is not reachable through ctypes")
    else:
        for symbol in ("prctl", "unshare"):
            if not hasattr(libc, symbol):
                reasons.append(f"libc has no {symbol}()")
    limits = all(hasattr(resource, name)
                 for name in ("RLIMIT_AS", "RLIMIT_CPU", "RLIMIT_NPROC"))
    if not limits:
        reasons.append("this platform has no address-space, cpu or process rlimits")
    return {"linux": system == "Linux", "arch": machine, "network": not reasons,
            "limits": limits, "namespace": bool(libc is not None
                                                and hasattr(libc, "unshare")),
            "reasons": reasons}


def _deny_program(machine: str) -> tuple[list, ctypes.Array]:
    """The BPF filter for this ABI, and the array that must outlive it."""
    deny = _DENY[machine]
    prog = [_SockFilter(_BPF_LD | _BPF_W | _BPF_ABS, 0, 0, _ARCH_OFFSET),
            _SockFilter(_BPF_JMP | _BPF_JEQ | _BPF_K, 1, 0, _AUDIT_ARCH[machine]),
            _SockFilter(_BPF_RET | _BPF_K, 0, 0, _SECCOMP_RET_ERRNO | _EPERM),
            _SockFilter(_BPF_LD | _BPF_W | _BPF_ABS, 0, 0, _NR_OFFSET),
            # No ABI this SDK knows has a syscall number this large, so every
            # call reaching it is a foreign table: deny before the comparison.
            _SockFilter(_BPF_JMP | _BPF_JGE | _BPF_K, 0, 1, _X32_ALIAS_BIT),
            _SockFilter(_BPF_RET | _BPF_K, 0, 0, _SECCOMP_RET_ERRNO | _EPERM)]
    for number in deny:
        # Equal: fall through to the ERRNO return; otherwise skip over it.
        prog.append(_SockFilter(_BPF_JMP | _BPF_JEQ | _BPF_K, 0, 1, number))
        prog.append(_SockFilter(_BPF_RET | _BPF_K, 0, 0, _SECCOMP_RET_ERRNO | _EPERM))
    prog.append(_SockFilter(_BPF_RET | _BPF_K, 0, 0, _SECCOMP_RET_ALLOW))
    array = (_SockFilter * len(prog))(*prog)
    return prog, array


def _block_network(libc, machine: str) -> None:
    """Deny every socket call in this process, irreversibly."""
    prog, array = _deny_program(machine)
    if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise IsolationError(f"cannot set NO_NEW_PRIVS: errno {ctypes.get_errno()}")
    program = _SockFprog(len(prog), ctypes.addressof(array))
    if libc.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.byref(program),
                  0, 0) != 0:
        raise IsolationError(f"the kernel refused the seccomp filter: "
                             f"errno {ctypes.get_errno()}")


def _private_namespace(libc) -> str:
    """Move this process into its own user and network namespace.

    Returns ``"network"`` when the process is in a namespace with no
    interfaces of its own, and ``"none"`` when the kernel will not allow it --
    the seccomp filter is what the network declaration relies on either way.
    The uid and gid are read before ``unshare``: once the namespace exists the
    old numbers are no longer readable as ours.
    """
    uid, gid = os.getuid(), os.getgid()
    if libc.unshare(ctypes.c_int(CLONE_NEWUSER | CLONE_NEWNET)) != 0:
        return "none"
    try:
        # Denying setgroups is what lets an unprivileged process write
        # gid_map at all; the worker keeps a single mapped group.
        with open("/proc/self/setgroups", "w", encoding="ascii") as fh:
            fh.write("deny")
        with open("/proc/self/uid_map", "w", encoding="ascii") as fh:
            fh.write(f"0 {uid} 1\n")
        with open("/proc/self/gid_map", "w", encoding="ascii") as fh:
            fh.write(f"0 {gid} 1\n")
        os.setregid(0, 0)
        os.setreuid(0, 0)
    except OSError as exc:
        raise IsolationError(f"the namespace was created but its ids could not be "
                             f"mapped: {exc.strerror}") from exc
    return "network"


def _lower(rlimit, soft: int, hard: int | None = None) -> int:
    """Lower a resource limit's soft and hard ceiling together.

    Returns the soft ceiling actually applied, so the report tells the truth on
    a host that already runs inside a tighter container: a limit the host has
    already made smaller is never raised here.
    """
    _, inherited = resource.getrlimit(rlimit)
    wanted_soft, wanted_hard = soft, soft if hard is None else max(hard, soft)
    if inherited != resource.RLIM_INFINITY:
        wanted_soft, wanted_hard = min(wanted_soft, inherited), min(wanted_hard, inherited)
    wanted_hard = max(wanted_hard, wanted_soft)
    resource.setrlimit(rlimit, (wanted_soft, wanted_hard))
    return wanted_soft


def enforce(resources: dict) -> dict:
    """Apply a manifest's ``[resources]`` to this process and report how.

    Called by the worker child. Raises :class:`IsolationError` when a
    declaration cannot be honoured, before any package source is read.
    """
    machine = platform.machine()
    libc = _libc()
    if libc is None:
        raise IsolationError("libc is not reachable through ctypes")
    if resources.get("network") is not False:
        raise IsolationError("a worker may not ask for network access")
    if machine not in _DENY:
        raise IsolationError(f"no socket syscall table for {machine}")
    for name, rlimit in (("memory_bytes", resource.RLIMIT_AS),
                         ("cpu_millis", resource.RLIMIT_CPU),
                         ("processes", resource.RLIMIT_NPROC)):
        if not isinstance(resources.get(name), int) or resources[name] <= 0:
            raise IsolationError(f"{name} must be a positive number")
    # Address space first: it is the one limit that bounds this process while
    # the remaining calls are still being made.
    memory = _lower(resource.RLIMIT_AS, int(resources["memory_bytes"]))
    cpu_seconds = -(-int(resources["cpu_millis"]) // 1000) or 1
    # RLIMIT_CPU counts whole CPU seconds, so it is the child-side floor under
    # the parent's finer accounting: SIGXCPU at the budget, SIGKILL a second
    # later in case the extension installed a handler for the first.
    cpu = _lower(resource.RLIMIT_CPU, cpu_seconds, cpu_seconds + 1)
    # A core dump would write the worker's memory, which holds the payload the
    # caller handed it, to disk.
    _lower(resource.RLIMIT_CORE, 0)
    namespace = _private_namespace(libc)
    # With a namespace the process is uid 0 in a user namespace of its own, so
    # the limit counts only this worker and its children and the declaration
    # applies as written. Without one the kernel counts every task the account
    # runs, and ``process_offset`` -- measured before the worker was started --
    # makes room for exactly the share the package declared.
    declared = int(resources["processes"])
    processes = declared if namespace == "network" else \
        declared + int(resources.get("process_offset") or 0)
    nproc = _lower(resource.RLIMIT_NPROC, processes)
    _block_network(libc, machine)
    return {"memory_bytes": memory, "cpu_seconds": cpu, "processes": nproc,
            "network": "seccomp", "namespace": namespace}
