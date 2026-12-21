"""E2E drive: fake-LLM scenarios against a Troubadour server.

By default this spawns its OWN server on :8961 (private DB and sandbox
root, cron/nightly/subagent off, docker PATH stub whose ``exec`` runs
the payload locally) plus scripts/fake_llm.py on :8099 with a scripted
tool sequence (shell echo, goal.add, final). The hermetic default is
load-bearing, not convenience: the fake keeps ONE module-global step
counter, so driving it against a shared unit lets any other account's
turn shift the scripted steps out from under scenario 2 (observed
15/15 then 13/15 on one build). $TB_BASE is the explicit override for
a chosen server. Scenario 1: policy=standard -> tools run, results
land. Scenario 2: policy=cautious -> every write must raise
approval_request, resolved over REST, then complete. Prints PASS/FAIL
per check; exit non-zero on any FAIL.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import requests
from _boot import wait_up
import websockets

_TB = os.environ.get("TB_BASE")
BASE = _TB or "http://127.0.0.1:8961"
EMAIL = f"e2e{int(time.time())}@x.io"
PASSWORD = "e2e-pass-123"
API_KEY = "sk-e2e-secret-9999"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8099"))

FAKE_STEPS = [
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {
            "name": "shell", "arguments": json.dumps({"cmd": "echo hi"})}}]},
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c2", "type": "function", "function": {
            "name": "goal.add", "arguments": json.dumps(
                {"title": "Ship Troubadour", "section": "goal"})}}]},
    {"role": "assistant", "content": "Done: echoed hi and added the goal."},
]

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """Record and print one PASS/FAIL line."""
    RESULTS.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:140]}")


def settings_payload(policy: str) -> dict:
    return {"base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": API_KEY, "model": "fake", "policy": policy}


def reset_fake() -> None:
    requests.post(f"http://127.0.0.1:{FAKE_PORT}/v1/chat/completions/reset",
                  timeout=5)


def drive_message(s: requests.Session, chat_id: int, text: str,
                  approve: bool, timeout: float = 75) -> list[dict]:
    """WS-drive one user_message; return only the NEW events.

    Connects, drains the replay backlog (events with seq <= max_replay),
    then sends and collects events with seq > max_replay until the turn's
    final assistant_message.
    """
    events: list[dict] = []

    async def run() -> None:
        url = f"{BASE.replace('http', 'ws')}/ws/chat/{chat_id}"
        cookie = s.cookies.get("tb_session", "")
        async with websockets.connect(
                url, additional_headers={"Cookie": f"tb_session={cookie}"}) as ws:
            replay_max = 0
            end = time.time() + 5
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, end - time.time()))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                replay_max = max(replay_max,
                                 json.loads(raw).get("seq") or 0)
            await ws.send(json.dumps({"type": "user_message",
                                      "text": text}))
            end = time.time() + timeout
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(ws.recv(),
                                                 timeout=max(0.1, end - time.time()))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                ev = json.loads(raw)
                if (ev.get("seq") or 0) <= replay_max:
                    continue
                events.append(ev)
                p = ev.get("payload", ev)
                if approve and ev.get("type") == "approval_request":
                    rr = s.post(f"{BASE}/api/approvals/{p.get('approval_id')}",
                                json={"decision": "allow_once"}, timeout=10)
                    check(f"approval resolve {p.get('approval_id')}",
                          rr.status_code == 200, rr.text[:80])
                if ev.get("type") == "assistant_message":
                    return

    asyncio.run(run())
    return events


def start_server() -> tuple[subprocess.Popen, str]:
    """Private server on $BASE with a docker stub. Manager exec
    contract: ``docker exec -i --user root <c> bash -lc <cmd>``
    (sandboxctl/manager.py); the stub runs <cmd> locally, and a
    nonzero exit is reported as rc, never raised."""
    tmp = tempfile.mkdtemp(prefix="tb-e2e-")
    bindir = os.path.join(tmp, "bin")
    os.makedirs(bindir)
    stub = os.path.join(bindir, "docker")
    with open(stub, "w") as fh:
        fh.write('#!/usr/bin/env bash\n'
                 'case "$1" in\n'
                 '  inspect) echo running ;;\n'
                 '  port) echo "6080/tcp -> 127.0.0.1:8967" ;;\n'
                 '  exec)\n'
                 '    last=""\n'
                 '    for a in "$@"; do last="$a"; done\n'
                 '    bash -lc "$last" ;;\n'
                 'esac\nexit 0\n')
    os.chmod(stub, 0o755)
    env = dict(os.environ,
               PATH=f"{bindir}:{os.environ['PATH']}",
               TROUBADOUR_PORT="8961",
               TROUBADOUR_DB_PATH=os.path.join(tmp, "e2e.db"),
               TROUBADOUR_SANDBOX_ROOT=os.path.join(tmp, "sandboxes"),
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_SUBAGENT_ENABLED="false")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proc = subprocess.Popen([sys.executable, "-m", "server.main"],
                            env=env, cwd=root,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    return proc, tmp


def wait_ready(proc: subprocess.Popen) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"hermetic server exited during startup (rc={proc.returncode})")
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(0.25)
    raise TimeoutError("hermetic server did not become ready in 60 seconds")


def stop_process(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def main() -> int:
    env = dict(os.environ, FAKE_STEPS=json.dumps(FAKE_STEPS))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
         "--port", str(FAKE_PORT), "--log-level", "warning"],
        env=env, cwd=root)
    srv = tmp = None
    try:
        wait_up(FAKE_PORT)
        if not _TB:
            srv, tmp = start_server()
            wait_ready(srv)
        run_drive()
    finally:
        stop_process(proc)
        if srv is not None:
            stop_process(srv)
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} passed")
    return 1 if bad else 0


def run_drive() -> None:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    check("register", r.status_code == 201, f"{r.status_code} {r.text[:80]}")
    r = s.put(f"{BASE}/api/settings", json=settings_payload("standard"),
              timeout=10)
    check("settings PUT", r.status_code == 200, r.text[:80])
    body = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("settings GET masks key",
          body.get("api_key") != API_KEY and str(body.get("api_key", ""))
          .endswith("9999"), json.dumps(body)[:100])

    chat = s.post(f"{BASE}/api/chats", json={"title": "e2e"},
                  timeout=10).json()
    chat_id = chat.get("id") or chat.get("chat_id")
    check("chat create", bool(chat_id), str(chat)[:80])

    reset_fake()
    ev1 = drive_message(s, chat_id, "echo hi then track goal", approve=False)
    types1 = [e.get("type") for e in ev1]
    check("tool_call shell", "tool_call" in types1, str(types1))
    tr = [e for e in ev1 if e.get("type") == "tool_result"]
    check("tool_result ok w/ hi",
          any(e.get("payload", e).get("ok")
              and "hi" in str(e.get("payload", e).get("output", ""))
              for e in tr), str([str(e)[:110] for e in tr]))
    check("assistant_message", "assistant_message" in types1, str(types1))

    goals = s.get(f"{BASE}/api/goals", timeout=10).json()
    check("goal persisted",
          any("Troubadour" in str(x.get("title", "")) for x in goals),
          str(goals)[:120])

    m = s.put(f"{BASE}/api/memory/MEMORY", json={"text": "e2e note"},
              timeout=10)
    check("memory PUT", m.status_code == 200, m.text[:80])
    m = s.get(f"{BASE}/api/memory/MEMORY", timeout=10)
    check("memory GET roundtrip", "e2e note" in m.text, m.text[:80])

    r = s.put(f"{BASE}/api/settings", json=settings_payload("cautious"),
              timeout=10)
    check("policy cautious set", r.status_code == 200, r.text[:80])
    reset_fake()
    ev2 = drive_message(s, chat_id, "echo again please", approve=True)
    types2 = [e.get("type") for e in ev2]
    check("approval_request raised", "approval_request" in types2, str(types2))
    check("assistant finished after approval", "assistant_message" in types2,
          str(types2))


if __name__ == "__main__":
    sys.exit(main())
