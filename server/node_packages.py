"""Instance-branded downloadable remote node packager (#80).

Builds platform/architecture-specific node packages directly from the running
Troubadour server (``GET /api/nodes/package?platform=...``):

* Bundles the cross-platform node client (or a precompiled signed binary from
  ``TROUBADOUR_NODES_BIN_DIR/<platform>/`` if the operator placed one there)
  plus platform launchers and service/autostart installers (`systemd`,
  `launchd`, Windows Scheduled Task / Service).
* Embeds ONLY the canonical server endpoint, platform metadata, SHA-256 file
  checksums, optional public update key and package signature in ``instance.json``.
* NEVER embeds user credentials, session cookies, API keys, passwords, or
  pre-authorized device tokens.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import secrets
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
NODES_SRC_DIR = REPO_ROOT / "nodes" / "troubadour_node"

PLATFORMS = {
    "linux-x86_64": {"os": "linux", "arch": "x86_64", "label": "Linux (x86_64)"},
    "linux-arm64": {"os": "linux", "arch": "arm64", "label": "Linux (ARM64)"},
    "macos-arm64": {"os": "macos", "arch": "arm64", "label": "macOS (Apple Silicon / ARM64)"},
    "macos-x86_64": {"os": "macos", "arch": "x86_64", "label": "macOS (Intel / x86_64)"},
    "windows-x86_64": {"os": "windows", "arch": "x86_64", "label": "Windows (x86_64)"},
}


def _instance_version() -> str:
    import re
    pyproj = REPO_ROOT / "pyproject.toml"
    if pyproj.is_file():
        m = re.search(r'^version\s*=\s*"([^"]+)"', pyproj.read_text(encoding="utf-8", errors="replace"), re.M)
        if m:
            return m.group(1).strip()
    return "1.0.0"


def _signing_key(data_dir: Path) -> bytes:
    """Return this instance's persistent package-signing key (0600, never shipped)."""
    key_path = data_dir / "node-package-signing.key"
    if key_path.is_file():
        return key_path.read_bytes().strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    raw = secrets.token_hex(32).encode("ascii")
    key_path.write_bytes(raw)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return raw


def _launcher_files(platform_id: str) -> dict[str, tuple[bytes, int]]:
    os_name = PLATFORMS[platform_id]["os"]
    if os_name == "windows":
        bat = (
            "@echo off\r\n"
            "setlocal\r\n"
            "cd /d \"%~dp0\"\r\n"
            "python -m troubadour_node %*\r\n"
        ).encode("utf-8")
        ps1 = (
            "$ErrorActionPreference = 'Stop'\r\n"
            "$dir = Split-Path -Parent $MyInvocation.MyCommand.Path\r\n"
            "Set-Location $dir\r\n"
            "python -m troubadour_node @args\r\n"
        ).encode("utf-8")
        return {
            "troubadour-node.bat": (bat, 0o644),
            "troubadour-node.ps1": (ps1, 0o644),
        }
    sh = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "DIR=\"$(cd \"$(dirname \"$0\")\" && pwd)\"\n"
        "cd \"$DIR\"\n"
        "exec python3 -m troubadour_node \"$@\"\n"
    ).encode("utf-8")
    name = "troubadour-node.command" if os_name == "macos" else "troubadour-node.sh"
    return {name: (sh, 0o755)}


def _readme_bytes(platform_id: str, server_url: str) -> bytes:
    meta = PLATFORMS[platform_id]
    run_cmd = (
        ".\\troubadour-node.bat"
        if meta["os"] == "windows"
        else ("./troubadour-node.command" if meta["os"] == "macos" else "./troubadour-node.sh")
    )
    return (
        f"# Troubadour Remote Node ({meta['label']})\n\n"
        f"Pre-configured for: {server_url}\n\n"
        "This package contains NO user credentials or pre-authorized secrets.\n\n"
        "## Quick Start\n"
        f"1. Unzip this archive and run `{run_cmd}`.\n"
        "2. Sign in to Troubadour in your browser and approve the one-time pairing code shown in the terminal.\n"
        "3. Your device receives a unique, revocable credential stored in your OS credential store.\n"
        f"4. Optional startup service: `{run_cmd} --install-service` (undo with `--uninstall-service`).\n"
        "5. Press Ctrl+C (or click Pause/Disconnect/Revoke in Settings → Nodes) to interrupt immediately.\n"
    ).encode("utf-8")


def build_package_zip(platform_id: str, server_url: str, data_dir: Path,
                      bins_dir: Path | None = None) -> tuple[bytes, str, dict]:
    """Build an instance-branded, checksummed & signed zip bundle (ZERO secrets)."""
    if platform_id not in PLATFORMS:
        raise ValueError(f"unsupported platform {platform_id!r}")
    clean_url = str(server_url or "").strip().rstrip("/")
    if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        raise ValueError("canonical server_url must start with http:// or https://")

    entries: dict[str, tuple[bytes, int]] = {}
    # Include precompiled native binary if operator installed one for this platform
    if bins_dir is not None:
        plat_bin_dir = Path(bins_dir) / platform_id
        if plat_bin_dir.is_dir():
            for p in sorted(plat_bin_dir.rglob("*")):
                if p.is_file():
                    rel = "bin/" + p.relative_to(plat_bin_dir).as_posix()
                    entries[rel] = (p.read_bytes(), 0o755)

    # Always include the cross-platform Python reference daemon
    if NODES_SRC_DIR.is_dir():
        for p in sorted(NODES_SRC_DIR.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = "troubadour_node/" + p.relative_to(NODES_SRC_DIR).as_posix()
            entries[rel] = (p.read_bytes(), 0o644)

    entries.update(_launcher_files(platform_id))
    entries["README.txt"] = (_readme_bytes(platform_id, clean_url), 0o644)

    checksums = {
        rel: hashlib.sha256(data).hexdigest()
        for rel, (data, _) in sorted(entries.items())
    }
    manifest = {
        "schema_version": 1,
        "version": _instance_version(),
        "platform": platform_id,
        "os": PLATFORMS[platform_id]["os"],
        "arch": PLATFORMS[platform_id]["arch"],
        "server_url": clean_url,
        "tls_verify": clean_url.startswith("https://"),
        "checksums": checksums,
    }
    # Pin the offline signer's public key in the original enrollment bundle.
    # Existing packages and non-TLS installations remain manual-only.
    public = data_dir / "node-releases" / "ed25519.der"
    if manifest["tls_verify"] and public.is_file():
        anchor = public.read_bytes()
        if len(anchor) != 44 or not anchor.startswith(bytes.fromhex("302a300506032b6570032100")):
            raise ValueError("expected an Ed25519 public key in DER format")
        manifest["update_key"] = anchor.hex()
    canonical_payload = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(_signing_key(data_dir), canonical_payload, hashlib.sha256).hexdigest()
    instance_doc = {**manifest, "signature_alg": "hmac-sha256", "signature": sig}
    entries["instance.json"] = (json.dumps(instance_doc, indent=2, sort_keys=True).encode("utf-8"), 0o644)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, (data, mode) in sorted(entries.items()):
            zi = zipfile.ZipInfo(rel)
            zi.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(zi, data)
    raw_zip = buf.getvalue()
    filename = f"troubadour-node-{platform_id}.zip"
    return raw_zip, filename, instance_doc
