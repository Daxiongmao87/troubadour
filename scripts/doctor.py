#!/usr/bin/env python3
"""Inspect source-install prerequisites without loading the application or its .env."""
import argparse
import errno
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import sys


def docker():
    executable = shutil.which("docker")
    if not executable:
        return {"status": "missing"}
    try:
        result = subprocess.run([executable, "version", "--format", "json"], check=False,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL)
    except OSError:
        return {"status": "unavailable"}
    if result.returncode:
        return {"status": "unavailable"}
    try:
        versions = json.loads(result.stdout)
        client, server = (versions[key]["Version"] for key in ("Client", "Server"))
        if all(re.fullmatch(r"[0-9][0-9A-Za-z.+_-]*", v) for v in (client, server)):
            return {"status": "available", "client": client, "server": server}
    except (KeyError, ValueError, TypeError):
        return {"status": "invalid"}
    return {"status": "invalid"}


def loopback(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))
    except OSError as exc:
        return "busy" if exc.errno == errno.EADDRINUSE else "unavailable"
    return "available"


def kvm():
    device = Path("/dev/kvm")
    try:
        device.stat()
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unavailable"
    if device.is_char_device() and os.access(device, os.R_OK | os.W_OK):
        return "accessible"
    return "unavailable"


def service_active(unit):
    if not unit:
        return False
    executable = shutil.which("systemctl")
    if not executable:
        return False
    try:
        result = subprocess.run([executable, "is-active", "--quiet", unit],
                                check=False, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError:
        return False
    return result.returncode == 0


def inspect_host(port, service=""):
    problems = []
    try:
        release = platform.freedesktop_os_release()
    except (OSError, AttributeError):
        release = {}
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        size = os.sysconf("SC_PAGE_SIZE")
        memory = pages * size if pages > 0 and size > 0 else None
    except (OSError, AttributeError, ValueError):
        memory = None
    try:
        disk = shutil.disk_usage(".").free
    except OSError:
        disk = None
    engine = docker()
    binding = loopback(port)
    if binding == "busy" and service and service_active(service):
        binding = "in_use_by_service"
    if platform.system() != "Linux":
        problems.append("Run the server on Linux.")
    if sys.version_info < (3, 12):
        problems.append("Use Python 3.12 or newer for the server.")
    if engine["status"] == "missing":
        problems.append("Install Docker or add its CLI to PATH.")
    elif engine["status"] != "available":
        problems.append("Check docker version for both client and server under the intended service account.")
    if binding not in ("available", "in_use_by_service"):
        problems.append("Check for an existing service or choose another port with --port.")
    if disk is None or not disk:
        problems.append("Check free space and permissions in the current directory.")
    port_info = {"number": port, "status": binding}
    if service:
        port_info["service"] = service
        if binding == "in_use_by_service":
            port_info["attribution"] = "assumed"
    return {
        "system": platform.system(), "distribution": release.get("ID"),
        "version": release.get("VERSION_ID"), "architecture": platform.machine(),
        "python": platform.python_version(), "cpu_count": os.cpu_count(),
        "ram_bytes": memory, "disk_free_bytes": disk, "docker": engine, "kvm": kvm(),
        "systemd_booted": Path("/run/systemd/system").is_dir(),
        "port": port_info, "problems": problems,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--port", type=int, default=8123, help="IPv4 loopback port to test")
    parser.add_argument("--json", action="store_true", help="print a structured report")
    parser.add_argument("--service", default="", help="systemd unit expected to hold the port when active")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    data = inspect_host(args.port, service=args.service)
    if args.json:
        print(json.dumps(data, sort_keys=True))
    else:
        def value(key):
            return data[key] if data[key] is not None else "unknown"

        print(f"{data['system']} {value('distribution')} {value('version')} ({data['architecture']})")
        print(f"Python {data['python']} · CPUs {value('cpu_count')} · RAM {value('ram_bytes')} bytes")
        print(f"Free space here {value('disk_free_bytes')} bytes")
        print(f"KVM {data['kvm']} · systemd boot marker {'present' if data['systemd_booted'] else 'absent'}")
        note = " (assumed: unit is active; its configured port is not read)" if data["port"].get("attribution") == "assumed" else ""
        print(f"127.0.0.1 port {args.port} {data['port']['status']}{note}")
        engine = data["docker"]
        print("Docker " + (f"client {engine['client']} · server {engine['server']}"
                           if engine["status"] == "available" else engine["status"]))
        for problem in data["problems"]:
            print("CHECK", problem)
        print("Host checks only. Sandbox startup, inference and desktop access remain untested.")
    return int(bool(data["problems"]))


if __name__ == "__main__":
    sys.exit(main())
