"""Portable text-only extension packages. Inspect without loading Python source."""
import hashlib
import json
import re
import tomllib

SDK_VERSION = 1
_FIELDS = {"id", "version", "sdk", "entrypoint", "scope", "capabilities", "resources"}
_RESOURCES = {"cpu_millis", "memory_bytes", "processes", "seconds"}


class PackageError(ValueError):
    """The package cannot be staged."""


def _unique(items):
    result = {}
    for name, value in items:
        if name in result:
            raise PackageError("Duplicate file")
        result[name] = value
    return result


def _manifest(files):
    if not isinstance(files, dict) or not {"extension.toml", "README.md"} <= files.keys():
        raise PackageError("Include extension.toml and README.md")
    paths = set()
    for path, text in files.items():
        if not isinstance(path, str) or not isinstance(text, str) or "\0" in text:
            raise PackageError("Expected text files")
        if any(not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part) or part.endswith(".")
               for part in path.split("/")):
            raise PackageError("Invalid package path")
        if path.lower() in paths:
            raise PackageError("Ambiguous file name")
        paths.add(path.lower())
    for path in paths:
        parts = path.split("/")
        if any("/".join(parts[:i]) in paths for i in range(1, len(parts))):
            raise PackageError("File used as folder")
    try:
        m = tomllib.loads(files["extension.toml"])
    except (ValueError, RecursionError) as exc:
        raise PackageError("Invalid extension.toml") from exc
    if set(m) != _FIELDS or type(m["sdk"]) is not int or m["sdk"] != SDK_VERSION:
        raise PackageError("Unsupported SDK or fields")
    if not all(isinstance(m[k], str) for k in ("id", "version", "entrypoint", "scope")):
        raise PackageError("Invalid field type")
    if not re.fullmatch(r"[a-z][a-z0-9-]*(?:[.][a-z][a-z0-9-]*)+", m["id"]):
        raise PackageError("Expected a namespaced extension ID")
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:[.](?:0|[1-9][0-9]*)){2}", m["version"]):
        raise PackageError("Expected a numeric release version")
    if not m["entrypoint"].endswith(".py") or m["entrypoint"] not in files:
        raise PackageError("Missing Python entrypoint")
    if m["scope"] not in ("session", "chat", "project", "account"):
        raise PackageError("Unknown extension scope")
    caps = m["capabilities"]
    if not isinstance(caps, list) or caps not in ([], ["tool"]):
        raise PackageError("Unsupported capability declaration")
    limits = m["resources"]
    if (not isinstance(limits, dict) or set(limits) != _RESOURCES | {"network"}
            or limits["network"] is not False
            or any(type(limits[k]) is not int or limits[k] <= 0 for k in _RESOURCES)):
        raise PackageError("Require positive resource declarations and network disabled")
    return m


def package(files):
    """Encode a mapping of package-relative paths to UTF-8 source text."""
    _manifest(files)
    try:
        return json.dumps(files, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    except UnicodeError as exc:
        raise PackageError("Invalid Unicode") from exc


def inspect_package(data, resource_caps=None):
    """Return validated metadata for the exact bytes an approval would cover."""
    if not isinstance(data, bytes):
        raise PackageError("Expected package bytes")
    try:
        files = json.loads(data.decode(), object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise PackageError("Invalid package encoding") from exc
    if package(files) != data:
        raise PackageError("Use the SDK package encoding")
    meta = _manifest(files)
    if resource_caps is not None:
        if (not isinstance(resource_caps, dict) or set(resource_caps) != _RESOURCES
                or any(type(resource_caps[k]) is not int or resource_caps[k] <= 0
                       for k in _RESOURCES)):
            raise PackageError("Invalid operator resource maxima")
        for key in sorted(_RESOURCES):
            if meta["resources"][key] > resource_caps[key]:
                raise PackageError(f"Requested {key} exceeds the operator maximum")
    return dict(meta, digest=hashlib.sha256(data).hexdigest(), granted=[])
