"""Host-side secret vault for the ``secret.exec`` agent tool (gh #1).

One plaintext JSON file at the configured path (mode ``0600``) holds
named secrets, **namespaced by account id**: ``{"<user_id>": {"<name>":
{"value", "created_at"}}}``. Values are stored in the clear: the
enforced boundary is agent-to-host, so the secret never leaves the host
machine; encryption at rest is a named follow-up, not shipped here.

Accounts are this product's only security boundary, so every method
takes the account id first and can see nothing outside it. (Until audit
S-1 the file was one flat map: any account could list, overwrite and
delete every other account's secrets, and its agent could pipe another
account's token to a command by guessing the name.)

The API is intentionally tiny, all keyed by ``user_id``:

* :meth:`Vault.list_meta` -> ``[{name, created_at}, ...]`` (names only)
* :meth:`Vault.add` -> store or overwrite a value
* :meth:`Vault.delete` -> ``bool``
* :meth:`Vault.get_value` -> ``Optional[str]`` (``None`` when unknown)

Every write is a read-modify-write under one lock and lands atomically:
a ``0600`` temp file in the same directory is written then
:func:`os.replace`'d into place, so the vault is never left partially
written, never briefly wider than ``0600``, and two accounts writing at
once cannot lose each other's update.

A flat file from before the namespace is never served and never
dropped: ``legacy_owner`` (config ``TROUBADOUR_VAULT_LEGACY_OWNER``)
adopts it for that account; without one it is parked under the reserved
key ``"legacy"``, which no account id can equal.
"""
from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

VaultEntry = dict[str, Any]

#: Reserved namespace for a pre-scope flat file nobody has adopted.
LEGACY = "legacy"


def _is_flat(data: dict) -> bool:
    """True when ``data`` is the pre-namespace ``{name: entry}`` map.

    An entry there is ``{"value": <str>, "created_at": n}``; in the
    namespaced layout the value under an account key is itself a map of
    entries, so a *string* ``value`` is the discriminator (a secret that
    happens to be named ``value`` sits one level deeper and is a dict).
    """
    return any(isinstance(v, dict) and isinstance(v.get("value"), str)
               for v in data.values())


class Vault:
    """Named secrets per account, backed by one ``0600`` JSON file."""

    def __init__(self, path: str,
                 legacy_owner: Optional[int] = None) -> None:
        self.path = str(path)
        self._legacy_owner = legacy_owner
        self._lock = threading.Lock()

    def _load(self) -> dict[str, dict[str, VaultEntry]]:
        """Read the vault as ``{account: {name: entry}}``.

        Tolerates a missing or corrupt file (empty vault) and lifts a
        flat pre-namespace file into the layout on the way in.
        """
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}
        if not isinstance(data, dict):
            return {}
        if _is_flat(data):
            owner = (str(self._legacy_owner)
                     if self._legacy_owner is not None else LEGACY)
            return {owner: data}
        return data

    def _save(self, data: dict[str, dict[str, VaultEntry]]) -> None:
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

    def _mine(self, data: dict, user_id: int) -> dict[str, VaultEntry]:
        """The account's own map (a fresh one when it has none yet)."""
        return data.setdefault(str(int(user_id)), {})

    def list_meta(self, user_id: int) -> list[VaultEntry]:
        """Return ``[{"name", "created_at"}, ...]`` in insertion order.

        Never a value: only the name and its creation timestamp.
        """
        mine = self._load().get(str(int(user_id)), {})
        return [{"name": name, "created_at": item.get("created_at", 0)}
                for name, item in mine.items()]

    def add(self, user_id: int, name: str, value: str) -> None:
        """Create or overwrite the account's secret ``name``.

        A write carrying the value already stored is a no-op (#116):
        rewriting the entry only bumps ``created_at`` and rewrites
        the vault file for no change. A card retry after a failed
        final call used to rotate the vault entry again with the
        same value; a genuinely changed value still rotates, as it
        must — the comparison is against the value actually stored,
        so a rotation by another tab is never skipped over.
        """
        with self._lock:
            data = self._load()
            mine = self._mine(data, user_id)
            current = mine.get(name)
            if current is not None and current.get("value") == value:
                return
            mine[name] = {
                "value": value, "created_at": int(time.time())}
            self._save(data)

    def delete(self, user_id: int, name: str) -> bool:
        """Delete the account's secret; ``False`` if it had no such name."""
        with self._lock:
            data = self._load()
            mine = data.get(str(int(user_id)), {})
            if name not in mine:
                return False
            del mine[name]
            self._save(data)
            return True

    def get_value(self, user_id: int, name: str) -> Optional[str]:
        """Return the account's plaintext secret, or ``None`` if unknown."""
        item = self._load().get(str(int(user_id)), {}).get(name)
        if item is None:
            return None
        return item.get("value")

    def has(self, user_id: int, name: str) -> bool:
        """Return ``True`` when the account has ``name`` (value unread)."""
        return name in self._load().get(str(int(user_id)), {})
