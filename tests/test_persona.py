"""Regression suite for gh #48 (first-login persona flow), port 8944.

Pins the issue's four accepted behaviors at the layers that own them:

1. Anchored main chat: register creates one kind='assistant' chat that
   is always first in chats_list, is not renamable/deletable, and is
   what cron/nightly/digests target (the recency-drift regression is
   pinned: a side chat touched later does not steal the anchor). A
   startup migration backfills the anchor for pre-upgrade users
   (promote most-recently-updated chat; insert one for chat-less
   users) and is idempotent across reopens.
2. First-login detection + greeting: /api/me carries fresh +
   agent_name; fresh = no HUMAN user_message anywhere and SOUL empty
   (engine-source turns do not count - gh #42). POST /api/greeting
   claims once (greeted_at), refuses while unconfigured without
   burning the claim, and runs the turn with source='engine' +
   label 'First meeting'.
3. persona.write tool: sensitive-write class (always gated); the gate
   purpose shows the before/after of SOUL.md; execution sets
   settings.agent_name, REPLACES SOUL.md, APPENDS IDENTITY.md. The
   prompt gains "Your name is {name}." and persona.write guidance.
4. New-chat API default is kind='side' since #63: `main` was a stamp for
   rows predating the #48 anchor, `chat_create` defaults to `side` and
   refuses `assistant`, so no caller can mint a second anchor.
   POST /api/persona/interview re-runs the interview on the anchor.

Script-style like the other tests/: PASS/FAIL per check, exit code =
FAIL count. Self-booting private server, docker stub on PATH, scripted
FakeLLM. Safe-wrapped: a missing mechanism reports FAIL, never aborts.
"""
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
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8944")
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8947"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8945"))
BASE = f"http://127.0.0.1:{PORT}"
STAMP = int(time.time())
EMAIL = f"persona48{STAMP}@x.io"
EMAIL2 = f"persona48b{STAMP}@x.io"
PASSWORD = "persona-pass-1"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:160]}]" if detail else ""))


def safe(name: str, fn) -> None:
    """check() that reports a raised mechanism as FAIL, never aborts."""
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 - red-tree reporting
        ok, detail = False, repr(exc)[:180]
    check(name, ok, detail)


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    """Scripted reply: plain assistant text, every call."""

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        out = {"choices": [{"message": {"role": "assistant",
                                        "content": "hello there"}}]}
        payload = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def write_stub(tmp: Path):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'LOG="${TB_EXEC_LOG:-/dev/null}"\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
        '  exec) printf "exec %s\\n" "$*" >> "$LOG"; cat >/dev/null;'
        ' echo ok ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def events_of(s, chat_id, type_, pred=lambda p: True):
    r = s.get(f"{BASE}/api/chats/{chat_id}/events?after=0", timeout=10)
    data = r.json()
    rows = data if isinstance(data, list) else data.get("events", [])
    return [e for e in rows if e["type"] == type_ and pred(e["payload"])]


def wait_events(s, chat_id, type_, pred=lambda p: True, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = events_of(s, chat_id, type_, pred)
        if rows:
            return rows
        time.sleep(0.25)
    return []


def anchor_id(chats):
    a = [c for c in chats if c.get("kind") == "assistant"]
    return a[0]["id"] if a else (chats[0]["id"] if chats else None)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-persona48-"))
    stub = write_stub(tmp)
    db_path = tmp / "t.db"
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(db_path),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sandboxes"),
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_SUBAGENT_ENABLED="false")
    os.environ.update({k: env[k] for k in env
                       if k.startswith("TROUBADOUR_")})
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    for h in (fake, novnc):
        threading.Thread(target=h.serve_forever, daemon=True).start()
    try:
        for _ in range(80):
            time.sleep(0.25)
            try:
                if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                pass
        else:
            check("server boot", False, "timeout")
            return 1

        # Imported here, after the TROUBADOUR_* env is in os.environ: the
        # config module reads those at import time, and an earlier import
        # would pin this process's memory root to the default path while
        # the server subprocess reads the suite's tmp root (gh #65 sweep
        # receipt -- an in-process memory_write went invisible to /api/me).
        from server.db import ANCHOR_TITLE, Store
        from agentcore import prompts, tools as toolsmod

        store = Store(str(db_path))
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        uid = store.get_user_by_email(EMAIL)["id"]

        # --- 1. anchored main chat (register) ------------------------
        def c_anchor():
            chats = s.get(f"{BASE}/api/chats", timeout=10).json()
            first = chats[0] if chats else {}
            # gh #64 moved the anchor's displayed name to one home,
            # server/db.ANCHOR_TITLE; the suite imports that owner rather
            # than re-typing the old literal "Assistant" here.
            return (first.get("kind") == "assistant"
                    and first.get("title") == ANCHOR_TITLE), str(chats)[:150]
        safe("register creates anchor chat first", c_anchor)
        chats = s.get(f"{BASE}/api/chats", timeout=10).json()
        a_id = anchor_id(chats)

        def c_me_fresh():
            me = s.get(f"{BASE}/api/me", timeout=10).json()
            return ("fresh" in me and me.get("fresh") is True
                    and me.get("agent_name") == ""), json.dumps(me)[:150]
        safe("/api/me carries fresh + agent_name", c_me_fresh)

        # --- 2. greeting ------------------------------------------------
        def c_greet_unconf():
            g = s.post(f"{BASE}/api/greeting", timeout=10).json()
            unstarted = g.get("started") is False
            evs = events_of(s, a_id, "user_message") if a_id else []
            return unstarted and not evs, json.dumps(g)[:120]
        safe("greeting refused while unconfigured, nothing stored",
             c_greet_unconf)

        store.settings_put(uid, {"base_url":
                                 f"http://127.0.0.1:{FAKE_PORT}/v1",
                                 "api_key": "sk", "model": "fake"})

        def c_greet_start():
            g = s.post(f"{BASE}/api/greeting", timeout=10).json()
            return g.get("started") is True, json.dumps(g)[:120]
        safe("greeting starts once configured (claim survives refuse)",
             c_greet_start)

        eng = wait_events(s, a_id, "user_message",
                          lambda p: p.get("source") == "engine"
                          and p.get("label") == "First meeting")
        safe("greeting turn stored source=engine label=First meeting",
             lambda: (bool(eng), str(eng[:1])[:150]))
        rep = wait_events(s, a_id, "assistant_message")
        safe("greeting produced an assistant reply", lambda: (bool(rep),
             str(rep[:1])[:150]))

        def c_greet_once():
            g = s.post(f"{BASE}/api/greeting", timeout=10).json()
            evs = events_of(s, a_id, "user_message",
                            lambda p: p.get("label") == "First meeting")
            return g.get("started") is False and len(evs) == 1, \
                json.dumps(g)[:80] + f" ev={len(evs)}"
        safe("greeting claims once (idempotent)", c_greet_once)

        # --- 3. fresh semantics ---------------------------------------
        s2 = requests.Session()
        s2.post(f"{BASE}/api/register",
                json={"email": EMAIL2, "password": PASSWORD}, timeout=10)
        uid2 = store.get_user_by_email(EMAIL2)["id"]
        store.settings_put(uid2, {"base_url":
                                  f"http://127.0.0.1:{FAKE_PORT}/v1",
                                  "api_key": "sk", "model": "fake"})
        s2.post(f"{BASE}/api/greeting", timeout=10)
        chats2 = s2.get(f"{BASE}/api/chats", timeout=10).json()
        a2 = anchor_id(chats2)
        if a2 is None:  # red tree has no anchor: any chat will hold rows
            a2 = s2.post(f"{BASE}/api/chats", json={"title": "fallback"},
                         timeout=10).json()["id"]
        wait_events(s2, a2, "assistant_message")

        def c_fresh_engine_only():
            me = s2.get(f"{BASE}/api/me", timeout=10).json()
            return me.get("fresh") is True, json.dumps(me)[:120]
        safe("engine-only turns keep fresh=true (#42)", c_fresh_engine_only)

        store.events_append(a2, "user_message", {"text": "hi"})

        def c_fresh_human():
            me = s2.get(f"{BASE}/api/me", timeout=10).json()
            return me.get("fresh") is False, json.dumps(me)[:120]
        safe("human message flips fresh=false", c_fresh_human)

        store.memory_write(uid, "SOUL", "calm and direct\n")

        def c_fresh_soul():
            me = s.get(f"{BASE}/api/me", timeout=10).json()
            return me.get("fresh") is False, json.dumps(me)[:120]
        safe("non-empty SOUL flips fresh=false", c_fresh_soul)

        # --- 4. anchor guards + ordering + drift ------------------------
        side = s.post(f"{BASE}/api/chats",
                      json={"title": "Side drift", "kind": "side"},
                      timeout=10).json()
        store._conn.execute("UPDATE chats SET updated_at = updated_at + "
                            "100000 WHERE id = ?", (side["id"],))
        store._conn.commit()

        def c_order():
            chats = s.get(f"{BASE}/api/chats", timeout=10).json()
            return chats[0].get("kind") == "assistant", str(
                [(c['title'], c['kind']) for c in chats])[:150]
        safe("anchor first despite newer side chat", c_order)

        cr = s.post(f"{BASE}/api/crons",
                    json={"prompt": "drift check", "cron": "1"},
                    timeout=10)
        cron_id = cr.json().get("id") if cr.status_code in (200, 201) \
            else None

        cron_chat_box = []

        def c_cron_target():
            rr = s.post(f"{BASE}/api/crons/{cron_id}/run", timeout=15)
            body = rr.json()
            cid = body.get("chat_id")
            cron_chat_box.append(cid)
            ch = store.chat_get(uid, cid) if cid else None
            # #38: scheduled tasks run in an invisible internal channel,
            # never polluting the anchor chat or newer side chats.
            return (rr.status_code == 200 and cid is not None
                    and cid not in (a_id, side["id"])
                    and bool(ch and ch.get("internal"))), \
                json.dumps(body)[:120]
        safe("cron run targets an internal channel, not anchor or side chat (#38)",
             c_cron_target)
        cron_cid = cron_chat_box[0] if cron_chat_box else a_id
        sched = wait_events(s, cron_cid, "user_message",
                            lambda p: p.get("label") == "Scheduled task")
        safe("scheduled turn landed on the internal cron channel (#38)",
             lambda: (bool(sched), str(sched[:1])[:150]))
        on_side = events_of(s, side["id"], "user_message")
        safe("newer side chat received nothing",
             lambda: (not on_side, str(on_side[:1])[:150]))

        def c_rename_blocked():
            rr = s.patch(f"{BASE}/api/chats/{a_id}",
                         json={"title": "Mine now"}, timeout=10)
            kept = any(c["id"] == a_id
                       for c in s.get(f"{BASE}/api/chats",
                                      timeout=10).json())
            return rr.status_code >= 400 and "assistant" in \
                rr.text.lower() and kept, f"{rr.status_code} {rr.text[:80]}"
        safe("anchor rename blocked with reason", c_rename_blocked)

        def c_delete_blocked():
            rr = s.delete(f"{BASE}/api/chats/{a_id}", timeout=10)
            kept = any(c["id"] == a_id
                       for c in s.get(f"{BASE}/api/chats",
                                      timeout=10).json())
            return rr.status_code >= 400 and kept, \
                f"{rr.status_code} {rr.text[:80]}"
        safe("anchor delete blocked", c_delete_blocked)

        def c_side_deletable():
            rr = s.delete(f"{BASE}/api/chats/{side['id']}", timeout=10)
            return rr.status_code == 200, f"{rr.status_code}"
        safe("control: ordinary chat still deletable", c_side_deletable)

        def c_default_main():
            cc = s.post(f"{BASE}/api/chats", json={"title": "Plain"},
                        timeout=10).json()
            return cc.get("kind") == "side", json.dumps(cc)[:120]
        safe("POST /chats defaults to kind=side (gh #63)", c_default_main)

        # --- 5. interview re-entry --------------------------------------
        def c_interview():
            rr = s.post(f"{BASE}/api/persona/interview", timeout=15)
            return rr.status_code == 200, json.dumps(rr.json())[:120] \
                if rr.headers.get("content-type", "").startswith(
                    "application/json") else f"{rr.status_code}"
        safe("persona interview route exists", c_interview)
        iv = wait_events(s, a_id, "user_message",
                         lambda p: p.get("label") == "Persona update")
        safe("interview turn carries source marker on anchor",
             lambda: (bool(iv) and iv[-1]["payload"].get("source")
                      == "engine", str(iv[-1:])[:150]))

        # --- 6. persona.write tool (isolated store) ----------------------
        tdb = tmp / "t2.db"
        st = Store(str(tdb))
        cuid = st.create_user("solo@x.io", "hunter22")

        def c_create_anchor():
            rows = st.chats_list(cuid)
            return (len(rows) == 1 and rows[0]["kind"] == "assistant"
                    and rows[0]["title"] == ANCHOR_TITLE), str(rows)[:150]
        safe("create_user inserts the anchor", c_create_anchor)

        safe("assistant_chat stable",
             lambda: (st.assistant_chat(cuid) == st.assistant_chat(cuid)
                      == st.chats_list(cuid)[0]["id"], ""))

        safe("TOOL_CLASS persona.write sensitive-write",
             lambda: (toolsmod.TOOL_CLASS.get("persona.write")
                      == "sensitive-write",
                      str(toolsmod.TOOL_CLASS.get("persona.write"))))

        st.memory_write(cuid, "SOUL", "# SOUL\nold soul text\n")
        st.memory_write(cuid, "IDENTITY", "# IDENTITY\nborn free\n")

        def c_purpose():
            old = st.memory_read(cuid, "SOUL")
            soul = "calm, brave, concise."
            p = toolsmod.approval_purpose(
                cuid, "persona.write",
                {"name": "Veda", "soul": soul}, st)
            want = f"SOUL.md ({len(old)} -> {len(soul)} chars)"
            return ("SOUL.md" in p and want in p and "old soul" in p
                    and "calm, brave" in p), p[:150]
        safe("gate purpose shows SOUL before/after", c_purpose)

        def c_purpose_default():
            args = {"command": "ls"}
            p = toolsmod.approval_purpose(cuid, "shell", args, st)
            want = "shell " + json.dumps(args)[:140]
            return p == want, f"{p[:80]!r} != {want[:80]!r}"
        safe("default purpose byte-identical to old inline form",
             c_purpose_default)

        ok, out = toolsmod.execute(
            cuid, "persona.write",
            {"name": "Veda", "soul": "calm, brave, concise.",
             "identity": "ex-librarian"}, st, None, {}, None)
        safe("persona.write executes", lambda: (bool(ok), str(out)[:120]))

        def c_persona_state():
            name = st.settings_get(cuid)["agent_name"]
            soul = st.memory_read(cuid, "SOUL")
            ident = st.memory_read(cuid, "IDENTITY")
            return (name == "Veda" and soul == "calm, brave, concise."
                    and "born free" in ident and "ex-librarian" in ident
                    ), f"name={name!r} soul={soul!r} id={ident!r}"[:150]
        safe("persona sets name, REPLACES SOUL, APPENDS IDENTITY",
             c_persona_state)

        okn, outn = toolsmod.execute(cuid, "persona.write",
                                     {"name": "", "soul": "x"}, st,
                                     None, {}, None)
        safe("persona.write rejects empty name",
             lambda: (not okn, str(outn)[:120]))
        oks, outs = toolsmod.execute(cuid, "persona.write",
                                     {"name": "V", "soul": ""}, st,
                                     None, {}, None)
        safe("persona.write rejects empty soul",
             lambda: (not oks, str(outs)[:120]))

        # --- 7. prompt contract ------------------------------------------
        def c_prompt_named():
            text = prompts.system(cuid, st)
            lines = text.splitlines()
            return (lines[0] == "Your purpose is to make your user's "
                    "life better." and "Your name is Veda." in text
                    and "persona.write" in text), text[:120]
        safe("prompt: fixed line + name + persona.write guidance",
             c_prompt_named)

        def c_prompt_unnamed():
            fresh_uid = st.create_user("blank@x.io", "hunter22")
            text = prompts.system(fresh_uid, st)
            return "Your name is" not in text, text[:100]
        safe("prompt: no name line before persona exists",
             c_prompt_unnamed)

        def c_greeting_contract():
            g = prompts.GREETING
            need = ("persona.write" in g and "maybe later" in g
                    and "idea.add" in g)
            return need, g[:140]
        safe("GREETING prompt contracts the interview + fallback",
             c_greeting_contract)

        # --- 8. migration backfill ---------------------------------------
        m1 = tmp / "m1.db"
        sm = Store(str(m1))
        u_old = sm.create_user("old@x.io", "hunter22")
        u_bare = sm.create_user("bare@x.io", "hunter22")
        # simulate pre-upgrade rows: drop the anchors, give u_old chats
        sm._conn.execute("DELETE FROM chats WHERE user_id IN "
                         "(SELECT id FROM users WHERE 1)")
        now = int(time.time())
        for t, upd in (("older", now - 100), ("busier", now)):
            sm._conn.execute(
                "INSERT INTO chats (user_id, title, kind, created_at, "
                "updated_at) VALUES (?, ?, 'main', ?, ?)",
                (u_old, t, now - 200, upd))
        sm._conn.commit()
        sm2 = Store(str(m1))

        def c_migrate_promote():
            rows = sm2.chats_list(u_old)
            a = [c for c in rows if c["kind"] == "assistant"]
            return (len(a) == 1 and a[0]["title"] == "busier"
                    and rows[0]["id"] == a[0]["id"]), str(rows)[:150]
        safe("migration promotes most-recent chat (idempotent store)",
             c_migrate_promote)

        def c_migrate_bare():
            rows = sm2.chats_list(u_bare)
            return (len(rows) == 1 and rows[0]["kind"] == "assistant"
                    and rows[0]["title"] == ANCHOR_TITLE), str(rows)[:150]
        safe("migration inserts an anchor for chat-less users",
             c_migrate_bare)

        sm3 = Store(str(m1))

        def c_migrate_idem():
            rows = sm3.chats_list(u_old)
            a = [c for c in rows if c["kind"] == "assistant"]
            return len(a) == 1, str(rows)[:120]
        safe("migration is idempotent across reopens", c_migrate_idem)

        return sum(1 for _, okv, _ in RESULTS if not okv)
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        fake.shutdown()
        novnc.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    fails = main()
    print(f"TOTAL {len(RESULTS)} FAIL {fails}")
    sys.exit(fails)
