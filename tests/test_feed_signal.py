"""Regression suite for gh #43 (feed signal quality), port 8924.

Pins the four shipped-mechanism gaps of the issue at the layers that
own them:

1. dial discrimination: the cron-completion digest is NOT important,
   so a user on ``only-important`` gains no digest row while ``all``
   does (control). Runs with NIGHTLY disabled so nightly digests
   cannot contaminate the cron-row counts (documented difference from
   test_proactive.py, which enables nightly and keys on important).
2. the agent-facing feed.post tool: write class, gated by the same
   single-owner gate as every other writer; missing host hook returns
   an explicit failure, suppressed writes say "suppressed".
3. needs_you rows carry ref_id: a pending approval's feed row stores
   the approval id (Engine.gate in-process; approval id observed via
   the engine's own _pending map, resolved with engine.resolve).
4. what a finished user turn tells the person. Engine._surface_done writes
   gh #70's reply notice first -- one per turn, never gated by the proactive
   dial, suppressed only by a read cursor -- and only then gh #43's
   absence-driven work_done row, which keeps its hub-count gate because the
   dial owns that row and a watcher really does make a digest redundant.
   Pinned at the engine layer with an in-process Hub; the viewer case uses
   hub.subscribe, the same call the WS handler makes. gh #70 removed the two
   assertions that said a text-only reply and a watched chat earn nothing:
   both were the defect, and #70 is the case the dial must not reach.
5. blank-digest guard: nightly._digest_text strips blank assistant
   text so a turn that said nothing surfaces nothing.

Script-style like the other tests/: PASS/FAIL per check, exit code =
FAIL count. Self-booting private server, docker stub on PATH.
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

PORT = os.environ.get("TB_PORT", "8924")
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8927"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8925"))
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"feed43{int(time.time())}@x.io"
PASSWORD = "feed-pass-1"
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:160]}]" if detail else ""))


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
                                        "content": "digest text"}}]}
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


def feed_rows(store, uid, kind):
    return [x for x in store.feed_list(uid, after_id=0)
            if x["kind"] == kind]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-feed43-"))
    stub = write_stub(tmp)
    db_path = tmp / "t.db"
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(db_path),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sandboxes"),
               TROUBADOUR_CRON_ENABLED="true",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_CRON_TICK_S="2",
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

        from server.db import Store
        from server.bus import Hub
        from server.engine import Engine
        from agentcore import tools as toolsmod
        from server import feed as feedmod
        from server import nightly as nightlymod

        store = Store(str(db_path))
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        uid = store.get_user_by_email(EMAIL)["id"]
        store.settings_put(uid, {"base_url":
                                 f"http://127.0.0.1:{FAKE_PORT}/v1",
                                 "api_key": "sk", "model": "fake",
                                 "proactive": "all"})

        # --- 1. dial discrimination on the cron digest --------------
        # only-important first: the digest must NOT post.
        store.settings_put(uid, {"proactive": "only-important"})
        cr = s.post(f"{BASE}/api/crons",
                    json={"prompt": "cron oi", "cron": "1"}, timeout=10)
        check("cron created (only-important)",
              cr.status_code in (200, 201), cr.text[:80])
        time.sleep(12.0)  # several cron ticks + turn + wait_and_post
        oi_digests = feed_rows(store, uid, "digest")
        check("only-important: cron digest suppressed",
              len(oi_digests) == 0, f"rows={len(oi_digests)}")

        # #38: routine cron completion stays quiet even under proactive='all'
        # (it runs in an invisible internal channel; explicit feed.post surfaces).
        store.settings_put(uid, {"proactive": "all"})
        cr2 = s.post(f"{BASE}/api/crons",
                     json={"prompt": "cron all", "cron": "1"}, timeout=10)
        check("cron created (all)", cr2.status_code in (200, 201),
              cr2.text[:80])
        # Tied to THIS cron's run: its run row must close as ok or silent and
        # its reply must be in the Scheduled tasks channel. Any internal chat
        # with a reply could be a nightly or heartbeat turn (#104 review).
        cron2 = (cr2.json() or {}).get("id") if cr2.status_code in (200, 201) else None
        ran_internal, runs2 = False, []
        for _ in range(80):
            time.sleep(0.25)
            runs2 = store.cron_runs(uid, cron2) if cron2 else []
            if any(r.get("finished_at") and r.get("status") in ("ok", "silent") for r in runs2):
                ran_internal = any(
                    e.get("type") == "assistant_message"
                    for e in store.events_after(store.internal_channel(uid, "Scheduled tasks"), 0))
                break
        check("control: all runs cron quietly in internal channel (#38)", ran_internal,
              f"cron={cron2} runs={runs2[:2]}")
        time.sleep(1.0)  # the run row closes just before a digest would post
        rows = feed_rows(store, uid, "digest")
        check("routine cron does not post unrequested digest rows (#38)",
              ran_internal and len(rows) == 0,
              str([x["important"] for x in rows]))

        # --- 2. feed.post tool --------------------------------------
        names = [x["function"]["name"] for x in toolsmod.TOOL_SCHEMAS]
        check("feed.post in schema", "feed.post" in names, str(names[:6]))
        check("feed.post class write",
              toolsmod.TOOL_CLASS.get("feed.post") == "write",
              str(toolsmod.TOOL_CLASS.get("feed.post")))
        chat = store.assistant_chat(uid)
        cfg_fp = {"_vault": None, "_feed_post": feedmod.feed_post}
        ok, out = toolsmod.execute(uid, "feed.post",
                                   {"title": "found it", "body": "b",
                                    "kind": "found", "important": True},
                                   store, None, cfg_fp, chat)
        check("feed.post stores (important)",
              ok is True and "stored" in str(out), str(out)[:120])
        found = [x for x in feed_rows(store, uid, "found")
                 if x["title"] == "found it"]
        check("feed.post row exists", len(found) == 1, str(found)[:120])
        ok2, out2 = toolsmod.execute(uid, "feed.post",
                                     {"title": "t", "kind": "found",
                                      "important": True},
                                     store, None, {"_vault": None}, chat)
        check("feed.post without hook fails",
              ok2 is False and "feed" in str(out2), str(out2)[:120])
        store.settings_put(uid, {"proactive": "only-important"})
        ok3, out3 = toolsmod.execute(uid, "feed.post",
                                     {"title": "quiet", "kind": "found",
                                      "important": False},
                                     store, None, cfg_fp, chat)
        quiet = [x for x in feed_rows(store, uid, "found")
                 if x["title"] == "quiet"]
        check("feed.post suppressed under dial",
              ok3 is True and "suppress" in str(out3) and not quiet,
              f"{str(out3)[:60]} rows={len(quiet)}")
        store.settings_put(uid, {"proactive": "all"})

        # --- 3. needs_you carries ref_id ----------------------------
        eng = Engine(store=store, manager=None, hub=Hub(), vault=None)
        gate_out: list[str] = []

        def gated():
            gate_out.append(eng.gate(uid, chat, "shell", "write",
                                     {"cmd": "echo hi"}, "pin #43"))

        th = threading.Thread(target=gated, daemon=True)
        th.start()
        aid = None
        for _ in range(40):
            time.sleep(0.25)
            with eng._lock:
                if eng._pending:
                    aid = next(iter(eng._pending))
                    break
        check("approval pending observed", aid is not None, str(aid))
        # The engine registers _pending before it publishes the Feed row and
        # the approval_request event (#34). Wait (bounded) for the published
        # request, then assert the persisted row and its ref_id independently.
        published = False
        deadline = time.time() + 10
        while aid is not None and time.time() < deadline:
            if any(e.get("type") == "approval_request"
                   and (e.get("payload") or {}).get("approval_id") == aid
                   for e in store.events_after(chat, 0)):
                published = True
                break
            time.sleep(0.05)
        check("approval request published before asserts", published, str(aid))
        ny = [x for x in feed_rows(store, uid, "needs_you")][-1:]
        check("needs_you row exists", len(ny) == 1, str(ny)[:120])
        check("needs_you carries ref_id",
              len(ny) == 1 and ny[0].get("ref_id") == aid,
              str(ny[0].get("ref_id")) if ny else "no row")
        row = next((x for x in ny if x.get("ref_id") == aid), None)
        row_id = row["id"] if row is not None else None
        # Negative controls: a missing or wrong ref must not mark it seen.
        check("missing ref marks nothing",
              store.feed_mark_seen_ref(uid, None) is False)
        check("wrong ref marks nothing",
              store.feed_mark_seen_ref(uid, aid + 999) is False)
        # Re-query the row after the bad calls: ny above is a snapshot of dicts.
        fresh = [x for x in feed_rows(store, uid, "needs_you")
                 if x.get("id") == row_id]
        check("matching row still unread after bad refs",
              len(fresh) == 1 and fresh[0].get("seen_at") is None,
              f"matching rows={len(fresh)} seen={[x.get('seen_at') for x in fresh]}")
        if aid is not None:
            eng.resolve_approval(uid, aid, "deny")
        th.join(timeout=5)
        check("gate resolved deny", gate_out == ["deny"], str(gate_out))
        approval = store.approvals_get(aid) if aid is not None else None
        check("approval persisted resolved",
              bool(approval) and approval.get("status") == "resolved"
              and approval.get("decision") == "deny", str(approval)[:160])
        ny_after = feed_rows(store, uid, "needs_you")
        check("needs_you row resolved (seen)",
              bool(ny_after) and ny_after[-1].get("seen_at") is not None,
              str(ny_after[-1])[:120] if ny_after else "no row")

        # --- 4. absence-driven work_done surfacing ------------------
        c2 = s.post(f"{BASE}/api/chats",
                    json={"title": "surface chat"}, timeout=10).json()["id"]
        hub = eng.hub
        def surface(source, events, viewer=False):
            seq0 = (store.events_after(c2, 0) or [{"seq": 0}])[-1]["seq"]
            for t, p in events:
                store.events_append(c2, t, p)
            q = hub.subscribe(c2) if viewer else None
            try:
                eng._surface_done(uid, c2, source=source, seq0=seq0)
            finally:
                if q is not None:
                    hub.unsubscribe(c2, q)
            return feed_rows(store, uid, "work_done")

        # gh #70 rewrote this group, because two of the assertions below were
        # the defect and not the contract: "no tool events -> no surfacing"
        # said a plain reply may never notify, and "viewer present -> no
        # surfacing" said a connected socket means the person already read it.
        # What the layers now promise, one check each:
        long_text = "x" * 250
        before = len(feed_rows(store, uid, "work_done"))
        rows = surface("engine", [("tool_call", {"tool": "shell"}),
                                  ("assistant_message",
                                   {"text": "engine said"})])
        check("engine-source never surfaces", len(rows) == before)
        rows = surface("user", [("user_message", {"text": "hi"}),
                                ("assistant_message",
                                 {"text": "just chatting"})])
        notice = [x for x in rows if x["title"] == "Reply ready"]
        check("#70 text-only reply surfaces exactly one row",
              len(rows) == before + 1 and len(notice) == 1,
              f"{before}->{len(rows)}")
        check("#70 reply notice is not important and previews the reply",
              bool(notice) and not notice[-1]["important"]
              and notice[-1]["body"] == "just chatting", str(notice[-1:])[:120])
        before = len(feed_rows(store, uid, "work_done"))
        rows = surface("user", [("assistant_message", {"text": "unsolicited"})])
        # Not "earns nothing". The tail cannot prove authorship -- seq0 is taken
        # after the echo row is written, so no caller's tail ever holds a human
        # row -- and a machine-authored turn is excluded where the evidence
        # actually is: source != "user" above, and is_direct_chat for gh #38's
        # surfaces. Asserting silence here would pin a rule the code cannot have.
        check("a bare assistant row is a reply; authorship is the caller's test",
              [x["title"] for x in rows][before:] == ["Reply ready"],
              str([x["title"] for x in rows][before:])[:120])
        before = len(feed_rows(store, uid, "work_done"))
        rows = surface("user", [("user_message", {"text": "hi"}),
                                ("tool_call", {"tool": "shell"}),
                                ("assistant_message",
                                 {"text": long_text})], viewer=True)
        check("#70 a connected viewer does not suppress the reply",
              len(rows) == before + 1
              and [x["title"] for x in rows][before:] == ["Reply ready"],
              f"{before}->{len(rows)} {str([x['title'] for x in rows][before:])}")
        before = len(feed_rows(store, uid, "work_done"))
        rows = surface("user", [("tool_call", {"tool": "shell"}),
                                ("assistant_message",
                                 {"text": long_text})])
        wd = [x for x in rows if x["title"] == "Work done"]
        check("a tool turn that ends in a reply earns the notice, not the digest",
              len(rows) == before + 1 and not wd, f"{before}->{len(rows)}")
        # gh #43's row is not gone: it owns the turn that did work and stored no
        # reply the notice may claim. That is a real shape, not a contrivance --
        # a turn the person stopped keeps its harness-written "Stopped." row
        # (agentcore/loop.py), which is provenance, not an answer, while the
        # tool call it did is still worth one row. Long text here exercises the
        # documented 200 bound; the harness flag is what keeps the reply notice
        # from claiming the turn first.
        before = len(feed_rows(store, uid, "work_done"))
        rows = surface("user", [("user_message", {"text": "hi"}),
                                ("tool_call", {"tool": "shell"}),
                                ("assistant_message",
                                 {"text": long_text, "harness": True})])
        wd = [x for x in rows if x["title"] == "Work done"]
        check("absent tool turn with no reply still surfaces one row",
              len(rows) == before + 1 and len(wd) == 1, f"{before}->{len(rows)}")
        check("work_done body is the whole reply (#124 removed the cut)",
              len(wd[-1]["body"]) == 250 if wd else False,
              str(len(wd[-1]["body"])) if wd else "no row")
        check("work_done not important when clean",
              bool(wd) and not wd[-1]["important"])
        rows = surface("user", [("tool_call", {"tool": "shell"}),
                                ("error", {"text": "boom"})])
        err_rows = [x for x in rows if x["body"] == "boom"]
        check("error turn surfaces important",
              len(err_rows) == 1 and err_rows[0]["important"],
              str([(x["body"], x["important"]) for x in err_rows])[:120])

        # --- 5. blank digest guard ----------------------------------
        try:
            got = nightlymod._digest_text(
                [{"type": "assistant_message", "payload": {"text": "   "}}])
            check("blank assistant text yields empty digest",
                  got == "", repr(got))
            got2 = nightlymod._digest_text(
                [{"type": "assistant_message", "payload": {"text": " ok "}},
                 {"type": "tool_call", "payload": {}}])
            check("real text survives guard", got2 == "ok", repr(got2))
        except AttributeError as exc:
            check("blank assistant text yields empty digest", False,
                  f"AttributeError: {exc}")
            check("real text survives guard", False, "helper missing")

        # --- 5b. _fire blank-digest branch: post nothing, cadence moves
        import types
        real_deps = nightlymod.deps

        class _StubEngine:
            text = "   "

            def user_busy(self, u):
                return False
            def user_busy_human(self, u):
                return False

            def submit_user_message(self, u, c, prompt, source="user",
                                    label=None):
                store.events_append(c, "assistant_message",
                                    {"text": self.text})

            def is_busy(self, c):
                return False

        try:
            for c_row in store.cron_list(uid):
                store.cron_delete(uid, c_row["id"])
            check("5b: crons cleared", not store.cron_list(uid))
            c_main = store.assistant_chat(uid)

            def quiesced(c, limit=20.0):
                last, stable, t0 = -1, 0, time.time()
                while time.time() - t0 < limit:
                    evs = store.events_after(c, 0)
                    seq = evs[-1]["seq"] if evs else 0
                    if seq == last:
                        stable += 1
                        if stable >= 3:
                            return True
                    else:
                        last, stable = seq, 0
                    time.sleep(0.4)
                return False

            check("5b: main chat quiesced", quiesced(c_main))
            _stub = _StubEngine()
            nightlymod.deps = types.SimpleNamespace(store=store,
                                                    engine=_stub)
            nightlymod._fire(uid)
            nd = [x for x in feed_rows(store, uid, "digest")
                  if x["title"] == "Nightly digest"]
            check("nightly blank posts nothing", not nd, str(nd)[:120])
            advanced = (store.settings_get(uid).get("nightly_last")
                        or 0) > 0
            check("nightly blank still advances cadence", advanced,
                  str(store.settings_get(uid).get("nightly_last")))
            # Positive control: the turn's last assistant text is real
            # (quiescence holds: crons deleted, no other writers), so
            # the digest must post it.
            store.settings_set_nightly_last(uid, 0)
            _stub.text = "digest 43 real"
            nightlymod._fire(uid)
            got = [x for x in feed_rows(store, uid, "digest")
                   if x["body"] == "digest 43 real"]
            check("nightly real text posts digest (control)",
                  len(got) == 1 and bool(got[0]["important"]),
                  str(got)[:140])
        finally:
            nightlymod.deps = real_deps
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
