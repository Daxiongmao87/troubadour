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
    "main.py": "def echo(value): return value",
})
digest = inspect_package(archive)["digest"]
```

The resource declarations in the example are illustrative. The registry
does not allocate resources or enforce a runtime policy. All four numbers
must be positive integers. Network access must be false. Capabilities may
be empty or request the tool capability once. Nothing grants it.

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

## Isolated test worker

Trusted server code can provide one Runtime per server, a fresh DockerWorker
factory and an approval callback. No chat tool invokes this path yet. For
an account-scoped package requesting the tool capability, the entrypoint
defines a synchronous `main(value)` and returns a JSON value. The worker
runs just this source file with Python isolated mode. It cannot import
other files from the package. Do not write diagnostics to standard output.

Only an exact account and package digest with an approved tool capability
can run. A lease captures the generation before requesting approval.
The caller must check all declared resource requests before granting
the digest. Do not accept a package's own approval. The worker requires
a trusted local image ID and an explicit response byte allowance. It uses
the approved CPU, memory, process and duration values. A failure, timeout
or oversized reply discards the output.

Calling `set_safe(user_id, True)` on the shared runtime persists a new
generation, prevents staging and cancels registered workers. Read status
until the active count reaches zero. A changed generation rejects late
responses and approvals. Resumption is explicit and does not replay a
request. A server started with `TROUBADOUR_EXTENSIONS_DISABLED=1` refuses
resumption. Removing this override requires a restart. Account suspension
survives that restart. Extension-contributed tools are named `ext_` followed
by the lowercase unpadded base32 of the package SHA-256 digest (52
characters); the chat activity labels a matching saved tool result.

## Account recovery

Overlapping pause or resume requests for the same account are rejected
while cancellation is in progress. After an unconfirmed cancellation,
choose **Retry** to read the status and **Check progress** while a worker
is active. A prior extension result in the activity details is labelled
**Saved extension output**. Expanding it never runs the tool again.

Use **Pause extensions** below the chat box or in **Settings → Extensions**.
The switch belongs to the application. It works without a model response.
Use **Check progress** if a worker is still stopping. A network error leaves
the status unknown. Reconnect and retry before assuming suspension succeeded.
Choose **Manage** from paused chat to reach Settings. **Resume extensions**
requires a fresh status and cannot override an administrator.

This release has no live extension schemas or contributed controls to
withdraw. The interface never grants execution rights. Previous chat
messages stay visible. The dispatcher discards any late result.

## Verify with Docker

Use a disposable host with Linux cgroup v2 and a trusted local image
containing Python 3 and GNU timeout in /usr/bin. Pass its full sha256
image ID as IMAGE_ID. Run `python3 tests/_extension_docker.py "$IMAGE_ID"`
from the checkout. The normal test runner deliberately simulates Docker.

The probe uses a 1,024-byte result allowance for a small JSON echo and
a 2,000-character rejection case. It reads the actual cgroup controls
for the example manifest, checks loopback-only networking, read-only root,
non-root execution and absence of the Docker socket. It tests failure,
timeout and interruption with a running child process. These values are
test inputs and supply no production defaults.
