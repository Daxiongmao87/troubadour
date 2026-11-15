"""Host-side secret vault for the ``secret.exec`` agent tool (gh #1).

A single plaintext JSON file at the configured path (mode ``0600``) holds
named secrets. Values are stored in the clear: the enforced boundary is
agent-to-host, so the secret never leaves the host machine; encryption at
rest is a named follow-up, not shipped here.

The API is intentionally tiny:

* :meth:`Vault.list_meta` -> ``[{name, created_at}, ...]`` (names only)
* :meth:`Vault.add` -> store or overwrite a value
* :meth:`Vault.delete` -> ``bool``
* :meth:`Vault.get_value` -> ``Optional[str]`` (``None`` when unknown)

Every write is atomic: a ``0600`` temp file in the same directory is written
then :func:`os.replace`'d into place, so the vault is never left
partially written and never briefly exists at a wider mode than ``0600``.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

VaultEntry = dict[str, Any]


class Vault:
    """A named secret store backed by one ``0600`` JSON file."""

    def __init__(self, path: str) -> None:
        self.path = str(path)

    def _load(self) -> dict[str, VaultEntry]:
        """Read the vault, tolerating a missing or corrupt file."""
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict[str, VaultEntry]) -> None:
        """Write ``data`` atomically, the file at mode ``0600``.

        A temp file is created ``0600`` in the vault's directory and
        atomically :func:`os.replace`'d over the vault, so the on-disk
        vault is never briefly wider than ``0600`` and never half-written.
        """
        parent = Path(self.path).parent
        parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(parent), prefix=".vault-", suffix=".tmp")
        try:
            os.write(fd, json.dumps(data).encode("utf-8"))
            os.fchmod(fd, stat.S_IWRITE | stat.S_IREAD)
        finally:
            os.close(fd)
        os.replace(tmp, self.path)

    def list_meta(self) -> list[VaultEntry]:
        """Return ``[{"name", "created_at"}, ...]`` in insertion order.

        Never a value: only the name and its creation timestamp.
        """
        return [
            {"name": name, "created_at": item.get("created_at", 0)}
            for name, item in self._load().items()
        ]

    def add(self, name: str, value: str) -> None:
        """Create or overwrite the secret ``name`` with plaintext ``value``."""
        data = self._load()
        data[name] = {"value": value, "created_at": int(time.time())}
        self._save(data)

    def delete(self, name: str) -> bool:
        """Delete the secret ``name``; return ``False`` if it was unknown."""
        data = self._load()
        if name not in data:
            return False
        del data[name]
        self._save(data)
        return True

    def get_value(self, name: str) -> Optional[str]:
        """Return the plaintext value of ``name``, or ``None`` if unknown."""
        item = self._load().get(name)
        if item is None:
            return None
        return item.get("value")

    def has(self, name: str) -> bool:
        """Return ``True`` when a secret ``name`` exists (value unread)."""
        return name in self._load()
