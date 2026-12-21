"""The Android version code only grows per signing directory (troubadour-ops#7).

scripts/android_version.py hands out each build's versionCode and publishes the
APK's record. Standard library only; needs no Docker or Android toolchain.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "android_version.py"
sys.path.insert(0, str(ROOT / "scripts"))

import release_apk as project  # noqa: E402
import android_version as av  # noqa: E402

RESULTS: list[bool] = []
NOW = 1_764_900_000.0           # a fixed clock: 2025-12-05
MINUTE = int(NOW // 60)


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}".rstrip())


def refused(fn, *args, **kwargs) -> bool:
    try:
        fn(*args, **kwargs)
    except av.VersionCodeError:
        return True
    return False


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                          text=True, check=False)


def main() -> int:
    code = project.project_code
    check("stable APK code independent of clock", code("1.1.0") == 1639680)
    check("project codes follow release ordering",
          code("0.0.1") < code("1.0.0") < code("1.0.1279") < code("1.1.0")
          < code("1.1279.1279") < code("2.0.0") < code("1279.1279.1279") <= av.MAX_CODE)
    for bad in ("0.0.0", "1280.0.0", "1.1280.0", "1.0.1280", "1.00.0", "1.0.0-rc", "1.2"):
        check("reject ambiguous or overflowing project version " + bad, refused(code, bad))
    pin = "a" * 64
    cert = "Signer #1 certificate SHA-256 digest: " + pin
    badge = "package: name='org.troubadour.app' versionCode='1639680' versionName='1.1.0'"
    stamp = {"webview_debug": False, "version": "1.1.0"}
    project.check_identity("1.1.0", pin, cert, badge, stamp)
    for label, signature, manifest, data in (
            ("foreign", cert[:-1] + "b", badge, stamp),
            ("multiple", cert + "\n" + cert, badge, stamp),
            ("web debug", cert, badge, dict(stamp, webview_debug=True)),
            ("app debug", cert, badge + "\napplication-debuggable", stamp),
            ("other app", cert, badge.replace("org.", "com."), stamp),
            ("wrong code", cert, badge.replace("1639680", "1"), stamp),
            ("wrong name", cert, badge.replace("1.1.0", "1.2.0"), stamp),
            ("stale stamp", cert, badge, dict(stamp, version="1.0.0"))):
        try:
            project.check_identity("1.1.0", pin, signature, manifest, data)
        except ValueError:
            check("reject " + label, True)
        else:
            check("reject " + label, False)
    tmp = Path(tempfile.mkdtemp(prefix="tbandver-"))

    out = tmp / "fresh"
    first = av.allocate(out, now=NOW)
    check("a first build gets the minutes since the epoch, as before", first == MINUTE,
          f"{first} vs {MINUTE}")
    second = av.allocate(out, now=NOW)
    check("a second build in the same minute gets a higher code", second == MINUTE + 1,
          str(second))
    back = av.allocate(out, now=NOW - 3600)
    check("a clock set back an hour still gets a higher code", back == MINUTE + 2, str(back))
    later = av.allocate(out, now=NOW + 600)
    check("a later build follows the clock again", later == MINUTE + 10, str(later))

    upgraded = tmp / "upgraded"
    upgraded.mkdir()
    (upgraded / av.RECORD).write_text(json.dumps({"version_code": MINUTE + 500}))
    code = av.allocate(upgraded, now=NOW)
    check("a directory built before this change continues above its published code",
          code == MINUTE + 501, str(code))

    many = tmp / "many"
    procs = [subprocess.Popen([sys.executable, str(SCRIPT), "allocate", str(many)],
                              stdout=subprocess.PIPE, text=True) for _ in range(8)]
    codes = [int(p.communicate()[0]) for p in procs]
    check("eight builds allocating at once get eight different codes",
          len(set(codes)) == 8 and all(p.returncode == 0 for p in procs), repr(sorted(codes)))

    check("refuses a code above Android's limit",
          refused(av.allocate, tmp / "far", now=(av.MAX_CODE + 1) * 60.0))
    bad = tmp / "bad"
    bad.mkdir()
    (bad / av.STATE).write_text("not a number\n")
    check("refuses a state file that holds no number", refused(av.allocate, bad, now=NOW))
    broken = tmp / "broken"
    broken.mkdir()
    (broken / av.RECORD).write_text(json.dumps({"version_code": "12"}))
    check("refuses a published record whose version_code is not a number",
          refused(av.allocate, broken, now=NOW))

    pub = tmp / "pub"
    code = av.allocate(pub, now=NOW)
    apk = b"fake apk bytes"
    av.staged(pub, code).write_bytes(apk)
    meta = {"variantName": "release", "elements": [{"versionCode": code}]}
    manifest = f"package: name='org.troubadour.app' versionCode='{code}'\nsdkVersion:'27'\n"
    check("API and CLI refuse a new build without compatibility metadata",
          refused(av.publish, pub, "1.1.0", "x", code, "aa")
          and cli("publish", str(pub), "1.1.0", "x", str(code), "aa").returncode == 1
          and not (pub / av.RECORD).exists() and not (pub / av.APK).exists()
          and av.staged(pub, code).read_bytes() == apk)
    record = av.publish(pub, "1.1.0", "abcd1234abcd1234", code, "AA:BB:CC:DD:EE:FF:00:11:22",
                        now=NOW, badging=manifest, metadata=meta)
    on_disk = json.loads((pub / av.RECORD).read_text())
    check("publish puts the APK in place and removes the staged copy",
          (pub / av.APK).read_bytes() == apk and not av.staged(pub, code).exists())
    check("publish writes the record the server serves",
          on_disk == record and on_disk == {
              "version": "1.1.0", "web_build": "abcd1234abcd1234", "version_code": code,
              "signer": "aabbccddeeff0011", "size": len(apk),
              "sha256": hashlib.sha256(apk).hexdigest(), "built_at": NOW,
              "min_sdk": 27, "abis": [], "variant": "release"}, repr(on_disk))

    check("no native libraries means no ABI restriction",
          av.compatibility(manifest, meta, code) == {"min_sdk": 27, "abis": [], "variant": "release"})
    check("each ABI comes from the APK",
          av.compatibility(manifest + "native-code: 'x86' 'x86_64'", meta, code)["abis"]
          == ["x86", "x86_64"])
    check("reject a different build or incomplete badging",
          refused(av.compatibility, manifest, meta, code + 1)
          and refused(av.compatibility, "", meta, code))

    old = code - 1
    av.staged(pub, old).write_bytes(b"older build")
    check("publish refuses a code not above the published one",
          refused(av.publish, pub, "1.1.0", "x", old, "aa"))
    check("a refused publish leaves the newer APK and record and drops its staged copy",
          (pub / av.APK).read_bytes() == apk
          and json.loads((pub / av.RECORD).read_text())["version_code"] == code
          and not av.staged(pub, old).exists())
    nxt = av.allocate(pub, now=NOW)
    check("the next code is above the published one", nxt == code + 1, str(nxt))

    run = cli("allocate", str(tmp / "cli"))
    check("allocate prints the code", run.returncode == 0 and run.stdout.strip().isdigit(),
          run.stdout.strip())
    run = cli("staged", str(tmp / "cli"), "42")
    check("staged prints the staging path",
          run.returncode == 0 and run.stdout.strip() == str(tmp / "cli" / "troubadour.apk.42.new"))
    check("a refused publish exits 1",
          cli("publish", str(pub), "1.1.0", "x", "1", "aa").returncode == 1)
    check("usage errors exit 2",
          cli().returncode == 2 and cli("allocate").returncode == 2
          and cli("staged", str(pub), "nope").returncode == 2)

    script = (ROOT / "scripts" / "build_android.sh").read_text()
    check("build_android.sh allocates, stages and publishes through android_version.py",
          "android_version.py\" allocate" in script and "android_version.py\" staged" in script
          and "android_version.py\" publish" in script and "date +%s" not in script)

    failed = RESULTS.count(False)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
