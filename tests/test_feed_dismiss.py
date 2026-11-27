"""Regression suite for gh #61: a feed row can die, and Undo revives it.

The schema grew ``dismissed_at`` and the server grew two routes
(``POST /api/feed/{id}/dismiss`` at server/routes.py:424 and
``POST /api/feed/{id}/restore`` at :436) so a reader can kill a card the
way the Feed it copies lets a reader delete a card. Before this suite no
test posted to either route: the row-death path shipped with only the
``⋯`` menu pinned in tests/test_feed_actions.py.

Expected values, written before measuring anything:

1. page order - GET /api/feed returns the newest row first. The store
   hands the route an oldest-first page (feed_list, server/db.py:1224)
   and the route reverses it (routes.py:399); web/app.js:1395 renders
   ``data.items`` in that order, so newest-first is what a reader sees.
   Pinned here because nothing else did, and a silently flipped page is
   invisible to every count-only assertion.
2. baseline - three seeded rows read back with unseen 3.
3. dismiss - ``{"ok": true}``; the row is gone from GET /api/feed
   (``dismissed_at IS NULL`` in feed_list, server/db.py:1214) and the
   unread count drops with it (feed_unseen, :1226).
4. soft, not deleted - the row still exists with a ``dismissed_at``
   timestamp, and the same id comes back through /restore, so Undo needs
   no recovery flow.
5. idempotent - dismissing an already-dismissed row still reports ok and
   the row stays dead: the UPDATE matches on id+user, not on liveness.
6. account scoping - a second account dismissing the first account's row
   gets ``{"ok": false}`` and the owner's feed is untouched. That is the
   ``AND user_id = ?`` of server/db.py:1250; without it any logged-in
   account could kill anyone's row by id.
7. unknown id - ``{"ok": false}`` (negative control: the probe tells a
   dead row from a row that never existed).
8. seen state survives - mark a row seen, dismiss it, restore it: the row
   returns and the unread badge does NOT rise with it, because the badge
   counts live rows the account never opened, and dismiss/restore must
   not touch ``seen_at``.

Script-style like the other tests/: PASS/FAIL per check, exit code = FAIL
count. Self-booting private server with the docker PATH stub; no LLM is
exercised, so no fake endpoint is needed. TB_PORT=8944 is unique to this
suite.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from _feedkit import drop_onboarding

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8944")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"feedkill{int(time.time())}@x.io"
PEER = f"feedpeer{int(time.time())}@x.io"
PASSWORD = "feed-kill-pass-1"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:160]}]" if detail else ""))


def write_stub(tmp: Path) -> Path:
    """A docker shim so elastic sandbox boot never shells to a real daemon."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'echo "$@" >> "${STUB_LOG:-/dev/null}"\n'
        'case "$1" in\n'
        '  ps) echo "" ;;\n'
        '  run) echo fake-container ;;\n'
        '  exec) cat >/dev/null; echo ok ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp: Path) -> subprocess.Popen:
    stub = write_stub(tmp)
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_LOG=str(tmp / "docker.log"),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    for _ in range(60):
        time.sleep(0.25)
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                return srv
        except requests.RequestException:
            pass
    raise RuntimeError("server did not boot")


def feed(s: requests.Session) -> tuple[list[dict], int]:
    """(items, unseen) exactly as the live API reports them."""
    data = s.get(f"{BASE}/api/feed", timeout=10).json()
    return data["items"], int(data["unseen"])


def titles(items: list[dict]) -> list[str]:
    return [it["title"] for it in items]


def act(s: requests.Session, row: int, verb: str) -> tuple[int, dict]:
    r = s.post(f"{BASE}/api/feed/{row}/{verb}", timeout=10)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-feedkill-"))
    try:
        srv = boot_server(tmp)
        try:
            from server import db as dbmod
            store = dbmod.Store(str(tmp / "d.db"))
            owner = requests.Session()
            r = owner.post(f"{BASE}/api/register",
                           json={"email": EMAIL, "password": PASSWORD},
                           timeout=10)
            check("register owner", r.status_code == 201, r.text[:80])
            peer = requests.Session()
            r = peer.post(f"{BASE}/api/register",
                          json={"email": PEER, "password": PASSWORD},
                          timeout=10)
            check("register peer", r.status_code == 201, r.text[:80])
            uid = store.get_user_by_email(EMAIL)["id"]
            drop_onboarding(store, uid)
            store.get_user_by_email(PEER)["id"]

            rows = {}
            for title in ("alpha row", "beta row", "gamma row"):
                rows[title] = store.feed_add(uid, "work_done", title,
                                             "body", important=True)["id"]
            # The store's own order is the ground truth the route inverts.
            store_order = [it["title"] for it in store.feed_list(uid)]

            items, unseen = feed(owner)
            got = titles(items)
            check("page order: newest first, the store's order inverted",
                  got == list(reversed(store_order))
                  and got == ["gamma row", "beta row", "alpha row"],
                  f"api={got} store={store_order}")
            check("baseline: three rows and an unread badge of 3",
                  unseen == 3, f"unseen={unseen}")

            beta = rows["beta row"]
            code, body = act(owner, beta, "dismiss")
            items, unseen = feed(owner)
            check("dismiss reports ok", code == 200 and body.get("ok") is True,
                  f"{code} {body}")
            check("dismiss removes the row from the feed",
                  titles(items) == ["gamma row", "alpha row"],
                  f"titles={titles(items)}")
            check("dismiss drops the unread badge with it", unseen == 2,
                  f"unseen={unseen}")

            killed = store._conn.execute(
                "SELECT dismissed_at FROM feed_items WHERE id = ?",
                (beta,)).fetchone()
            check("dismiss is soft: the row survives with a timestamp",
                  killed is not None and killed["dismissed_at"],
                  f"row={dict(killed) if killed else None}")

            code, body = act(owner, beta, "dismiss")
            items, _ = feed(owner)
            check("dismiss is idempotent",
                  body.get("ok") is True
                  and titles(items) == ["gamma row", "alpha row"],
                  f"{code} {body}")

            code, body = act(owner, 999999, "dismiss")
            check("unknown id reports not-ok",
                  code == 200 and body.get("ok") is False, f"{code} {body}")

            gamma = rows["gamma row"]
            code, body = act(peer, gamma, "dismiss")
            items, _ = feed(owner)
            check("another account cannot kill my row",
                  body.get("ok") is False
                  and titles(items) == ["gamma row", "alpha row"],
                  f"{code} {body} mine={titles(items)}")

            code, body = act(owner, beta, "restore")
            items, unseen = feed(owner)
            check("restore reports ok and the row returns",
                  code == 200 and body.get("ok") is True
                  and titles(items) == ["gamma row", "beta row", "alpha row"],
                  f"{code} {body} titles={titles(items)}")
            check("restore brings the unread badge back", unseen == 3,
                  f"unseen={unseen}")

            code, body = act(owner, gamma, "seen")
            _, unseen = feed(owner)
            check("seen marks the row and lowers the badge",
                  body.get("ok") is True and unseen == 2,
                  f"{code} {body} unseen={unseen}")

            act(owner, gamma, "dismiss")
            items, unseen = feed(owner)
            check("dismissing a seen row leaves the badge alone",
                  titles(items) == ["beta row", "alpha row"] and unseen == 2,
                  f"titles={titles(items)} unseen={unseen}")

            act(owner, gamma, "restore")
            items, unseen = feed(owner)
            check("restore revives a seen row without reviving its badge",
                  titles(items) == ["gamma row", "beta row", "alpha row"]
                  and unseen == 2, f"titles={titles(items)} unseen={unseen}")
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=10)
            except subprocess.TimeoutExpired:
                srv.kill()
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001 - report and fail the suite
        check("suite ran", False, str(exc)[:160])
        return 1
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
