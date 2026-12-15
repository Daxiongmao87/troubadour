"""The server half of the Android app: notifications, the APK, the build id.

Expected values, written before running:

1. feed_since follows delivery, not ids: a row held for quiet hours (an
   early id, a later deliver_at) is returned once its window ends, never
   before; a row visible before the cursor is not returned; a dismissed row
   never is.
2. /api/notifications needs a session (401 without); since=0 is a first look
   that returns the cursor and NO rows (a fresh install does not replay the
   Feed); a row posted after the cursor comes back once, with its title and
   a body trimmed to 280 characters, and the next cursor moves past it.
3. /api/android is public; with no build it says available=false and still
   reports web_build; after a build record and an APK exist it says
   available, carries the record and the URL, and that URL serves the bytes
   as an APK attachment (404 before).
4. One build id: the server's web_build equals what
   ``python3 -m server.webbuild`` prints and what scripts/android_stamp.py
   stamps; the stamp's csp equals server.security.APP_CSP; the stamp carries
   NO server address (the app asks on first launch), and /api/android
   reports the APK's signing-key id.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Boots a
private server (its own DB and Android dir); no Docker, no Gradle.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _boot import wait_up  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:170]}")


tmp = Path(tempfile.mkdtemp(prefix="tbandroid-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "d.db"))
from server.db import Store  # noqa: E402

# ---------------------------------------------------------------- 1. store
store = Store(str(tmp / "unit.db"))
uid = store.create_user("since@e.dev", "pass-123")
t0 = time.time()
early = store.feed_add(uid, "post", "seen before the cursor", "b")
store._conn.execute("UPDATE feed_items SET created_at = ? WHERE id = ?",
                    (t0 - 100, early["id"] if isinstance(early, dict) else early))
held = store.feed_add(uid, "post", "held for quiet hours", "b",
                      deliver_at=t0 + 50)
held_id = held["id"] if isinstance(held, dict) else held
store._conn.execute("UPDATE feed_items SET created_at = ? WHERE id = ?",
                    (t0 - 90, held_id))
gone = store.feed_add(uid, "post", "dismissed", "b")
gone_id = gone["id"] if isinstance(gone, dict) else gone
store._conn.execute("UPDATE feed_items SET dismissed_at = ? WHERE id = ?",
                    (t0, gone_id))
store._conn.commit()
before = [r["title"] for r in store.feed_since(uid, t0 - 10, now=t0)]
after = [r["title"] for r in store.feed_since(uid, t0 - 10, now=t0 + 60)]
check("a held row is not visible before its window ends", "held for quiet hours" not in before, str(before))
check("a held row notifies when released, despite its early id",
      "held for quiet hours" in after, str(after))
check("a row visible before the cursor and a dismissed row never come back",
      "seen before the cursor" not in after and "dismissed" not in after, str(after))

# ---------------------------------------------------------------- server
PORT = int(os.environ.get("TB_PORT", "18975"))
BASE = f"http://127.0.0.1:{PORT}"
adir = tmp / "android"
env = dict(os.environ, TROUBADOUR_PORT=str(PORT), TROUBADOUR_DB_PATH=str(tmp / "d.db"),
           TROUBADOUR_ANDROID_DIR=str(adir), TROUBADOUR_ENV_FILE="",
           TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"), TROUBADOUR_UPLOAD_ROOT=str(tmp / "up"),
           TROUBADOUR_CRON_ENABLED="false", TROUBADOUR_NIGHTLY_ENABLED="false",
           TROUBADOUR_DISK_FLOOR_GB="1", DISK_FLOOR_GB="1")
srv = subprocess.Popen([sys.executable, "-m", "server.main"], cwd=str(ROOT), env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    wait_up(PORT)
    r = requests.get(f"{BASE}/api/notifications?since=0", timeout=10)
    check("notifications need a session", r.status_code == 401, str(r.status_code))

    s = requests.Session()
    s.post(f"{BASE}/api/register", json={"email": "n@e.dev", "password": "pass-123"},
           timeout=10).raise_for_status()
    first = s.get(f"{BASE}/api/notifications?since=0", timeout=10).json()
    check("since=0 is a first look: a cursor and no rows",
          first["items"] == [] and first["now"] > 0, json.dumps(first)[:120])

    srv_store = Store(str(tmp / "d.db"))
    me_id = srv_store._conn.execute("SELECT id FROM users WHERE email = ?",
                                    ("n@e.dev",)).fetchone()[0]
    srv_store.feed_add(me_id, "needs_you", "Approval needed: shell",
                       "x" * 400, important=True)
    got = s.get(f"{BASE}/api/notifications?since={first['now']}", timeout=10).json()
    items = got["items"]
    check("a row posted after the cursor comes back with its title",
          len(items) == 1 and items[0]["title"] == "Approval needed: shell"
          and items[0]["important"] is True, json.dumps(items)[:160])
    check("the body is trimmed for a notification",
          len(items[0]["body"]) == 280 if items else False)
    again = s.get(f"{BASE}/api/notifications?since={got['now']}", timeout=10).json()
    check("the next cursor moves past it: no repeat", again["items"] == [],
          json.dumps(again)[:120])

    info = requests.get(f"{BASE}/api/android", timeout=10).json()
    check("/api/android is public and says no app before a build",
          info["available"] is False and len(info.get("web_build", "")) == 16, json.dumps(info))
    r = requests.get(f"{BASE}/android/troubadour.apk", timeout=10)
    check("the APK route is 404 before a build", r.status_code == 404, str(r.status_code))

    adir.mkdir(parents=True, exist_ok=True)
    (adir / "troubadour.apk").write_bytes(b"PK-fake-apk-bytes")
    (adir / "build.json").write_text(json.dumps({
        "version": "0.1.0", "web_build": info["web_build"], "size": 17,
        "min_sdk": 28, "variant": "release", "abis": ["arm64-v8a"],
        "signer": "0123456789abcdef", "sha256": "ab" * 32, "built_at": time.time()}))
    info2 = requests.get(f"{BASE}/api/android", timeout=10).json()
    check("after a build the server offers it, with its record",
          info2["available"] and info2["url"] == "/android/troubadour.apk"
          and info2["app_build"] == info["web_build"] and info2["size"] == 17
          and info2["min_sdk"] == 28 and info2["abis"] == ["arm64-v8a"]
          and info2["variant"] == "release"
          and info2["signer"] == "0123456789abcdef",
          json.dumps(info2)[:160])
    r = requests.get(f"{BASE}/android/troubadour.apk", timeout=10)
    check("the APK is served as an Android package attachment",
          r.status_code == 200 and r.content == b"PK-fake-apk-bytes"
          and r.headers.get("content-type") == "application/vnd.android.package-archive"
          and "attachment" in r.headers.get("content-disposition", ""),
          f"{r.status_code} {r.headers.get('content-type')}")

    cli = subprocess.run([sys.executable, "-m", "server.webbuild"], cwd=str(ROOT),
                         capture_output=True, text=True).stdout.strip()
    stamp = tmp / "instance.json"
    subprocess.run([sys.executable, "scripts/android_stamp.py", str(stamp)],
                   cwd=str(ROOT), check=True)
    st = json.loads(stamp.read_text())
    check("one build id: server, CLI and APK stamp agree",
          info["web_build"] == cli == st["web_build"], f"{info['web_build']} {cli} {st['web_build']}")
    from server.security import APP_CSP  # noqa: E402
    check("the stamp carries the server's page policy", st["csp"] == APP_CSP)
    check("the APK carries no server address (asked on first launch)",
          "server_url" not in st and not any("://" in str(v) for k, v in st.items()
                                              if k != "csp"), json.dumps(st)[:120])
finally:
    srv.terminate()
    try:
        srv.wait(timeout=10)
    except subprocess.TimeoutExpired:
        srv.kill()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
