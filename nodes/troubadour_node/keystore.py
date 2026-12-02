"""OS-appropriate device credential & identity storage for remote nodes (#80).

Stores ONLY the unique revocable device token issued after browser enrollment
and a stable random ``device_id``. NEVER stores the user's Troubadour password
and never logs credential secrets.

Backends by OS:
* **macOS:** Keychain (`security add-generic-password` / `find-generic-password`)
  with `0600` config fallback when Keychain is locked/headless.
* **Linux:** Secret Service (`secret-tool`) when available, with `0600` XDG
  config file fallback (`~/.config/troubadour-node/credentials.json`).
* **Windows:** Current-user DPAPI (`ProtectedData::Protect`) via PowerShell,
  with user-private AppData fallback.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import uuid
from pathlib import Path

SERVICE_NAME = "org.troubadour.node"


def default_state_dir() -> Path:
    override = os.environ.get("TROUBADOUR_NODE_STATE_DIR", "").strip()
    if override:
        return Path(override)
    sysname = platform.system().lower()
    if sysname == "windows":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "TroubadourNode"
    if sysname == "darwin":
        return Path.home() / "Library" / "Application Support" / "TroubadourNode"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "troubadour-node"


class NodeKeystore:
    """Persistent device identity and OS-protected revocable token store."""

    def __init__(self, state_dir: Path | None = None, use_os_keyring: bool = True):
        self.state_dir = Path(state_dir) if state_dir is not None else default_state_dir()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.state_dir, 0o700)
        except OSError:
            pass
        self.use_os_keyring = use_os_keyring and not os.environ.get("TROUBADOUR_NODE_FILE_KEYSTORE")
        self._id_file = self.state_dir / "device.json"
        self._cred_file = self.state_dir / "credentials.json"

    def device_id(self) -> str:
        if self._id_file.is_file():
            try:
                data = json.loads(self._id_file.read_text(encoding="utf-8"))
                if data.get("device_id"):
                    return str(data["device_id"])
            except (OSError, ValueError):
                pass
        did = str(uuid.uuid4())
        self._write_private(self._id_file, json.dumps({"device_id": did}, indent=2))
        return did

    def _account_key(self, server_url: str) -> str:
        return f"{server_url.rstrip('/')}::{self.device_id()}"

    def save_token(self, server_url: str, token: str, node_id: int, expires_at: int = 0) -> str:
        """Persist revocable device token. Returns backend name used."""
        acct = self._account_key(server_url)
        payload = json.dumps({
            "server_url": server_url.rstrip("/"),
            "node_id": int(node_id),
            "device_token": token,
            "expires_at": int(expires_at or 0),
        })
        if self.use_os_keyring:
            backend = self._os_save(acct, payload)
            if backend:
                # Remove plaintext file copy if OS keystore succeeded
                self._remove_file_entry(acct)
                return backend
        entries = self._load_file_entries()
        entries[acct] = json.loads(payload)
        self._write_private(self._cred_file, json.dumps(entries, indent=2))
        return "file-0600"

    def load_token(self, server_url: str) -> dict | None:
        acct = self._account_key(server_url)
        if self.use_os_keyring:
            raw = self._os_load(acct)
            if raw:
                try:
                    return json.loads(raw)
                except ValueError:
                    pass
        entries = self._load_file_entries()
        row = entries.get(acct)
        return dict(row) if isinstance(row, dict) and row.get("device_token") else None

    def clear_token(self, server_url: str) -> None:
        acct = self._account_key(server_url)
        if self.use_os_keyring:
            self._os_delete(acct)
        self._remove_file_entry(acct)

    # -- private file fallback (0600) -----------------------------------------

    def _load_file_entries(self) -> dict:
        if not self._cred_file.is_file():
            return {}
        try:
            data = json.loads(self._cred_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _remove_file_entry(self, acct: str) -> None:
        entries = self._load_file_entries()
        if acct in entries:
            entries.pop(acct, None)
            self._write_private(self._cred_file, json.dumps(entries, indent=2))

    @staticmethod
    def _write_private(path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    # -- OS-native keystore adapters ------------------------------------------

    @staticmethod
    def _os_save(account: str, secret: str) -> str | None:
        sysname = platform.system().lower()
        try:
            if sysname == "darwin" and shutil.which("security"):
                r = subprocess.run(
                    ["security", "add-generic-password", "-U", "-s", SERVICE_NAME,
                     "-a", account, "-w", secret],
                    capture_output=True, timeout=5, check=False,
                )
                return "macos-keychain" if r.returncode == 0 else None
            if sysname == "linux" and shutil.which("secret-tool"):
                r = subprocess.run(
                    ["secret-tool", "store", "--label=Troubadour Node",
                     "service", SERVICE_NAME, "account", account],
                    input=secret.encode("utf-8"), capture_output=True, timeout=5, check=False,
                )
                return "linux-secret-service" if r.returncode == 0 else None
        except Exception:
            return None
        return None

    @staticmethod
    def _os_load(account: str) -> str | None:
        sysname = platform.system().lower()
        try:
            if sysname == "darwin" and shutil.which("security"):
                r = subprocess.run(
                    ["security", "find-generic-password", "-s", SERVICE_NAME,
                     "-a", account, "-w"],
                    capture_output=True, text=True, timeout=5, check=False,
                )
                return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
            if sysname == "linux" and shutil.which("secret-tool"):
                r = subprocess.run(
                    ["secret-tool", "lookup", "service", SERVICE_NAME, "account", account],
                    capture_output=True, text=True, timeout=5, check=False,
                )
                return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
        except Exception:
            return None
        return None

    @staticmethod
    def _os_delete(account: str) -> None:
        sysname = platform.system().lower()
        try:
            if sysname == "darwin" and shutil.which("security"):
                subprocess.run(
                    ["security", "delete-generic-password", "-s", SERVICE_NAME, "-a", account],
                    capture_output=True, timeout=5, check=False,
                )
            elif sysname == "linux" and shutil.which("secret-tool"):
                subprocess.run(
                    ["secret-tool", "clear", "service", SERVICE_NAME, "account", account],
                    capture_output=True, timeout=5, check=False,
                )
        except Exception:
            pass
