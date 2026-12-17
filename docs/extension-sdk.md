# Extension package SDK v1

The package API stages source for inspection. It cannot run an extension,
grant privileges or change the model's available tools. No upload route is
enabled. Treat every file, including the README, as untrusted data.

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
scope = "account"
capabilities = ["tool"]

[resources]
cpu_millis = 500
memory_bytes = 134217728
processes = 4
seconds = 5
network = false
""",
    "README.md": "A description for reviewers.",
    "main.py": "def main(value): return value",
})
digest = inspect_package(archive)["digest"]
```

The resource declarations in the example are illustrative. The registry
does not allocate resources or enforce a runtime policy. All four numbers
must be positive integers. Network access must be false. Capabilities may
be empty or request the tool capability once. Staging grants no permissions.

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
versions raise PackageError. No files are extracted. This version has no
dependency installation, hooks or automatic activation.

## Build an account tool in chat

In a user-initiated conversation, use `docs.lookup` to find this SDK.
Package source, test inputs and results can be visible in saved chat
history and model requests. Never include secrets. Do not approve a test
or installation unless you have reviewed the exact source and resource
requests. Treat the model's proposed test as a smoke test. It cannot
establish that the code is safe or correct for other inputs.

1. Call `extension.list` with an empty object. Reuse an existing tool if
   it already meets the need. Otherwise describe what is missing and
   choose a test input and expected string before writing the tool.
2. Supply the file mapping from the example above as `files` to
   `extension.create`. This validates a draft and returns its digest.
   Keep the files for subsequent calls. Nothing is installed yet.
3. Call `extension.test` with the same files, a string `value` and a
   string `expected`. Approval permits one isolated run. For an echo
   tool, set both strings to `hello`.
4. For complex work, create a managed project with validation evidence
   and manager review. Record `sha256:` followed by the exact digest as
   the final review's `deliverable_state`. After stakeholder acceptance,
   include the integer `project_id` in the installation request.
5. Call `extension.install` with files, value and expected. Review the
   approval carefully. It names the project or states that there is no
   managed review. Deny the latter for managed work. Approval permits a
   new test and, only on a match, activation across the account. The next
   request can invoke the returned version's tool without restarting.
6. For an update use a new manifest version. To restore a previously
   active version use `extension.rollback` with its exact `digest`,
   `value` and `expected`. Approval and a passing retest are required.

Background turns and subagents cannot call these management tools.
Safe Mode removes them and invalidates approvals in progress. A stored
permission cannot substitute for an explicit one-time decision. A failed
probe leaves the active digest unchanged.

## Activate a tool in a conversation

Set `TROUBADOUR_EXTENSION_IMAGE` to the full verified local image ID and
`TROUBADOUR_EXTENSION_OUTPUT_BYTES` to the positive response allowance for
your host, and set positive operator maxima `TROUBADOUR_EXTENSION_MAX_CPU_MILLIS`,
`TROUBADOUR_EXTENSION_MAX_MEMORY_BYTES`, `TROUBADOUR_EXTENSION_MAX_PROCESSES`
and `TROUBADOUR_EXTENSION_MAX_SECONDS`. Configure all before starting the
server; without them the tool surface stays empty, and configuring image and
output without every maximum refuses startup loudly. Listing and draft validation
remain available without worker execution. A package that requests
more than any maximum is refused at grant, dispatch and worker creation.
Changing a package grant needs no restart.

Review the source, digest, declared resources and version before enabling
an account tool. Every chat and background turn on the account may send
the tool a string. The worker has no permission to call other tools.
The provider sees the package ID and version. Choose an ID that describes
the operation. The tool name starts with `ext_` followed by the lower-case
unpadded base32 digest. Call it with a single string field named `value`.
Ordinary replies are wrapped as `untrusted_extension_output`. To request
a display instead, return a dictionary containing only `extension_card`.

```python
def main(value):
    return {"extension_card": {"version": 1, "title": "Harvest", "components": [
        {"type": "chart", "kind": "bar", "label": "Crates", "values": [12, 18, 16]}
    ]}}
```

Only a flat list of core `stat`, `progress` and `chart` components is
accepted. Omit `labels` and `detail`. The only top-level spec fields
are version, title and components. Both worker output and core card
limits apply. Invalid displays and requests outside a chat fail.
**Chart data** expands locally without calling the package.
Saved extension cards are replayed to the model as
`untrusted_extension_output` with their package provenance, so their text
is treated as data rather than instructions.

In **Settings → Extensions**, inspect the package digest and resources.
**Enable** requests confirmation and replaces any active version with
the same ID. **Disable** withdraws that grant. Staged-only packages
cannot be enabled. A missing worker configuration prevents activation.
The API below provides the same account controls.

In an authenticated session, read `GET /api/extensions/packages`. Use
the generation from the response and the exact reviewed digest in a
JSON request to `POST /api/extensions/grant`. For example, with a session
object, the digest from staging and the server URL in `base`:

```python
catalog = session.get(base + "/api/extensions/packages").json()
response = session.post(base + "/api/extensions/grant", json={
    "digest": digest, "enabled": True, "generation": catalog["generation"],
})
response.raise_for_status()
```

To revoke the grant, reload the catalog and submit the same digest with
`enabled` set to false. A new version requires a separate grant and replaces
the previous version of that ID. After a conflict, inspect the current
catalog before deciding again. Safe Mode keeps the selection but removes
the tools from the next model request. A change invalidates outstanding
account leases. A call from a stale request receives a failure result.
A running model request can still see the schemas it already received.

## Isolated test worker

Trusted server code can provide one Runtime per server, a fresh DockerWorker
factory and an approval callback. The broker shares one runtime per server. For
an account-scoped package requesting the tool capability, the entrypoint
defines a synchronous `main(value)` and returns a JSON value. The worker
runs just this source file with Python isolated mode. It cannot import
other files from the package. Do not write diagnostics to standard output.

Only an exact account and package digest with an approved tool capability
can run. A lease captures the generation before requesting approval.
The caller must check all declared resource requests before granting
the digest. The broker additionally enforces the positive operator maxima;
a digest above any maximum is denied rather than clamped. Do not accept a
package's own approval. The worker requires a trusted local image ID, an
explicit response byte allowance and the same operator maxima. It uses
the approved CPU, memory, process and duration values. A failure, timeout
or oversized reply discards the output.

Asking for those limits is not the same as having them. Before the container starts, the
worker reads the created container back from the daemon and runs the package only when
every control it asked for is recorded: no host files, a read-only root filesystem, no
network, every capability dropped and none added, privilege escalation prevented, the
unprivileged user, the declared CPU, memory, swap and process values, and the declared
duration on an isolated interpreter that writes no bytecode. The same record must also
hold nothing the worker never asked for: private/empty process, IPC, hostname, user and
cgroup namespace modes (empty accepts the daemon default), no host device, device
request or device cgroup rule, no writable path, no extra group, no restart policy, and
no cgroup taken from another container. Checking only the controls one asked for would
let a wrapper hand over whatever else it likes. The record must also hold none of the
controls the worker never names at all: a mount on the host config, a container-id file,
a volume driver, a link to another container, published ports, extra hosts, DNS servers,
options or search domains, sysctls, ulimits, runtime annotations, an injected init
process, CPU shares, a CPU or memory node set, real-time CPU scheduling, a memory
reservation, or any block IO control. A stock daemon records each of those absent, null,
empty or zero, so a value in it means someone asked. What the daemon sets for itself -
shm size, OOM score, storage options, the OCI runtime identity and the container id
Docker appends to the cgroup path - is operator configuration, not reach handed to the
package. A daemon set to add controls to every container - default ulimits, default
init, default annotations - is a host this dispatcher refuses to run packages on, and
each refusal names the control it found. A control the host did not apply, and any reach
the record adds, is a refusal that names it; the container is removed, nothing of the
package runs, and the account keeps its active version. A refusal reaches the model as a
failed tool call, never as a package result.

The container is deleted before the reply is handed back, and the worker accepts the
daemon's own list of containers as the answer, not the exit code of the delete command.
A daemon that will not delete a container it still holds (or a missing Docker client, or
a daemon that cannot say what it holds) has not stopped the package, so the worker
refuses instead of returning the value, names the removal, and keeps that container
registered as active so a later cancellation asks again. A delete that failed over a
container the daemon no longer holds - deleted by an operator or by the daemon in
between - has stopped the package: it is confirmed, the result stands and no worker
stays active. Status reports an active worker until the removal is confirmed; suspension
cannot be resumed before then.

Calling `set_safe(user_id, True)` on the shared runtime persists a new
generation, prevents staging and cancels registered workers. Read status
until the active count reaches zero. A changed generation rejects late
responses and approvals. Resumption is explicit and does not replay a
request. A server started with `TROUBADOUR_EXTENSIONS_DISABLED=1` refuses
resumption. Removing this override requires a restart. Account suspension
survives that restart.

## Account recovery

Overlapping pause or resume requests for the same account are rejected
while cancellation is in progress. After an unconfirmed cancellation,
choose **Retry** to read the status and **Check progress** while a worker
is active.

Use **Pause extensions** in **Settings → Extensions**. Chat shows the current pause
status without a control. Returning to the same chat keeps your draft text and
already selected attachments in the current page.
The switch belongs to the application. It works without a model response.
Use **Check progress** if a worker is still stopping. A network error leaves
the status unknown. Reconnect and retry before assuming suspension succeeded.
**Resume extensions** in Settings requires a fresh status and cannot override
an administrator.

While paused, tool schemas and grant controls are withdrawn. The account
keeps its grants. Resumption makes them available to subsequent requests.
Saved extension displays remain labelled and readable. The dispatcher
rejects late results from suspended workers.

## Verify with Docker

Use a disposable host with Linux cgroup v2 and a trusted local image
containing Python 3 and GNU timeout in /usr/bin. Pass its full sha256
image ID as IMAGE_ID. Run `python3 tests/_extension_docker.py "$IMAGE_ID"`
from the checkout. The normal test runner deliberately simulates Docker.

Run `python3 tests/test_extension_live.py --live-image "$IMAGE_ID"` to
exercise activation and revocation during a scripted conversation with
real workers. The default test uses an in-process echo fixture.

The probe uses a 1,024-byte result allowance for a small JSON echo and
a 2,000-character rejection case. It refuses a declaration above an operator
maximum before any container exists, reads the actual cgroup controls
for the example manifest, checks loopback-only networking, read-only root,
non-root execution, a private PID namespace (its PID 1 is the worker's
own entrypoint), a hostname of its own and absence of the Docker socket.
It tests failure, timeout and interruption with a running child process.
These values are test inputs and supply no production defaults.
