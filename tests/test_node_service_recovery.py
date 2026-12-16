"""Service identity and side-by-side activation. Never register a service."""
import os
from pathlib import Path, PurePosixPath
import plistlib
import sys
import subprocess
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nodes"))
from troubadour_node import service, updates
from troubadour_node.keystore import NodeKeystore

work = PurePosixPath("/Users/Test & QA/100%/$node's application")
exe = str(work / "Python 3")
unit = service.systemd_unit(work, exe)
assert "WorkingDirectory=/Users/Test & QA/100%%/$node's application" in unit
assert 'ExecStart="/Users/Test & QA/100%%/$$node\'s application/Python 3" -m troubadour_node' in unit
assert "Restart=on-failure" in unit
backslash_work = PurePosixPath("/tmp/troubadour node\\")
assert "WorkingDirectory=/tmp/troubadour node\\/." in service.systemd_unit(backslash_work, "/usr/bin/python3")
space_work = PurePosixPath("/tmp/troubadour-node ")
assert "WorkingDirectory=/tmp/troubadour-node /." in service.systemd_unit(space_work, "/usr/bin/python3")
print("PASS systemd service preserves path and restart policy")
plist = plistlib.loads(service.launchd_plist(work, exe).encode())
assert plist["ProgramArguments"] == [exe, "-m", "troubadour_node"]
assert plist["Label"] == "org.troubadour.node" and plist["WorkingDirectory"] == str(work)
assert plist["KeepAlive"] and plist["RunAtLoad"]
print("PASS LaunchAgent label, working directory and interpreter identity")
task = service.windows_task_script(work, exe)
assert "-Execute '" + exe.replace("'", "''") + "'" in task
assert "-WorkingDirectory '" + str(work).replace("'", "''") + "'" in task
assert '-TaskName "TroubadourNode"' in task
curly_work = PurePosixPath("/Users/O’Brien/‘Test’/‚x‛")
curly_exe = str(curly_work / "Python 3")
curly_task = service.windows_task_script(curly_work, curly_exe)
for ch in "‘’‚‛":
    assert ch * 2 in curly_task, (ch, curly_task)
assert "O’’Brien" in curly_task and "‘" * 2 + "Test" + "’" * 2 in curly_task
print("PASS logon task uses literal paths and stable name")

with tempfile.TemporaryDirectory() as td:
    target = Path(td) / "windows-out"
    # Exercise the real writer regardless of the host OS.
    original_platform = service.platform.system
    try:
        service.platform.system = lambda: "Windows"
        script_path = service.install_service(Path("C:/Users/O’Brien/Élodie/Dépôt"), target)
        raw = script_path.read_bytes()
        assert raw.startswith(b"\xef\xbb\xbf"), raw[:8]
        assert "O’’Brien" in raw.decode("utf-8-sig")
        assert "Élodie" in raw.decode("utf-8-sig")
        assert "Dépôt" in raw.decode("utf-8-sig")
    finally:
        service.platform.system = original_platform
print("PASS Windows logon task writer emits UTF-8 BOM for non-ASCII paths")

with tempfile.TemporaryDirectory() as td:
    base = Path(td)
    if sys.platform == "darwin":
        agent = base / "org.troubadour.node.plist"
        agent.write_text(service.launchd_plist(work, exe))
        subprocess.run(["plutil", "-lint", str(agent)], check=True)
    elif sys.platform == "win32":
        # Parse the generated script without executing it or registering a task.
        script = base / "task.ps1"
        script.write_text(task, encoding="utf-8-sig")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        "$errors = $null; [void][System.Management.Automation.Language.Parser]::"
                        "ParseFile($env:TEST_TASK, [ref]$null, [ref]$errors); if ($errors) {exit 1}"],
                       env=dict(os.environ, TEST_TASK=str(script)), check=True)
    profile = base / "state"
    store = NodeKeystore(state_dir=profile, use_os_keyring=False)
    url = "https://node.example.test"
    device = store.device_id()
    store.save_token(url, os.urandom(32).hex(), 71)
    saved = store.load_token(url)
    cfg = dict(server_url=url, update_key=os.urandom(32).hex())
    versions = updates.root_for(store, cfg)
    versions.mkdir(parents=True)
    original = versions / ("a" * 64)
    original.mkdir()
    image = original / "runner.exe"
    image.write_bytes(b"original")
    updates.activate(versions, original)
    candidate = versions / ("b" * 64)
    candidate.mkdir()
    with image.open("rb") as locked:
        if os.name == "nt":
            try:
                image.rename(original / "moved.exe")
            except PermissionError:
                pass
            else:
                raise AssertionError("Windows fixture did not hold a file lock")
        updates.activate(versions, candidate)
        assert updates.active(versions) == candidate
        assert locked.read() == b"original"
        updates.activate(versions, original)
    recovered = NodeKeystore(state_dir=profile, use_os_keyring=False)
    assert recovered.device_id() == device and recovered.load_token(url) == saved
    assert updates.active(versions) == original and image.read_bytes() == b"original"
    print("PASS activation and rollback with an open old file and unchanged enrollment")
