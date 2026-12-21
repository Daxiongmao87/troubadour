"""Project APK policy for release #504. Server APKs keep android_version.allocate."""
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

from android_version import MAX_CODE, VersionCodeError

# Largest uniform radix that fits all three release fields in Android's code.
RADIX = 1280
assert RADIX ** 3 <= MAX_CODE < (RADIX + 1) ** 3


def project_code(version: str) -> int:
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise VersionCodeError("expected a canonical stable X.Y.Z version")
    major, minor, patch = map(int, version.split("."))
    code = (major * RADIX + minor) * RADIX + patch
    if not code or max(major, minor, patch) >= RADIX:
        raise VersionCodeError("release version cannot be encoded in an Android version code")
    return code


def check_identity(version: str, pin: str, certs: str, badging: str, stamp: dict) -> None:
    signers = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([a-fA-F0-9]+)$", certs, re.M)
    if not re.fullmatch("[a-fA-F0-9]{64}", pin) or [s.lower() for s in signers] != [pin.lower()]:
        raise ValueError("expected exactly one project signing certificate")
    if stamp.get("webview_debug") is not False or "application-debuggable" in badging:
        raise ValueError("refusing a debug APK")
    identity = (f"package: name='org.troubadour.app' versionCode='{project_code(version)}' "
                f"versionName='{version}'")
    if stamp.get("version") != version or not badging.startswith(identity):
        raise ValueError("APK package, version or build stamp mismatch")


def verify(version: str, path: Path, pin: str) -> None:
    certs = subprocess.check_output(["apksigner", "verify", "--print-certs", path], text=True)
    badging = subprocess.check_output(["aapt", "dump", "badging", path], text=True)
    with zipfile.ZipFile(path) as archive:
        stamp = json.loads(archive.read("assets/instance.json"))
    check_identity(version, pin, certs, badging, stamp)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        print(project_code(sys.argv[1]))
    elif len(sys.argv) == 4:
        verify(sys.argv[1], Path(sys.argv[2]), sys.argv[3])
    else:
        sys.exit("usage: release_apk.py VERSION [APK CERT_SHA256]")
