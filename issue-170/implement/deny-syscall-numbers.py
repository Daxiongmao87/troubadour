#!/usr/bin/env python3
"""The worker's denied syscalls, with their numbers read from the kernel headers.

    python3 deny_tables.py

Two ABIs are supported, and each has its own syscall numbering: x86_64 keeps its
table in ``asm/unistd_64.h``, while aarch64 uses the kernel's asm-generic table.
The generator denies the same *names* on both and prints the numbers each ABI
uses, which is the check that a number was read from the right table -- the
mistake it catches is denying 102 on x86_64 because some other ABI calls that
number ``socketcall``, when on x86_64 102 is ``getuid``.
"""
import re

def table(path):
    out = {}
    for line in open(path, encoding="utf-8"):
        m = re.match(r"#define\s+__NR_([a-z_0-9]+)\s+(\d+)\b", line)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out

X86 = table("/usr/include/x86_64-linux-gnu/asm/unistd_64.h")
GEN = table("/usr/include/asm-generic/unistd.h")
NETWORK = ["socket", "socketpair", "bind", "connect", "listen", "accept", "accept4",
           "sendto", "sendmsg", "sendmmsg", "recvfrom", "recvmsg", "recvmmsg",
           "shutdown", "getsockname", "getpeername", "getsockopt", "setsockopt",
           "io_uring_setup", "io_uring_enter", "io_uring_register"]
ESCAPE = ["ptrace", "process_vm_readv", "process_vm_writev", "kcmp", "userfaultfd",
          "bpf", "perf_event_open", "unshare", "setns", "mount", "umount2",
          "pivot_root", "chroot", "init_module", "finit_module", "delete_module",
          "kexec_load", "kexec_file_load", "reboot", "syslog", "swapon", "swapoff",
          "acct", "add_key", "request_key", "keyctl"]
for label, names in (("network", NETWORK), ("escape", ESCAPE)):
    print(f"\n# {label}")
    missing = [n for n in names if n not in X86 or n not in GEN]
    assert not missing, f"missing on one ABI: {missing}"
    x86 = tuple(sorted(X86[n] for n in names))
    arm = tuple(sorted(GEN[n] for n in names))
    print("x86_64 ", x86)
    print("aarch64", arm)
    print("names  ", [n for n in names])
    print(f"# {label} x86={len(x86)} arm={len(arm)}")
x86_all = tuple(sorted(X86[n] for n in NETWORK + ESCAPE))
arm_all = tuple(sorted(GEN[n] for n in NETWORK + ESCAPE))
print("\n# both tables merged, as the module keeps them")
print('_DENY = {')
print(f'    "x86_64": {x86_all},')
print(f'    "aarch64": {arm_all},')
print("}")
