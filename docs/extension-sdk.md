# Extension package SDK v1

This Python API stages source for inspection. It cannot run an extension,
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
dependency installation, hooks, worker execution or activation.
