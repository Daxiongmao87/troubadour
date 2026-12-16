"""Optional OS startup service install/uninstall templates & helpers (#80).

Supports:
* Linux: ``systemd --user`` unit (`~/.config/systemd/user/troubadour-node.service`)
* macOS: ``launchd`` user LaunchAgent (`~/Library/LaunchAgents/org.troubadour.node.plist`)
* Windows: per-user Scheduled Task / Service PowerShell definition
"""
from __future__ import annotations

import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path


def systemd_unit(workdir: Path, python_exe: str | None = None) -> str:
    py = python_exe or sys.executable
    if any(c in str(workdir) or c in py for c in "\r\n"):
        raise ValueError("systemd service paths cannot span lines")
    directory = str(workdir)
    if directory.endswith(("\\", " ", "\t")):
        # A trailing backslash continues the unit line and trailing whitespace
        # is trimmed; "/." keeps the literal path intact.
        directory += "/."
    directory = directory.replace("%", "%%")
    command = py.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return (
        "[Unit]\n"
        "Description=Troubadour Remote Execution Node\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={directory}\n"
        f'ExecStart="{command}" -m troubadour_node\n'
        "Restart=on-failure\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def launchd_plist(workdir: Path, python_exe: str | None = None) -> str:
    py = python_exe or sys.executable
    return plistlib.dumps({
        "Label": "org.troubadour.node",
        "WorkingDirectory": str(workdir),
        "ProgramArguments": [py, "-m", "troubadour_node"],
        "RunAtLoad": True,
        "KeepAlive": True,
    }).decode("utf-8")


POWERSHELL_QUOTES = "'‘’‚‛"


def _powershell_quote(value: str) -> str:
    return "".join(ch * 2 if ch in POWERSHELL_QUOTES else ch for ch in value)


def windows_task_script(workdir: Path, python_exe: str | None = None) -> str:
    py = _powershell_quote(python_exe or sys.executable)
    directory = _powershell_quote(str(workdir))
    return (
        f"$action = New-ScheduledTaskAction -Execute '{py}' "
        f"-Argument '-m troubadour_node' -WorkingDirectory '{directory}'\n"
        '$trigger = New-ScheduledTaskTrigger -AtLogOn\n'
        'Register-ScheduledTask -TaskName "TroubadourNode" -Action $action '
        '-Trigger $trigger -Force\n'
    )


def install_service(workdir: Path, target_dir: Path | None = None) -> Path:
    """Write (and when possible activate) the user-level startup service."""
    sysname = platform.system().lower()
    if sysname == "linux":
        unit_dir = target_dir or (Path.home() / ".config" / "systemd" / "user")
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit_path = unit_dir / "troubadour-node.service"
        unit_path.write_text(systemd_unit(workdir), encoding="utf-8")
        if target_dir is None and shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
            subprocess.run(["systemctl", "--user", "enable", "--now", "troubadour-node.service"], check=False)
        return unit_path
    if sysname == "darwin":
        plist_dir = target_dir or (Path.home() / "Library" / "LaunchAgents")
        plist_dir.mkdir(parents=True, exist_ok=True)
        plist_path = plist_dir / "org.troubadour.node.plist"
        plist_path.write_text(launchd_plist(workdir), encoding="utf-8")
        if target_dir is None and shutil.which("launchctl"):
            subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=False)
        return plist_path
    out_dir = target_dir or workdir
    out_dir.mkdir(parents=True, exist_ok=True)
    ps_path = out_dir / "install-troubadour-node-task.ps1"
    # PowerShell 5.1 reads BOM-less scripts as ANSI; non-ASCII paths need the BOM.
    ps_path.write_text(windows_task_script(workdir), encoding="utf-8-sig")
    return ps_path


def uninstall_service(workdir: Path, target_dir: Path | None = None) -> bool:
    sysname = platform.system().lower()
    if sysname == "linux":
        unit_path = (target_dir or (Path.home() / ".config" / "systemd" / "user")) / "troubadour-node.service"
        if target_dir is None and shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "disable", "--now", "troubadour-node.service"], check=False)
        if unit_path.is_file():
            unit_path.unlink()
            return True
        return False
    if sysname == "darwin":
        plist_path = (target_dir or (Path.home() / "Library" / "LaunchAgents")) / "org.troubadour.node.plist"
        if target_dir is None and shutil.which("launchctl"):
            subprocess.run(["launchctl", "unload", "-w", str(plist_path)], check=False)
        if plist_path.is_file():
            plist_path.unlink()
            return True
        return False
    ps_path = (target_dir or workdir) / "install-troubadour-node-task.ps1"
    if ps_path.is_file():
        ps_path.unlink()
        return True
    return False
