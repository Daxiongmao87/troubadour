"""GitHub #24 regression: manager instruments to inspect a worker's stint.

Pins the five worker->manager legibility invariants:
1. _project_public / project.status exposes chat_id and manager_chat_id.
2. project.evidence(project_id, after_seq?, limit?) returns the worker's tool
   calls and outputs in order (reusing acceptance.checks_run) with next_after
   pagination, same-user non-probe scoping, and read-class gating.
3. Stint reports are stored whole, however long: no cut, nothing withheld.
4. A tool_result is stored whole (no write-time truncation); project.evidence
   announces a cut only where the stored row carries the truncated flag.
5. When cross_chat_reads is off, project.evidence drops from schemas_for, direct
   calls refuse, and _review_message explicitly names the blind spot.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, tools  # noqa: E402
from server import config, deps  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:180]}")


class Hub:
    def publish(self, chat_id, ev):
        pass

    def count(self, chat_id):
        return 1


class Sandbox:
    def __init__(self, outputs: dict[str, str]):
        self.outputs = outputs

    def ensure(self, uid):
        return {"mode": "stub"}

    def run(self, uid, cmd, stdin=None):
        return {"rc": 0, "out": self.outputs.get(cmd, f"ran:{cmd}"), "err": ""}

    def get_takeover(self, uid):
        return False


MARKER = "WORKER-EVIDENCE-MARKER-94821"
LONG_OUT = "BEGIN-LONG-" + ("Z" * 5180) + "-END-TAIL"
MED_REPORT = ("M" * 4150) + " TAIL-4150 [project: done]"
HUGE_TAIL = "UNIQUE-FINAL-TAIL-99201"
HUGE_REPORT = ("H" * 6400) + f"\n{HUGE_TAIL}\n[project: done]"

tmp = Path(tempfile.mkdtemp(prefix="tbev24-"))
config.UPLOAD_ROOT = str(tmp / "uploads")
config.SANDBOX_ROOT = tmp / "sand"
store = Store(str(tmp / "d.db"))
deps.store = store
uid = store.create_user("owner@e.dev", "pass-123")
other = store.create_user("other@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k",
                         "model": "m", "proactive": "all",
                         "context_window": 32768, "cross_chat_reads": True})
sandbox = Sandbox({
    "cat marker.txt": MARKER,
    "cat huge.txt": LONG_OUT,
})
eng = Engine(store, sandbox, Hub())
prev_sub = tools.SUBAGENT_ENABLED
tools.SUBAGENT_ENABLED = True
prev_chat = client.chat


def wait_for(fn, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.03)
    return fn()


try:
    mgr_chat = store.chat_create(uid, "manager", "side")["id"]
    cfg = eng._cfg(uid)

    # 1. Boot a project whose worker runs commands via the real loop/engine.
    proj = store.project_add(uid, "Audit target", "Verify marker output",
                             time.time(), manager_chat_id=mgr_chat,
                             ask="Show marker output and report")
    pid = proj["id"]
    wchat = proj["chat_id"]

    # Red control & worker stint: worker runs shell commands (normal + >4000B)
    # and finishes with a 4150-char report (above the old 1500 silent cut).
    step = [0]

    def worker_chat(c, messages, schemas=None, on_delta=None, **kw):
        last = [m for m in messages if m.get("role") == "user"][-1]
        if "Supervision check" not in str(last.get("content")):
            return {"content": "ok", "reasoning": None, "tool_calls": [], "usage": {}}
        step[0] += 1
        if step[0] == 1:
            return {"content": None, "reasoning": None, "usage": {},
                    "tool_calls": [
                        {"id": "c1", "name": "shell.readonly",
                         "arguments": json.dumps({"cmd": "cat marker.txt"})},
                        {"id": "c2", "name": "shell.readonly",
                         "arguments": json.dumps({"cmd": "cat huge.txt"})},
                    ]}
        return {"content": MED_REPORT, "reasoning": None, "tool_calls": [], "usage": {}}

    client.chat = worker_chat
    eng._project_tick(store.project_get(pid))
    check("worker stint completed into review",
          wait_for(lambda: store.project_get(pid)["status"] == "review"),
          str(store.project_get(pid)["status"]))

    # 2. Red control: chat.read renders tool output as 'ok' without the marker.
    ok_cr, out_cr = tools.execute(uid, "chat.read", {"chat_id": wchat},
                                  store, sandbox, cfg, mgr_chat)
    check("red control: chat.read shows ok and omits marker text",
          ok_cr and "-> ok" in out_cr and MARKER not in out_cr,
          out_cr[:180])

    # 3. _project_public / project.status exposes chat_id and manager_chat_id.
    ok_st, out_st = tools.execute(uid, "project.status", {"project_id": pid},
                                  store, sandbox, cfg, mgr_chat)
    pub = json.loads(out_st) if ok_st else {}
    check("project.status exposes worker chat_id and manager_chat_id",
          ok_st and pub.get("chat_id") == wchat and pub.get("manager_chat_id") == mgr_chat,
          f"chat_id={pub.get('chat_id')} mgr={pub.get('manager_chat_id')}")

    # 4. Same-user non-probe contract on chat.read and project.evidence.
    ok_f_chat, msg_f_chat = tools.execute(other, "chat.read", {"chat_id": wchat},
                                          store, sandbox, cfg, mgr_chat)
    ok_m_chat, msg_m_chat = tools.execute(other, "chat.read", {"chat_id": 999999},
                                          store, sandbox, cfg, mgr_chat)
    check("chat.read non-probe contract holds for worker chat_id",
          (not ok_f_chat) and (not ok_m_chat) and msg_f_chat == msg_m_chat == "chat not found",
          f"foreign={msg_f_chat!r} missing={msg_m_chat!r}")

    ok_f_ev, msg_f_ev = tools.execute(other, "project.evidence", {"project_id": pid},
                                      store, sandbox, cfg, mgr_chat)
    ok_m_ev, msg_m_ev = tools.execute(other, "project.evidence", {"project_id": 999999},
                                      store, sandbox, cfg, mgr_chat)
    check("project.evidence non-probe contract matches missing project",
          (not ok_f_ev) and (not ok_m_ev) and msg_f_ev == msg_m_ev == "project not found",
          f"foreign={msg_f_ev!r} missing={msg_m_ev!r}")

    # 5. project.evidence returns the real marker output and flags write-time truncation.
    ok_ev, out_ev = tools.execute(uid, "project.evidence", {"project_id": pid},
                                  store, sandbox, cfg, mgr_chat)
    ev_data = json.loads(out_ev) if ok_ev else {}
    ev_checks = ev_data.get("checks") or []
    check("project.evidence returns worker marker text (not tool -> ok)",
          ok_ev and len(ev_checks) == 2
          and ev_checks[0]["name"] == "shell.readonly"
          and MARKER in ev_checks[0]["output"],
          out_ev[:200])

    # The stored event holds the whole output; project.evidence reports it as is.
    tr_rows = [e for e in store.events_after(wchat, 0)
               if e["type"] == "tool_result" and e["payload"].get("call_id") == "c2"]
    tr_pl = tr_rows[-1]["payload"] if tr_rows else {}
    check("loop.py stores a >4000 tool_result whole: no truncated flag, full output",
          not tr_pl.get("truncated") and tr_pl.get("output") == LONG_OUT,
          f"keys={sorted(tr_pl.keys())} len={len(tr_pl.get('output') or '')}")
    check("project.evidence returns the whole >4000 output with no truncation notice",
          len(ev_checks) >= 2 and ev_checks[1].get("output") == LONG_OUT
          and not ev_checks[1].get("truncated")
          and "truncation_notice" not in ev_checks[1],
          str(ev_checks[1])[:200] if len(ev_checks) >= 2 else str(ev_checks))

    # 6. Medium report (4150 chars) survives intact (no silent 1500 cut).
    row_med = store.project_get(pid)
    check("4150-char report is not silently cut to 1500 chars",
          "TAIL-4150" in (row_med["last_report"] or "")
          and len(row_med["last_report"] or "") > 4000,
          f"len={len(row_med['last_report'] or '')}")

    # 7. A huge report is kept whole: no cap on last_report, so the manager
    #    reads all of it in its request.
    proj2 = store.project_add(uid, "Huge report", "Write long report",
                              time.time(), manager_chat_id=mgr_chat)
    pid2 = proj2["id"]
    wchat2 = proj2["chat_id"]

    def huge_chat(c, messages, schemas=None, on_delta=None, **kw):
        last = [m for m in messages if m.get("role") == "user"][-1]
        if "Supervision check" in str(last.get("content")):
            return {"content": HUGE_REPORT, "reasoning": None, "tool_calls": [], "usage": {}}
        return {"content": "ok", "reasoning": None, "tool_calls": [], "usage": {}}

    client.chat = huge_chat
    eng._project_tick(store.project_get(pid2))
    check("huge report stint completed", wait_for(
        lambda: len(store.project_get(pid2)["last_report"] or "") > 0))
    rep2 = store.project_get(pid2)["last_report"] or ""
    check("a huge report is stored whole: nothing withheld, tail intact",
          rep2.startswith("H") and HUGE_TAIL in rep2 and "[truncated:" not in rep2
          and len(rep2) >= len(HUGE_REPORT) - 40,
          f"len={len(rep2)} of {len(HUGE_REPORT)}")

    # 8. Pagination (next_after) + legacy 4000-char row truncation detection.
    proj3 = store.project_add(uid, "Paged project", "Run 5 checks",
                              time.time(), manager_chat_id=mgr_chat)
    pid3 = proj3["id"]
    wchat3 = proj3["chat_id"]
    for i in range(1, 6):
        cid = f"p{i}"
        store.events_append(wchat3, "tool_call",
                            {"call_id": cid, "name": "shell",
                             "args": {"cmd": f"step-{i}"}})
        out_txt = ("L" * 4000) if i == 3 else f"result-{i}-marker"
        # Legacy row (no truncated key) for i==3 to test 4000-char detection
        store.events_append(wchat3, "tool_result",
                            {"call_id": cid, "ok": True, "output": out_txt})

    collected = []
    after = 0
    pages = 0
    while pages < 10:
        pages += 1
        ok_p, out_p = tools.execute(uid, "project.evidence",
                                    {"project_id": pid3, "after_seq": after, "limit": 2},
                                    store, sandbox, cfg, mgr_chat)
        if not ok_p:
            break
        d = json.loads(out_p)
        collected.extend(d["checks"])
        if not d.get("more"):
            break
        assert d["next_after"] > after, f"cursor did not advance: {d}"
        after = d["next_after"]

    check("project.evidence paginates cleanly across pages with next_after",
          pages == 3 and len(collected) == 5
          and [json.loads(c["args"])["cmd"] for c in collected] == [f"step-{i}" for i in range(1, 6)],
          f"pages={pages} count={len(collected)}")
    check("a 4000-char tool_result without the stored flag is reported whole",
          len(collected) >= 3 and not collected[2].get("truncated")
          and "truncation_notice" not in collected[2],
          str(collected[2] if len(collected) >= 3 else collected))

    # 9. cross_chat_reads off: schema dropped, direct call refused, _review_message honest.
    check("TOOL_CLASS marks project.evidence as read",
          tools.TOOL_CLASS.get("project.evidence") == "read",
          str(tools.TOOL_CLASS.get("project.evidence")))

    import subprocess
    sub_code = (
        "import os; os.environ['TROUBADOUR_SUBAGENT_ENABLED']='true';"
        "import sys; sys.path.insert(0,'');"
        "import agentcore.tools as t;"
        "on={s['function']['name'] for s in t.schemas_for({'cross_chat_reads':1})};"
        "off={s['function']['name'] for s in t.schemas_for({'cross_chat_reads':0})};"
        "print('project.evidence' in on, 'project.evidence' in off)"
    )
    r = subprocess.run([sys.executable, "-c", sub_code],
                       cwd=str(Path(__file__).resolve().parent.parent),
                       capture_output=True, text=True, timeout=30)
    check("project.evidence in schemas_for when on and dropped when cross_chat_reads off",
          r.returncode == 0 and r.stdout.strip() == "True False",
          f"rc={r.returncode} out={r.stdout.strip()!r} err={r.stderr[:120]}")

    cfg_off = dict(cfg, cross_chat_reads=0)
    ok_off, msg_off = tools.execute(uid, "project.evidence", {"project_id": pid},
                                    store, sandbox, cfg_off, mgr_chat)
    check("direct project.evidence refuses when cross_chat_reads is off",
          (not ok_off) and "chat reads are off" in msg_off,
          f"ok={ok_off} msg={msg_off!r}")

    msg_on = eng._review_message(store.project_get(pid))
    check("_review_message points to project.evidence when cross_chat_reads is on",
          f"project.evidence {pid}" in msg_on and str(wchat) in msg_on,
          msg_on[-260:])

    store.settings_put(uid, {"cross_chat_reads": False})
    msg_blind = eng._review_message(store.project_get(pid))
    check("_review_message explicitly announces blind spot when cross_chat_reads is off",
          "cross_chat_reads" in msg_blind
          and "cannot" in msg_blind.lower()
          and "re-run" in msg_blind.lower(),
          msg_blind[-300:])

    # 10. Parallel tool calls paginate across a limit=1 boundary without drops.
    proj4 = store.project_add(uid, "Parallel calls", "Run two calls",
                              time.time(), manager_chat_id=mgr_chat)
    wchat4 = proj4["chat_id"]
    store.events_append(wchat4, "tool_call",
                        {"call_id": "parA", "name": "shell", "args": {"cmd": "alpha"}})
    store.events_append(wchat4, "tool_call",
                        {"call_id": "parB", "name": "shell", "args": {"cmd": "beta"}})
    store.events_append(wchat4, "tool_result",
                        {"call_id": "parA", "ok": True, "output": "OUT-ALPHA"})
    store.events_append(wchat4, "tool_result",
                        {"call_id": "parB", "ok": True, "output": "OUT-BETA"})
    ok_p1, out_p1 = tools.execute(uid, "project.evidence",
                                  {"project_id": proj4["id"], "after_seq": 0, "limit": 1},
                                  store, sandbox, cfg, mgr_chat)
    d1 = json.loads(out_p1) if ok_p1 else {}
    ok_p2, out_p2 = tools.execute(uid, "project.evidence",
                                  {"project_id": proj4["id"], "after_seq": d1.get("next_after", 0), "limit": 1},
                                  store, sandbox, cfg, mgr_chat)
    d2 = json.loads(out_p2) if ok_p2 else {}
    check("parallel tool calls paginate across limit=1 without dropping second call",
          ok_p1 and ok_p2
          and d1.get("more") is True and d2.get("more") is False
          and [c["output"] for c in d1["checks"] + d2["checks"]] == ["OUT-ALPHA", "OUT-BETA"],
          f"p1={d1.get('checks')} p2={d2.get('checks')}")

    # 11. Cautious-policy manager turn calls project.evidence with zero approval gates.
    store.settings_put(uid, {"cross_chat_reads": True, "policy": "cautious"})
    gate_calls = []
    mgr_seen = []

    def mgr_turn_chat(c, messages, schemas=None, on_delta=None, **kw):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return {"content": None, "reasoning": None, "usage": {},
                    "tool_calls": [{"id": "mev1", "name": "project.evidence",
                                    "arguments": json.dumps({"project_id": pid})}]}
        mgr_seen.append(tool_msgs[-1]["content"])
        return {"content": "Verified worker marker.", "reasoning": None,
                "tool_calls": [], "usage": {}}

    client.chat = mgr_turn_chat
    from agentcore.loop import run_turn
    run_turn(uid, mgr_chat, "Inspect worker evidence", store=store,
             sandbox=sandbox, cfg=eng._cfg(uid),
             emit=lambda t, p: store.events_append(mgr_chat, t, p),
             gate=lambda *a: (gate_calls.append(a) or "deny"))
    check("cautious manager turn reads project.evidence gate-free and sees marker",
          len(gate_calls) == 0 and any(MARKER in s for s in mgr_seen),
          f"gates={len(gate_calls)} seen={bool(mgr_seen)}")

finally:
    client.chat = prev_chat
    tools.SUBAGENT_ENABLED = prev_sub

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}")
sys.exit(1 if fails else 0)
