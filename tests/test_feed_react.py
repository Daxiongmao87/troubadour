"""Regression suite for gh #61 G2: the heart is a grading signal.

the reference app cards carry a heart (issue #61 G2, observed on screen); our Feed
had no reaction affordance at all, so the cheapest possible grade of
its own topic selection was thrown away. This suite pins the landed
contract:

Expected values, written before measuring anything:

1. toggle on - POST /api/feed/{id}/react {"kind":"like"} on a live
   row of the account returns {"ok": true, "liked": true}, and a row
   (user_id, item_id, 'like') exists in feed_reactions.
2. toggle off - the same POST again returns liked false and the
   reaction row is gone; a third returns true (full cycle).
3. cross-account - a peer reacting to my row gets {"ok": false} and
   my like state is untouched (the same scoping discipline as
   dismiss, server/routes.py:428).
4. unknown id - {"ok": false} (negative control: dead vs never was).
5. dead rows do not grade - reacting to a dismissed row is
   {"ok": false}; a heart earned while alive survives a
   dismiss/restore round trip and counts again once live.
6. any other kind - 400: the Feed offers exactly one reaction.
7. feed_liked_titles - titles of live liked rows, newest heart
   first, per account, without dismissed rows.
8. generate() context - the nightly writer receives the liked
   titles under "liked" and its system prompt tells it to lean
   toward them; a brand-new account whose only context is a heart
   is not written for (gate unchanged: hearts steer, they do not
   unlock).

Script-style like tests/test_feed_dismiss.py: PASS/FAIL per check,
exit code = FAIL count, self-booted private server with the docker
PATH stub, no LLM touched (generate is driven with a captured fake).
TB_PORT=8945 is unique to this suite.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8945")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"feedheart{int(time.time())}@x.io"
PEER = f"feedpeerh{int(time.time())}@x.io"
NEWBIE = f"feednew{int(time.time())}@x.io"
PASSWORD = "feed-heart-pass-1"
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


def react(s: requests.Session, row: int,
          kind: str = "like") -> tuple[int, dict]:
    r = s.post(f"{BASE}/api/feed/{row}/react", json={"kind": kind},
               timeout=10)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


def reaction_rows(store, uid: int, row: int) -> int:
    return store._conn.execute(
        "SELECT COUNT(*) AS n FROM feed_reactions WHERE user_id = ? "
        "AND item_id = ?", (uid, row)).fetchone()["n"]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-feedheart-"))
    try:
        srv = boot_server(tmp)
        try:
            from server import db as dbmod
            from server import feed_posts as fp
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
            r = requests.post(f"{BASE}/api/register",
                              json={"email": NEWBIE, "password": PASSWORD},
                              timeout=10)
            nb = requests.Session()
            nb.post(f"{BASE}/api/login",
                    json={"email": NEWBIE, "password": PASSWORD},
                    timeout=10)
            check("register newbie", r.status_code == 201, r.text[:80])
            uid = store.get_user_by_email(EMAIL)["id"]
            pid = store.get_user_by_email(PEER)["id"]
            nid = store.get_user_by_email(NEWBIE)["id"]

            rows = {}
            for title in ("alpha row", "beta row", "gamma row"):
                rows[title] = store.feed_add(uid, "work_done", title,
                                             "body", important=True)["id"]
            alpha, beta, gamma = (rows[t] for t in
                                  ("alpha row", "beta row", "gamma row"))

            code, body = react(owner, alpha)
            check("toggle on reports liked",
                  code == 200 and body.get("ok") is True
                  and body.get("liked") is True, f"{code} {body}")
            check("the reaction row exists", reaction_rows(store, uid, alpha) == 1,
                  f"n={reaction_rows(store, uid, alpha)}")

            code, body = react(owner, alpha)
            check("toggle off reports unliked",
                  body.get("ok") is True and body.get("liked") is False,
                  f"{code} {body}")
            check("the reaction row is gone", reaction_rows(store, uid, alpha) == 0)

            code, body = react(owner, alpha)
            check("a third toggle likes again (full cycle)",
                  body.get("liked") is True
                  and reaction_rows(store, uid, alpha) == 1, f"{code} {body}")

            code, body = react(peer, alpha)
            mine = reaction_rows(store, uid, alpha)
            check("another account cannot grade my row",
                  code == 200 and body.get("ok") is False and mine == 1,
                  f"{code} {body} mine={mine}")

            code, body = react(owner, 999999)
            check("unknown id reports not-ok",
                  code == 200 and body.get("ok") is False, f"{code} {body}")

            code, body = react(owner, alpha, kind="dislike")
            check("the Feed offers exactly one reaction (400)",
                  code == 400, f"{code} {body}")

            react(owner, gamma)
            store.feed_set_dismissed(uid, beta, True)
            code, body = react(owner, beta)
            check("a dismissed row refuses a new heart",
                  body.get("ok") is False, f"{code} {body}")
            store.feed_set_dismissed(uid, gamma, True)
            code, body = react(owner, gamma)
            check("reacting to a dismissed row is not-ok",
                  body.get("ok") is False, f"{code} {body}")
            store.feed_set_dismissed(uid, gamma, False)
            liked = store.feed_liked_titles(uid)
            check("a heart earned while alive survives the round trip",
                  "gamma row" in liked, f"liked={liked}")

            post = store.feed_add(uid, "post", "Liked post", "body")["id"]
            store.feed_react(uid, post, "like")
            liked = store.feed_liked_titles(uid)
            check("liked titles are live hearts, newest first",
                  liked == ["Liked post", "gamma row", "alpha row"],
                  f"liked={liked}")
            store.feed_react(pid, store.feed_add(pid, "post", "peer heart",
                                                 "b")["id"], "like")
            check("liked titles are per account",
                  "peer heart" not in store.feed_liked_titles(uid))
            store.feed_react(uid, alpha, "like")
            check("unliking drops the title",
                  "alpha row" not in store.feed_liked_titles(uid))
            flags = {it["title"]: it.get("liked") for it in
                     owner.get(f"{BASE}/api/feed", timeout=10).json()["items"]}
            check("GET /feed marks liked rows for the heart's paint",
                  flags.get("Liked post") is True
                  and flags.get("gamma row") is True
                  and flags.get("alpha row") is False, f"flags={flags}")

            captured = {}

            def fake_chat(settings, messages):
                captured["context"] = json.loads(messages[1]["content"])
                captured["system"] = messages[0]["content"]
                return {"content": "[]"}

            orig = fp.client.chat
            fp.client.chat = fake_chat
            try:
                store.idea_add(uid, "61 context idea")
                fp.generate(store, uid, {"timeout": 5})
                nb_post = store.feed_add(nid, "post", "nb seed", "b")["id"]
                store.feed_react(nid, nb_post, "like")
                captured2 = {}
                fp.client.chat = (
                    lambda s_, m_: captured2.__setitem__("called", True)
                    or {"content": "[]"})
                fp.generate(store, nid, {"timeout": 5})
            finally:
                fp.client.chat = orig
            check("generate context carries the liked titles",
                  captured.get("context", {}).get("liked")
                  == ["Liked post", "gamma row"],
                  f"liked={captured.get('context', {}).get('liked')}")
            check("the prompt instructs leaning toward liked subjects",
                  "liked" in captured.get("system", "").lower())
            check("hearts alone do not unlock the writer",
                  "called" not in captured2, f"c2={captured2}")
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
