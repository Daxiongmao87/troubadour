# Extension package SDK v1

This Python API stages source for inspection and runs one staged package in a
worker process of its own. It cannot activate an extension, grant privileges or
change the tools the model is offered. No upload route is enabled, and no route
calls the worker yet either. Treat every file, including the README, as
untrusted data.

## Create a package

Supply a mapping of relative names to UTF-8 text. Include extension.toml,
README.md and a Python entrypoint. A minimal example follows.

```python
from agentcore.extension_sdk import inspect_package, package

archive = package({
    "extension.toml": """
id = "demo.echo"
version = "1.0.0"
sdk = 1
entrypoint = "main.py"
scope = "chat"
capabilities = ["tool"]

[resources]
cpu_millis = 500
memory_bytes = 134217728
processes = 4
seconds = 5
network = false
""",
    "README.md": "A description for reviewers.",
    "main.py": "def call(payload): return payload",
})
digest = inspect_package(archive)["digest"]
```

Every resource declaration must be a positive integer and network access must
be false; a manifest that asks for anything else fails validation. A worker
enforces them as described below. Capabilities may be empty or request the tool
capability once. Nothing grants it.

Use a dot-separated ID with at least two lower-case components. Each
starts with a letter and can contain digits and hyphens. The version is
three decimal components without redundant leading zeros. Scopes are
session, chat, project and account. Other fields and SDK versions fail
validation. File names use ASCII letters, digits, underscores, dots and
hyphens. Each component starts with a letter, digit or underscore and
cannot end with a dot. Use forward slashes between components.

## Stage and export

In trusted server code, use the authenticated account ID with a Store.

```python
metadata = store.extension_import(user_id, archive)
assert metadata["granted"] == []
assert store.extension_export(user_id, digest) == archive
versions = store.extension_versions(user_id)
```

The SDK emits compact UTF-8 JSON with sorted keys. Import requires these
exact bytes. Keep the original for export. A repeated import is idempotent.
Change the version before changing any file. Each version is independent.
The SHA-256 digest identifies the bytes, without authenticating the author.
An unknown or foreign digest returns None. Invalid packages and conflicting
versions raise PackageError. Staging extracts nothing, imports nothing and
installs nothing.

## Run a package in a worker

`agentcore.extension_worker.run` takes the exact package bytes and calls the
entrypoint's `call(payload)` function once, in a second process.

```python
from agentcore import extension_worker

result = extension_worker.run(archive, payload={"text": "hi"},
                              expect_digest=digest)
if result["ok"]:
    print(result["result"])
else:
    print(result["error"], result["log"])
```

The package is written to a private directory that is removed when the call
returns: `package/` with the manifest and the entrypoint, `instruction.json`
holding the payload, and `worker.log`. That directory is the worker's home and
its working directory; the only variables the worker is given are `PATH` (the
standard system path), `HOME` and `TMPDIR`, plus `LC_CTYPE`, which the
interpreter writes into its own environment. The worker imports the entrypoint
from `package/`; only the extension's own directory is on its import path after
the standard library -- appended, so a file named `json.py` in a package cannot
shadow the standard library -- and the extension's top-level code runs after
the limits below are already in place. `payload` is any JSON value and the
return must be JSON data. The result carries `ok`, `result`, `error`,
`exit_code`, `enforced`, `cpu_millis`, `processes`, `elapsed_millis`,
`leftover` -- the ids of its processes still running when the call returned,
which is none once the parent has waited the killed tree out -- and `log`, the
whole of what the worker printed. Pass the digest an approval covered as
`expect_digest` and a package that differs by one byte is refused before
anything starts.

All four are required, as positive whole numbers, next to `network = false`; a
manifest without them does not import. Nothing caps how large an account may
declare one yet -- the operator's ceiling belongs to #169's approval store and
cgroup -- and a declaration the host cannot honour stops the call rather than
running the package without it. `cpu_millis` reaches the kernel as whole seconds
of `RLIMIT_CPU`, rounded up with a one second floor, which is why a declaration
under 1000 ms is bounded finely by the parent and coarsely by the child.

What the declarations mean, and how each is enforced:

| Declaration | Means | Enforced by |
|---|---|---|
| `cpu_millis` | CPU milliseconds for the worker's whole process tree | the parent's accounting of the tree, plus `RLIMIT_CPU` on every process in it |
| `memory_bytes` | the worker's address space ceiling | `RLIMIT_AS`; an extension that passes it gets `MemoryError` and the result says `memory` |
| `processes` | how many processes the worker may have at once, itself included | `RLIMIT_NPROC`, and the parent stops a tree that grows past it |
| `seconds` | wall clock for the one call | the parent, which kills the process group |
| `network` | must be `false` | a seccomp filter that denies every socket call, whatever number or ABI it arrives under, and `io_uring`, plus a network namespace of its own when the host allows one |

A limit the extension ran into is a result, not an exception: `ok` is false and
`error["kind"]` is `cpu-limit`, `memory`, `time-limit`, `process-limit`,
`extension-error`, `entry`, `result`, `crash` or `isolation`. The `enforced`
report says how each limit was applied -- `memory_bytes`, `cpu_seconds`,
`processes`, `network`, `namespace`, `wall_clock`, `cpu_accounting`,
`process_accounting` -- so a caller can see that the kernel, not a promise, drew
the boundary. A stopped tree is waited for rather than walked away from: the
parent kills every process it has seen and holds the call open until none of
them runs, so an extension cannot survive its own call as a background process.

A host that cannot enforce the limits -- no Linux seccomp, no syscall table for
its architecture -- reports it through `extension_worker.status()`, which
answers `linux`, `arch`, `limits`, `network`, `namespace` and `reasons`: what
can be enforced here, and in the same words the refusal uses, what cannot.
`run` refuses to start a package on such a host at all rather than running it
unbounded.

The same filter also denies the calls a process uses to reach past its own
boundary, so an extension cannot use its worker as a foothold: `ptrace`,
`process_vm_readv` and `process_vm_writev` (read or write another process's
memory), `kcmp`, `userfaultfd`, `perf_event_open` and `bpf`, and the privileged
machinery -- kernel modules, the keyring, mounts, namespaces, reboot, kexec,
swap, process accounting and the syslog ring. Forty-seven names in all,
numbered from each supported architecture's own syscall table, and the filter
also refuses any number at or past the x32 alias bit, so a call cannot arrive
under an ABI the filter was not written for. They are refused with `EPERM`
whatever the target, so an extension that tries one sees a plain permission
error in its own result rather than a mystery. Reading its own memory is
unaffected: an ordinary dereference is not a syscall. None of this changes what
the worker can read on disk, which is the boundary described below.

## Permissions

Running an entrypoint needs no capability. A capability is a privilege the
account gives a package, and SDK v1 has one: `tool`, which #171 will need before
a call may register a tool.

```python
from agentcore import extension_worker

extension_worker.authorize(metadata, granted=["tool"], requires="tool")
```

`authorize` refuses a call whose capability the manifest did not declare, and
refuses a grant for a capability the manifest did not ask for, so a stale
approval cannot hand a package authority it never requested. `run` calls it
before anything is spawned: a denied package never starts a process. Staging
grants nothing; the registry's `granted` list is always empty, and nothing in
the product records a grant yet. #169 owns approval and the emergency stop,
#171 owns registration and activation, #172 the agent's lifecycle management and
#173 the management UI.

## What a worker does not isolate

The worker has no network, no inherited environment, no credentials, no handle
on the store or a session, and no privileges the caller did not hand it. It
does not have a filesystem or user boundary: it runs as the server's own user
and can read what that user can read -- the database file among it -- and its
own HOME is a fresh directory rather than the account's. It runs the same
interpreter as the server, so the packages the server installed are importable,
and so is the server's own code wherever those paths expose it. Treat a worker
as containment for a package whose bytes an account staged and an operator
trusts, not as a jail for arbitrary code: namespaced filesystem isolation,
cgroups per package, approval, audit and the emergency stop are #169.
