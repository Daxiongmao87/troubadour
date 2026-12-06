"""Regression suite for gh #36+#33 proactive layer (server side), port 8910."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
PORT = os.environ.get("TB_PORT", "8910")
BASE = f"http://127.0.0.1:{PORT}"
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8913"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8914"))
EMAIL = f"pro{int(time.time())}@x.io"
PASSWORD = "pro-pass-1"
EMAIL2 = f"pro2{int(time.time())}@x.io"

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok, str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        out = {"choices": [{"message": {"role": "assistant",
                                        "content": "digest text"}}]}
        payload = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def write_stub(tmp):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'LOG="${TB_EXEC_LOG:-/dev/null}"\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
        '  exec) printf "exec %s\\n" "$*" >> "$LOG"; cat >/dev/null; echo ok ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def main():
    tmp = Path(tempfile.mkdtemp(prefix="tb-pro-"))
    stub = write_stub(tmp)
    exec_log = tmp / "exec.log"
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    threading.Thread(target=novnc.serve_forever, daemon=True).start()
    db_path = tmp / "d.db"
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TB_EXEC_LOG=str(exec_log),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(db_path),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sandboxes"),
               TROUBADOUR_CRON_ENABLED="true",
               TROUBADOUR_NIGHTLY_ENABLED="true",
               TROUBADOUR_CRON_TICK_S="2",
               TROUBADOUR_SUBAGENT_ENABLED="false")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        for _ in range(80):
            try:
                if requests.get(f"{BASE}/", timeout=1).status_code < 500:
                    break
            except requests.ConnectionError:
                time.sleep(0.25)
        time.sleep(1.0)
        # in-process imports share the env/db
        sys.path.insert(0, str(ROOT))
        os.environ.update({k: env[k] for k in env if k.startswith("TROUBADOUR_")})
        os.environ["TROUBADOUR_DB_PATH"] = str(db_path)
        from server import db as dbmod
        from server import feed as feedmod
        import agentcore.tools as toolsmod

        store = dbmod.Store(str(db_path))

        # register user
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        user = store.get_user_by_email(EMAIL)
        uid = user["id"]
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-fake", "model": "fake", "policy": "standard"}, timeout=10)

        # --- gate matrix (in-process) ---
        store.settings_put(uid, {"proactive": "off"})
        r1 = feedmod.feed_post(uid, "found", "t", "b", important=False)
        r2 = feedmod.feed_post(uid, "found", "t", "b", important=True)
        check("off drops non-important", r1 is None)
        check("off drops important", r2 is None)

        store.settings_put(uid, {"proactive": "only-important"})
        r3 = feedmod.feed_post(uid, "found", "t", "b", important=False)
        r4 = feedmod.feed_post(uid, "found", "t", "b", important=True)
        check("only-important drops non-important", r3 is None)
        check("only-important stores important", r4 is not None)

        store.settings_put(uid, {"proactive": "all"})
        r5 = feedmod.feed_post(uid, "found", "t", "b", important=False)
        r6 = feedmod.feed_post(uid, "found", "t", "b", important=True)
        check("all stores non-important", r5 is not None)
        check("all stores important", r6 is not None)

        # invalid proactive -> 400
        bad = s.put(f"{BASE}/api/settings", json={"proactive": "nope"}, timeout=10)
        check("invalid proactive 400", bad.status_code == 400, bad.text[:80])

        # quiet_hours validation
        badq = s.put(f"{BASE}/api/settings",
                     json={"quiet_hours": {"on": True, "start": "xx", "end": "05:00"}},
                     timeout=10)
        check("bad quiet_hours 400", badq.status_code == 400, badq.text[:80])
        goodq = s.put(f"{BASE}/api/settings",
                      json={"quiet_hours": {"on": False, "start": "01:00", "end": "05:00"}},
                      timeout=10)
        check("good quiet_hours 200", goodq.status_code == 200, goodq.text[:80])

        # _quiet_ok BEHAVIOR (nightly gate itself, not the setting API):
        # inside the window blocks, cur >= end allows (nightly.py:30-38).
        from server.nightly import _quiet_ok
        lm = lambda hm: time.mktime(time.strptime("2026-01-01 " + hm,
                                                  "%Y-%m-%d %H:%M"))
        on = {"quiet_hours": {"on": True, "start": "01:00", "end": "05:00"}}
        check("quiet off allows at 02:30",
              _quiet_ok({"quiet_hours": {"on": False}}, lm("02:30")))
        check("quiet window blocks at 02:30",
              not _quiet_ok(on, lm("02:30")))
        check("quiet end boundary allows",
              _quiet_ok(on, lm("05:00")))
        check("quiet after window allows",
              _quiet_ok(on, lm("23:30")))
        check("quiet unparsable end falls open",
              _quiet_ok({"quiet_hours": {"on": True, "end": "xx"}},
                        lm("02:30")))
        check("quiet stored JSON string decodes",
              not _quiet_ok({"quiet_hours": json.dumps(
                  {"on": True, "start": "01:00", "end": "05:00"})},
                  lm("02:30")))

        # --- feed list after-id paging ---
        store.settings_put(uid, {"proactive": "all"})
        a = store.feed_add(uid, "found", "a", "ba")
        b = store.feed_add(uid, "found", "b", "bb")
        page = store.feed_list(uid, after_id=a["id"])
        check("after-id paging returns later only",
              len(page) == 1 and page[0]["id"] == b["id"], str(page))
        # REST newest-first
        r = s.get(f"{BASE}/api/feed?after=0", timeout=10)
        data = r.json()
        items = data.get("items", data if isinstance(data, list) else [])
        check("REST feed returns items",
              isinstance(items, list) and len(items) >= 2, str(type(data)))
        # newest-first
        ids = [x["id"] for x in items]
        check("REST newest-first", ids == sorted(ids, reverse=True), str(ids))

        # --- seen marks once ---
        sid = b["id"]
        first = store.feed_mark_seen(uid, sid)
        second = store.feed_mark_seen(uid, sid)
        check("seen marks once (first True)", first is True)
        check("seen marks once (second False)", second is False)

        # --- ideas edit + state validation + 404 ---
        iid = s.post(f"{BASE}/api/ideas", json={"title": "idea1", "body": "b"}, timeout=10).json()["id"]
        r = s.post(f"{BASE}/api/ideas/{iid}", json={"title": "idea1b", "body": "b2", "state": "snoozed"}, timeout=10)
        check("idea edit 200", r.status_code == 200, r.text[:80])
        lst = s.get(f"{BASE}/api/ideas", timeout=10).json()
        row = next((x for x in lst if x["id"] == iid), None)
        check("idea edit round-trips title/body/state",
              row is not None and row["title"] == "idea1b"
              and row["body"] == "b2" and row["state"] == "snoozed",
              str(row))
        # source default user
        check("REST idea source=user", row is not None and row.get("source") == "user",
              str(row))
        bad_state = s.post(f"{BASE}/api/ideas/{iid}", json={"state": "bogus"}, timeout=10)
        check("invalid state 400", bad_state.status_code == 400, bad_state.text[:80])
        notfound = s.post(f"{BASE}/api/ideas/999999", json={"title": "x"}, timeout=10)
        check("idea edit 404 unknown", notfound.status_code == 404, notfound.text[:80])

        # --- goals title round-trip ---
        gid = s.post(f"{BASE}/api/goals", json={"title": "g1", "subtitle": "s"}, timeout=10).json()["id"]
        r = s.post(f"{BASE}/api/goals/{gid}", json={"title": "g1b"}, timeout=10)
        check("goal title patch 200", r.status_code == 200, r.text[:80])
        gl = s.get(f"{BASE}/api/goals", timeout=10).json()
        grow = next((x for x in gl if x["id"] == gid), None)
        check("goal title round-trips", grow is not None and grow["title"] == "g1b",
              str(grow))

        # --- subagent gate default disabled ---
        names = [x["function"]["name"] for x in toolsmod.TOOL_SCHEMAS]
        check("subagent schema absent by default",
              "subagent.spawn" not in names)
        ok, out = toolsmod.execute(uid, "subagent.spawn", {"task": "x"},
                                   store, None, {}, None)
        check("execute refuses when disabled",
              ok is False and "subagents disabled" in str(out), str(out))

        # enabled negative control via subprocess
        env2 = dict(env, TROUBADOUR_SUBAGENT_ENABLED="true")
        code = ("import os,sys; sys.path.insert(0,'.'); "
                "from agentcore.tools import TOOL_SCHEMAS; "
                "names=[x['function']['name'] for x in TOOL_SCHEMAS]; "
                "print('HAS_SPAWN' if 'subagent.spawn' in names else 'NO_SPAWN')")
        proc = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                              env=env2, capture_output=True, text=True)
        check("subagent schema present when enabled",
              "HAS_SPAWN" in (proc.stdout or ""), (proc.stdout or "") + (proc.stderr or ""))

        # --- idea.add marks source=agent ---
        # trigger via tool execute
        ok, out = toolsmod.execute(uid, "idea.add", {"title": "agent idea", "body": "b"},
                                   store, None, {"_vault": None}, None)
        # need sandbox? idea.add doesn't use sandbox. ok should be True
        check("idea.add tool works in-process", ok is True, str(out))
        lst = store.idea_list(uid)
        agent_rows = [x for x in lst if x["title"] == "agent idea"]
        check("idea.add tool stores source=agent",
              agent_rows and agent_rows[0].get("source") == "agent",
              str(agent_rows))

        # --- nightly test ---
        # reset nightly_last=0, quiet off, not paused
        store.settings_put(uid, {"nightly_last": 0, "proactive": "all",
                                 "quiet_hours": {"on": False, "start": "01:00", "end": "05:00"}})
        # ensure paused false
        store.settings_put(uid, {"paused": False})
        main_chat = store.assistant_chat(uid)
        # count feed digest before
        def digest_count():
            return len([x for x in store.feed_list(uid, after_id=0)
                        if x["kind"] == "digest" and x.get("important")])
        before = digest_count()
        # wait for nightly fire
        fired = False
        for _ in range(40):
            time.sleep(0.5)
            if digest_count() > before:
                fired = True
                break
            evs = store.events_after(main_chat, 0)
            if any(e.get("type") == "assistant_message" for e in evs):
                # maybe feed not yet? wait a bit
                time.sleep(1.0)
                if digest_count() > before:
                    fired = True
                    break
        check("nightly fires (digest row appears)", fired,
              f"before={before} after={digest_count()}")
        # nightly_last advanced
        st = store.settings_get(uid)
        check("nightly_last advances", float(st.get("nightly_last") or 0) > 0,
              str(st.get("nightly_last")))
        # cadence control: no second fire within 24h
        dc = digest_count()
        time.sleep(3.0)
        check("cadence control: no second fire", digest_count() == dc,
              f"{dc}->{digest_count()}")

        # --- paused user skipped ---
        s2 = requests.Session()
        r = s2.post(f"{BASE}/api/register", json={"email": EMAIL2, "password": PASSWORD}, timeout=10)
        check("register2", r.status_code == 201, r.text[:80])
        uid2 = store.get_user_by_email(EMAIL2)["id"]
        store.settings_put(uid2, {"base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                                  "api_key": "sk", "model": "fake",
                                  "nightly_last": 0, "paused": True,
                                  "proactive": "all",
                                  "quiet_hours": {"on": False, "start": "01:00", "end": "05:00"}})
        main_chat2 = store.assistant_chat(uid2)
        before2 = len([x for x in store.feed_list(uid2, after_id=0) if x["kind"] == "digest"])
        # wait a few ticks
        time.sleep(6.0)
        after2 = len([x for x in store.feed_list(uid2, after_id=0) if x["kind"] == "digest"])
        evs2 = store.events_after(main_chat2, 0)
        has_turn = any(e.get("type") == "assistant_message" for e in evs2)
        check("paused user: no nightly turn", (not has_turn) and after2 == before2,
              f"turns={has_turn} feed {before2}->{after2}")

        # --- cron runs quietly in an internal channel (#38) ---
        # create cron with 1s cadence
        before_c = len([x for x in store.feed_list(uid, after_id=0) if x["kind"] == "digest"])
        cr = s.post(f"{BASE}/api/crons", json={"prompt": "cron prompt", "cron": "1"}, timeout=10)
        check("cron created", cr.status_code in (200, 201), cr.text[:80])
        # Wait for THIS cron's run to finish, not for any internal chat to show
        # a reply: a nightly or heartbeat turn could do that first (#104
        # review). The run row closes just before a digest would be posted
        # (engine.fire_cron), so settle a moment before counting digests.
        cron_c = (cr.json() or {}).get("id") if cr.status_code in (200, 201) else None
        fired_c, runs_c = False, []
        for _ in range(80):
            time.sleep(0.25)
            runs_c = store.cron_runs(uid, cron_c) if cron_c else []
            if any(r.get("finished_at") and r.get("status") in ("ok", "silent") for r in runs_c):
                fired_c = True
                break
        in_chan = fired_c and any(
            e.get("type") == "assistant_message"
            for e in store.events_after(store.internal_channel(uid, "Scheduled tasks"), 0))
        check("cron run finished in the internal Scheduled tasks channel (#38)",
              fired_c and in_chan, f"cron={cron_c} runs={runs_c[:2]} in_channel={in_chan}")
        time.sleep(1.0)
        after_c = len([x for x in store.feed_list(uid, after_id=0) if x["kind"] == "digest"])
        check("cron-completion stays quiet in internal channel (#38)",
              fired_c and after_c == before_c,
              f"fired={fired_c} feed {before_c}->{after_c}")

    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        novnc.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())