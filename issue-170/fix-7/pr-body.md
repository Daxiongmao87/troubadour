## What changed

Three commits, one slice of #54: a staged extension package can now be run, once, in a process that is not the server.

- `agentcore/extension_isolation.py` -- the kernel primitives a worker applies to itself, in the child, before it reads a byte of package source: `RLIMIT_AS`, `RLIMIT_CPU`, `RLIMIT_NPROC`, `RLIMIT_CORE=0`, `PR_SET_NO_NEW_PRIVS`, a seccomp BPF filter, and a user + network namespace where the host permits an unprivileged one. `status()` says what the host can enforce and why not.
- `agentcore/extension_child.py` -- the worker entrypoint: standard library only, started `python -I -B`, hardens the process, then imports `call(payload)` from the package with the package directory *appended* to `sys.path` so an extension cannot shadow the standard library.
- `agentcore/extension_worker.py` -- the parent: revalidates the bytes, checks the capability pair, stages a private run directory, spawns with an environment it composed itself (`PATH`, `HOME`, `TMPDIR`), accounts cpu and processes over the whole process tree from `/proc`, enforces the wall clock, kills the process group and the tree and waits for it to stop, removes the directory, and returns one dict.
- `agentcore/extension_sdk.py` -- `unpack()` is public (metadata plus files of the exact bytes), so the worker stages what the SDK validated.
- The third commit is documentation: what a worker is actually given (the private run directory's contents, `PATH`/`HOME`/`TMPDIR` and nothing else but the interpreter's own `LC_CTYPE`), that all four `[resources]` declarations are required and that nothing caps how large one may be yet, why `cpu_millis` is fine-grained in the parent and coarse in the child, the keys of the `enforced` report and the fields `status()` answers, and the size of the deny list. It also corrects the limits ledger row, which had claimed an oversized declaration is refused at validation -- nothing refuses it.
- The seccomp filter denies two groups: every socket call (`socket` ... `setsockopt`, `accept4`, the `*mmsg` calls, `io_uring_*`) and every call that reaches past the process (`ptrace`, `process_vm_readv`, `process_vm_writev`, `kcmp`, `userfaultfd`, `perf_event_open`, `bpf`) or touches privileged machinery (modules, keyring, mounts, namespaces, reboot, kexec, swap, accounting, syslog). Numbers are read from the kernel's own per-ABI tables and the same 47 names are denied on x86_64 and aarch64; calls under another ABI's numbers, or carrying the x32 alias bit, are refused too.

Nothing here has a route, registers a tool, activates a package or records a grant: that is #171. Approval, audit, per-package cgroups, namespaced filesystem isolation and the emergency stop are #169.

## What it means for the product

A developer writes `extension.toml` plus a `def call(payload)` entrypoint; trusted server code can call it without untrusted source executing in the host process. The limits are the manifest's own `[resources]` declarations, and a host that cannot enforce one refuses the call instead of running the package unbounded.

It is not a filesystem or user boundary, and `SECURITY.md` and `docs/extension-sdk.md` say so plainly: the worker runs as the server's user, so anything that user can read is reachable -- the database file among it -- and the packages the server installed are importable. Closing that is #169's namespaced filesystem isolation.

## Limits

Per CONTRIBUTING, the evidence for every limit here:

- **No new `TROUBADOUR_*` setting.** Nothing for an operator to opt in to and nothing silently capped. Every budget a worker runs under is a declaration in the package's own manifest (`cpu_millis`, `memory_bytes`, `processes`, `seconds`, `network = false`), which `extension_sdk` already validates as mandatory: that is the requirement #170 itself names ("CPU/memory/network limits enforced"), and the values are the author's, not ours. A package that declares a budget the host cannot honour is refused rather than run wide open.
- `docs/generation-caps.md` gains one inventory row naming that declaration table and stating that the manifest, not the operator, sets it, classed as a security boundary.
- Three internal waits, each with its reason at its definition: `POLL_SECONDS` (the parent's sampling interval, not a budget -- the kernel's rlimits stop a worker between samples), `EXIT_DRAIN_SECONDS` (an extension may hand the result channel to a child of its own, so that wait is bounded by the declared wall clock), `SETTLE_SECONDS` (a pending `SIGKILL` needs a scheduler slot before `/proc` stops showing the process, so the parent waits rather than racing its own report; anything still running is named in the result's `leftover`).
- `docs_limits.py` still passes, which is the mechanical half of this rule.

Documentation touched: `docs/extension-sdk.md` (worker contract, the per-declaration semantics table, the denied calls, what is not isolated), `docs/architecture.md`, `docs/generation-caps.md`, `SECURITY.md`, `README.md`, `CHANGELOG.md` (Minor).

## Tested

- `python tests/test_extension_worker.py` -- 73 checks, all PASS. Each one asks the kernel rather than a mock: socket families and `io_uring` return `EPERM`; `/proc/net/dev` shows only `lo`; a declared 64 MiB stops an allocation while a smaller one succeeds; `RLIMIT_NPROC` refuses the 3rd fork of a declared 3; a busy extension is stopped at its cpu budget and the reason is `cpu-limit`; a sleeping one at its wall clock and its child is dead; `leftover` is empty; nothing of the environment crosses; the filter refuses `ptrace`/`process_vm_readv` on the server while the identical `ptrace` succeeds in a process the server did not bound; and a refusal leaves no marker file, so no process started.
- `python tests/test_extension_packages.py` -- 31 checks for the manifest and registry, unchanged.
- `python tests/test_docs_gate.py` -- 102 checks, the gate that reads the documentation this branch writes; `python scripts/check_docs.py` -- `TOTAL 6 FAIL 0`.
- `python tests/run_all.py --fast` -- 130 suites: 2913 PASS, 78 FAIL, 5 SKIP. All 11 failing suites fail identically on a pristine copy of `main` in this container (it has no working model endpoint or sandbox container for them); nothing that passes on `main` fails here. The same suite set also ran with my suite under 6-way load, and the whole suite passes there too.
- `ruff check --select E9,F server agentcore sandboxctl scripts tests`, `python -m compileall -q ...`, `python scripts/check_docs.py`, `python tests/test_file_sizes.py`, `bandit -r server agentcore sandboxctl scripts -ll` -- clean; bandit reports 0 findings at medium or above on this branch and on `main`, so no new finding.
- `python scripts/doc_impact.py` and `python scripts/pr_title.py --issue 170` -- both pass; the title is below.
