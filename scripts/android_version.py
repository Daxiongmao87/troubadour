#!/usr/bin/env python3
"""Allocate an Android build's version code and publish its record (troubadour-ops#7).

    python3 scripts/android_version.py allocate OUT_DIR
    python3 scripts/android_version.py publish OUT_DIR VERSION WEB_BUILD CODE SIGNER BADGING METADATA
    python3 scripts/android_version.py staged OUT_DIR CODE

Standard library only (the build host need not have the server's dependencies).
``scripts/build_android.sh`` runs all three; OUT_DIR is its signing directory
(``data/android`` by default).

**staged** prints where to put the APK built with CODE before publishing it.

**allocate** prints the ``versionCode`` for the next build. Android installs an
update only when its code is higher than the installed one, and only over an
app signed with the same key. Each server signs with its own key, so the code
has to grow on that server and nowhere else:

* it is at least the minutes since the epoch, as every build before this one
  used, so apps already installed keep updating;
* it is always above every code this directory has handed out or published, so
  a clock set back, or two builds in the same minute, never reuse a code;
* allocation holds a lock on the directory, so two builds running at once never
  get the same code.

It is not derived from the release version on purpose. When a server is rolled
back to an older release and rebuilds, its phones must still accept that APK as
an update, so the code follows the builds, not the version. The version itself
is the server's (``pyproject.toml``), carried in ``versionName`` as
``VERSION+WEB_BUILD``.

**publish** moves ``troubadour.apk.CODE.new`` (staged per code, so two builds
never write the same file) into place as ``troubadour.apk`` and then writes
``build.json``, under the same lock. It refuses, and deletes the staged APK,
when this directory has already published a code that is not lower, which only
happens when another build finished first, so a slower build never replaces a
newer APK.

Exit 0 on success, 1 when refused, 2 on a usage error.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

LOCK = ".version_code.lock"
STATE = "version_code"   # the last code handed out
RECORD = "build.json"    # what /api/android serves (server/android.py)
APK = "troubadour.apk"
# Android's limit on versionCode.
MAX_CODE = 2_100_000_000


class VersionCodeError(Exception):
    """A version code or record this directory refuses."""


@contextmanager
def _locked(out: Path):
    out.mkdir(parents=True, exist_ok=True)
    with open(out / LOCK, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _last_state(out: Path) -> int:
    try:
        return int((out / STATE).read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        return 0
    except ValueError as error:
        raise VersionCodeError(f"{out / STATE} does not hold a number") from error


def _published(out: Path) -> int:
    try:
        record = json.loads((out / RECORD).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return 0
    except ValueError as error:
        raise VersionCodeError(f"{out / RECORD} is not JSON") from error
    code = record.get("version_code", 0)
    if not isinstance(code, int) or isinstance(code, bool) or code < 0:
        raise VersionCodeError(f"{out / RECORD} has no usable version_code")
    return code


def staged(out: Path, code: int) -> Path:
    """Where build_android.sh puts the APK built with `code` before publishing it."""
    return out / f"{APK}.{code}.new"


def allocate(out: Path, now: float | None = None) -> int:
    """Hand out the next version code for builds signed from `out`."""
    with _locked(out):
        last = max(_last_state(out), _published(out))
        code = max(int((time.time() if now is None else now) // 60), last + 1)
        if code > MAX_CODE:
            raise VersionCodeError(f"version code {code} is above Android's limit {MAX_CODE}")
        _write(out / STATE, f"{code}\n")
        return code


def compatibility(badging: str, metadata: dict, code: int) -> dict:
    """Read the compiled manifest and the matching Gradle APK output."""
    sdk = re.search(r"^sdkVersion:'(\d+)'$", badging, re.M)
    package = re.search(r"^package: name='org[.]troubadour[.]app' versionCode='(\d+)'", badging, re.M)
    variant = metadata.get("variantName")
    if (not sdk or not int(sdk[1]) or not package or int(package[1]) != code
            or not variant or not any(item.get("versionCode") == code
                                     for item in metadata.get("elements", []))):
        raise VersionCodeError("missing or inconsistent APK compatibility metadata")
    native = re.search(r"^native-code:(.*)$", badging, re.M)
    abis = re.findall(r"'([^']+)'", native[1]) if native else []
    if native and not abis:
        raise VersionCodeError("unreadable APK ABI list")
    return {"min_sdk": int(sdk[1]), "abis": abis, "variant": variant}


def publish(out: Path, version: str, web_build: str, code: int, signer: str,
            now: float | None = None, *, badging: str | None = None,
            metadata: dict | None = None) -> dict:
    """Publish `out`/troubadour.apk.CODE.new as the server's APK, with its record."""
    new_apk = staged(out, code)
    with _locked(out):
        published = _published(out)
        if code <= published:
            new_apk.unlink(missing_ok=True)
            raise VersionCodeError(
                f"{out / RECORD} already has version code {published}; a newer build "
                f"finished first, so this one ({code}) is not published")
        data = new_apk.read_bytes()
        # signer: the first 16 hex digits of the certificate's SHA-256, the same id
        # the app computes for itself (android/.../Signer.java).
        record = {"version": version, "web_build": web_build, "version_code": code,
                  "signer": signer.replace(":", "").lower()[:16], "size": len(data),
                  "sha256": hashlib.sha256(data).hexdigest(),
                  "built_at": time.time() if now is None else now}
        if not badging or not metadata:
            raise VersionCodeError("publication requires APK badging and Gradle metadata")
        record.update(compatibility(badging, metadata, code))
        os.replace(new_apk, out / APK)
        _write(out / RECORD, json.dumps(record, indent=1))
        return record


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 2 and argv[0] == "allocate":
            print(allocate(Path(argv[1])))
            return 0
        if len(argv) == 3 and argv[0] == "staged":
            print(staged(Path(argv[1]), int(argv[2])))
            return 0
        if len(argv) in (6, 8) and argv[0] == "publish":
            out, version, web_build, code, signer = argv[1:6]
            build = {}
            if len(argv) == 8:
                build = {"badging": Path(argv[6]).read_text(),
                         "metadata": json.loads(Path(argv[7]).read_text())}
            record = publish(Path(out), version, web_build, int(code), signer, **build)
            print(f"== published {out}/{APK} ({record['size']} bytes, "
                  f"version code {code}, signer {record['signer']})")
            return 0
    except VersionCodeError as error:
        print(f"android version: {error}", file=sys.stderr)
        return 1
    except ValueError:
        pass
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
