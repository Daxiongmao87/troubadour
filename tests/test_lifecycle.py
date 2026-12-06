"""Regression suite for gh #39 (sandbox lifecycle always-on), port 8941.

Pins, with no real containers (a docker PATH stub logs every argv and
answers inspect/port/ps like the other suites' stubs):

A. reaper - TROUBADOUR_SANDBOX_MODE=always-on wires the manager with
   the reaper OFF: an activity clock seeded 1000 s old with a 1 s idle
   knob produces NO ``docker stop`` across a full reaper tick, while the
   clock still loads and saves. Negative control: SANDBOX_MODE=elastic
   with the same seed DOES log ``stop troubadour-7`` (so "reaper off"
   cannot pass through a reaper that never existed).
B. paused (private server, always-on): settings.paused defaults false
   and round-trips; a non-bool is 400; pausing stops the sandbox; a
   paused user_message stores an error event 'agent paused' and NO
   request reaches the fake LLM; unpausing does not eagerly start, and
   the same turn then DOES reach the fake and completes (control).
C. VM-admin routes: reset/delete need {"confirm": true} (400 without,
   401 unauthenticated); with confirm 200, stub log shows the stop, the
   volume files are gone, no host path leaks; restart = stop + ensure.
D. cron: a scripted cron pass fires the unpaused user's due cron and
   skips the paused user's.
E. warm start: rebooting always-on ensures every account in one pass;
   a broken account (docker run fails) is logged and skipped, a paused
   account is never touched. Control: elastic boot ensures nobody.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from _boot import wait_up
import websockets

ROOT = Path(__file__).resolve().parent.parent
PORT = os.environ.get("TB_PORT", "8941")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8942"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8943"))
STAMP = int(time.time())
PASSWORD = "life-pass-1"

RESULTS: list[tuple[str, bool, str]] = []
FAKE_HITS = {"n": 0}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


class Fake(BaseHTTPRequestHandler):
    """OpenAI-compatible fake; counts every request it receives."""

    def do_POST(self):
        FAKE_HITS["n"] += 1
        self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
        payload = json.dumps({"choices": [{"message": {
            "role": "assistant", "content": "lifecycle ok"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


class OkHandler(BaseHTTPRequestHandler):
    """noVNC stand-in so manager._wait_ports returns fast."""

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


def write_stub(tmp: Path) -> Path:
    """Docker stub: logs argv to $STUB_LOG; inspect->running, port->the
    noVNC stand-in, ps->$STUB_PS. Container troubadour-$STUB_BROKEN is
    'missing' and its docker run fails (the broken-account case)."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'echo "$*" >> "$STUB_LOG"\n'
        'if [ -n "$STUB_BROKEN" ] && '
        '[[ " $* " == *" troubadour-$STUB_BROKEN "* ]]; then\n'
        '  case "$1" in inspect|run) exit 1 ;; esac\n'
        'fi\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
        '  ps) [ -n "$STUB_PS" ] && echo "$STUB_PS" ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def log_lines(log: Path) -> list[str]:
    try:
        return log.read_text().splitlines()
    except OSError:
        return []


def base_env(tmp: Path, stub: Path, log: Path, **extra) -> dict:
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_LOG=str(log),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sandboxes"),
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS="127.0.0.1",
               SANDBOX_STATUS_TTL_S="0")
    env.pop("STUB_BROKEN", None)
    env.pop("STUB_PS", None)
    env.pop("TROUBADOUR_SANDBOX_MODE", None)
    env.update(extra)
    return env


# --------------------------------------------------------------------- A
REAPER_PROBE = r"""
import json, sys, time
from server import deps
m = deps.manager
seed = float(sys.argv[1])
loaded = m.last_active(7)
time.sleep(float(sys.argv[2]))
after = m.last_active(7)
m.touch(7)
saved = json.loads((m.root / "activity.json").read_text()).get("7")
print(json.dumps({"idle_s": m.idle_s, "loaded": loaded, "after": after,
                  "saved": saved}))
"""


def reaper_case(tmp: Path, stub: Path, mode: str) -> tuple[list, dict]:
    case = tmp / f"reap-{mode}"
    (case / "sandboxes").mkdir(parents=True)
    seed = time.time() - 1000
    (case / "sandboxes" / "activity.json").write_text(
        json.dumps({"7": seed}))
    log = case / "docker.log"
    env = base_env(case, stub, log, TROUBADOUR_SANDBOX_MODE=mode,
                   TROUBADOUR_SANDBOX_IDLE_S="1", STUB_PS="troubadour-7")
    # reaper interval floors at 5 s; 7.5 s covers one full tick
    proc = subprocess.run([sys.executable, "-c", REAPER_PROBE, str(seed),
                           "7.5"], env=env, cwd=str(ROOT),
                          capture_output=True, text=True, timeout=60)
    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        out = {"error": (proc.stderr or proc.stdout)[-300:]}
    out["seed"] = seed
    return log_lines(log), out


def part_a(tmp: Path, stub: Path) -> None:
    lines, out = reaper_case(tmp, stub, "elastic")
    check("A elastic control: idle reaper logs docker stop",
          "stop troubadour-7" in lines, f"{out} log={lines}")
    lines, out = reaper_case(tmp, stub, "always-on")
    check("A always-on: manager idle_s is 0 (reaper off)",
          out.get("idle_s") == 0, str(out))
    check("A always-on: NO docker stop after an idle tick",
          not any(ln.startswith("stop ") for ln in lines),
          f"log={lines}")
    check("A always-on: activity clock still loads",
          out.get("loaded") is not None
          and abs(out["loaded"] - out["seed"]) < 1e-3, str(out))
    check("A always-on: clock untouched by a reaper tick",
          out.get("after") == out.get("loaded"), str(out))
    check("A always-on: activity clock still saves",
          isinstance(out.get("saved"), (int, float))
          and out["saved"] > out["seed"] + 900, str(out))


# --------------------------------------------------------------------- B/C
def boot(env: dict) -> subprocess.Popen:
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    wait_up(BASE)
    return srv


def halt(srv: subprocess.Popen) -> None:
    srv.terminate()
    try:
        srv.wait(timeout=10)
    except subprocess.TimeoutExpired:
        srv.kill()


def drive(s: requests.Session, chat_id: int, text: str,
          until=("assistant_message",), wait=30.0) -> list[dict]:
    """WS-drive one user message; collect new frames until a stop type."""
    events: list[dict] = []

    async def run() -> None:
        url = BASE.replace("http", "ws") + f"/ws/chat/{chat_id}"
        cookie = s.cookies.get("tb_session", "")
        async with websockets.connect(
                url, additional_headers={
                    "Cookie": f"tb_session={cookie}"}) as ws:
            replay = 0
            end = time.time() + 1.5
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, end - time.time()))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                replay = max(replay, json.loads(raw).get("seq") or 0)
            await ws.send(json.dumps({"type": "user_message",
                                      "text": text}))
            end = time.time() + wait
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, end - time.time()))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                ev = json.loads(raw)
                if ev.get("seq") is not None and ev["seq"] <= replay:
                    continue
                events.append(ev)
                if ev.get("type") in until:
                    return

    asyncio.run(run())
    return events


def uid_of(tmp: Path, email: str) -> int:
    con = sqlite3.connect(str(tmp / "d.db"))
    try:
        return con.execute("SELECT id FROM users WHERE email = ?",
                           (email,)).fetchone()[0]
    finally:
        con.close()


def register(email: str) -> requests.Session:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": email, "password": PASSWORD}, timeout=10)
    assert r.status_code == 201, r.text
    return s


def wait_for(pred, timeout=6.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.2)
    return pred()


def part_b_c(tmp: Path, stub: Path, log: Path) -> dict:
    srv = boot(base_env(tmp, stub, log,
                        TROUBADOUR_SANDBOX_MODE="always-on"))
    ids = {}
    try:
        emails = {k: f"life{k}{STAMP}@x.io" for k in ("a", "b", "c")}
        s = register(emails["a"])
        sb = register(emails["b"])
        sc = register(emails["c"])
        ids = {k: uid_of(tmp, e) for k, e in emails.items()}
        uid = ids["a"]
        r = s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-fake", "model": "fake", "policy": "standard"},
            timeout=10)
        check("B settings save", r.status_code == 200, r.text[:80])

        got = s.get(f"{BASE}/api/settings", timeout=10).json()
        check("B paused defaults false", got.get("paused") is False,
              str(got)[:160])
        r = s.put(f"{BASE}/api/settings", json={"paused": "yes"},
                  timeout=10)
        check("B paused non-bool rejected 400", r.status_code == 400,
              f"{r.status_code} {r.text[:80]}")

        mark = len(log_lines(log))
        r = s.put(f"{BASE}/api/settings", json={"paused": True},
                  timeout=10)
        got = s.get(f"{BASE}/api/settings", timeout=10).json()
        check("B PUT paused true round-trips",
              r.status_code == 200 and got.get("paused") is True,
              f"{r.status_code} {got.get('paused')!r}")
        check("B pausing stops the sandbox (stub log)",
              wait_for(lambda: f"stop troubadour-{uid}"
                       in log_lines(log)[mark:]),
              str(log_lines(log)[mark:])[:200])
        sbox = s.get(f"{BASE}/api/sandbox", timeout=10).json()
        check("B GET /api/sandbox reports paused",
              sbox.get("paused") is True, str(sbox))

        cid = s.post(f"{BASE}/api/chats", json={}, timeout=10).json()["id"]
        hits = FAKE_HITS["n"]
        evs = drive(s, cid, "hello while paused",
                    until=("error", "assistant_message"), wait=8)
        errs = [e for e in evs if e.get("type") == "error"]
        check("B paused turn: error event 'agent paused'",
              len(errs) == 1
              and errs[0]["payload"].get("text") == "agent paused",
              str([(e.get("type"), e.get("payload")) for e in evs])[:200])
        time.sleep(1.0)
        check("B paused turn: NO LLM call reached the fake",
              FAKE_HITS["n"] == hits, f"{hits}->{FAKE_HITS['n']}")
        stored = s.get(f"{BASE}/api/chats/{cid}/events?after=0",
                       timeout=10).json()
        check("B paused turn: error row is stored",
              any(e["type"] == "error"
                  and e["payload"].get("text") == "agent paused"
                  for e in stored), str([e["type"] for e in stored]))
        check("B paused turn: not queued",
              s.get(f"{BASE}/api/chats/{cid}/queued", timeout=10).json()
              == [], "queue not empty")

        mark = len(log_lines(log))
        r = s.put(f"{BASE}/api/settings", json={"paused": False},
                  timeout=10)
        time.sleep(1.5)
        late = [ln for ln in log_lines(log)[mark:]
                if f"troubadour-{uid}" in ln
                and ln.split()[0] in ("run", "start", "port")]
        check("B unpause round-trips and does NOT eagerly start",
              r.status_code == 200 and late == []
              and s.get(f"{BASE}/api/settings",
                        timeout=10).json().get("paused") is False,
              f"{r.status_code} {late}")
        hits = FAKE_HITS["n"]
        evs = drive(s, cid, "hello unpaused",
                    until=("assistant_message",), wait=30)
        check("B control: unpaused turn reaches the fake and completes",
              FAKE_HITS["n"] > hits
              and any(e.get("type") == "assistant_message" for e in evs),
              f"hits {hits}->{FAKE_HITS['n']} "
              f"{[e.get('type') for e in evs]}")

        # --- C: VM-admin routes --------------------------------------
        anon = requests.post(f"{BASE}/api/sandbox/reset",
                             json={"confirm": True}, timeout=10)
        check("C reset unauthenticated 401", anon.status_code == 401,
              str(anon.status_code))
        root = tmp / "sandboxes"
        vol = root / str(uid) / "config" / "workspace"
        for route in ("reset", "delete"):
            vol.mkdir(parents=True, exist_ok=True)
            (vol / "keep.txt").write_text("data")
            for bad in ({}, {"confirm": "yes"}, {"confirm": False}):
                r = s.post(f"{BASE}/api/sandbox/{route}", json=bad,
                           timeout=10)
                check(f"C {route} without confirm=true -> 400 {bad}",
                      r.status_code == 400, f"{r.status_code}")
            check(f"C {route}: volume intact after refused calls",
                  (vol / "keep.txt").exists(), str(vol))
            mark = len(log_lines(log))
            r = s.post(f"{BASE}/api/sandbox/{route}",
                       json={"confirm": True}, timeout=90)
            new = log_lines(log)[mark:]
            check(f"C {route} confirm=true -> 200",
                  r.status_code == 200, f"{r.status_code} {r.text[:120]}")
            check(f"C {route}: stub log shows stop argv",
                  f"stop troubadour-{uid}" in new, str(new)[:200])
            check(f"C {route}: volume files destroyed",
                  not (vol / "keep.txt").exists(), str(vol))
            check(f"C {route}: response leaks no host path",
                  str(root) not in r.text and "/config" not in r.text,
                  r.text[:160])
        check("C delete removed the account sandbox dir",
              not (root / str(uid)).exists(), str(root / str(uid)))
        mark = len(log_lines(log))
        r = s.post(f"{BASE}/api/sandbox/restart", json={}, timeout=90)
        new = log_lines(log)[mark:]
        check("C restart -> 200 with status", r.status_code == 200
              and "status" in r.json(), f"{r.status_code} {r.text[:120]}")
        stops = [i for i, ln in enumerate(new)
                 if ln == f"stop troubadour-{uid}"]
        ports = [i for i, ln in enumerate(new)
                 if ln == f"port troubadour-{uid}"]
        check("C restart = stop then ensure (stub log order)",
              bool(stops) and bool(ports) and stops[0] < ports[-1],
              str(new)[:200])

        # E prep: user c paused before the warm-start reboot
        r = sc.put(f"{BASE}/api/settings", json={"paused": True},
                   timeout=10)
        check("E prep: user c paused", r.status_code == 200, r.text[:80])
        del sb
    finally:
        halt(srv)
    return ids


# --------------------------------------------------------------------- D
CRON_PROBE = r"""
import json, sqlite3, sys, threading, time
from server import config
from server.db import Store
from server.engine import Engine
store = Store(config.DB_PATH)
u1 = store.create_user("cron1@x.io", "cron-pass-1")
u2 = store.create_user("cron2@x.io", "cron-pass-2")
store.settings_put(u2, {"paused": True})
# gh #12: a task only runs for an account with a model set
for _u in (u1, u2):
    store.settings_put(_u, {"base_url": "http://127.0.0.1:9/v1", "model": "fake"})
store.cron_add(u1, "prompt-unpaused", "3600")
store.cron_add(u2, "prompt-paused", "3600")
with store._lock:
    store._conn.execute("UPDATE crons SET next_run = ?", (time.time() - 5,))
    store._conn.commit()
class Hub:
    def publish(self, *a): pass
eng = Engine(store=store, manager=None, hub=Hub())
fired = []
def _fake_submit(uid, cid, text, **kw):
    fired.append([uid, text, kw])
eng.submit_user_message = _fake_submit
config.CRON_TICK_S = 0.2
config.CRON_ENABLED = True
stop = threading.Event()
t = threading.Thread(target=eng.cron_loop, args=(stop,), daemon=True)
t.start(); time.sleep(1.2); stop.set(); t.join(2)
print(json.dumps({"u1": u1, "u2": u2, "fired": fired}))
"""


def part_d(tmp: Path, stub: Path) -> None:
    case = tmp / "cron"
    case.mkdir()
    env = base_env(case, stub, case / "docker.log")
    proc = subprocess.run([sys.executable, "-c", CRON_PROBE], env=env,
                          cwd=str(ROOT), capture_output=True, text=True,
                          timeout=60)
    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        out = {"fired": [], "error": (proc.stderr or proc.stdout)[-300:]}
    texts = [t for _, t, _ in out.get("fired", [])]
    kws = [kw for _, _, kw in out.get("fired", [])]
    check("D cron: unpaused user's due cron fires",
          texts.count("prompt-unpaused") == 1, str(out)[:240])
    check("D cron: gh #42 engine-source and label",
          all(k.get("source") == "engine"
              and k.get("label") == "Scheduled task" for k in kws)
          and bool(kws), str(out)[:240])
    check("D cron: paused user's due cron is skipped",
          "prompt-paused" not in texts, str(out)[:240])


# --------------------------------------------------------------------- E
def part_e(tmp: Path, stub: Path, log: Path, ids: dict) -> None:
    a, b, c = ids["a"], ids["b"], ids["c"]
    log.write_text("")
    srv = boot(base_env(tmp, stub, log, TROUBADOUR_SANDBOX_MODE="always-on",
                        STUB_BROKEN=str(a)))
    try:
        ok = wait_for(lambda: f"port troubadour-{b}" in log_lines(log), 10)
        lines = log_lines(log)
        check("E warm start: broken account attempted (docker run)",
              any(ln.startswith("run ") and f"troubadour-{a}" in ln
                  for ln in lines), str(lines)[:240])
        check("E warm start: next account ensured despite the failure",
              ok, str(lines)[:240])
        ia = [i for i, ln in enumerate(lines) if f"troubadour-{a}" in ln]
        ib = [i for i, ln in enumerate(lines) if f"troubadour-{b}" in ln]
        # The pass is sequential, one account at a time, but its order
        # is most-recently-seen-first (gh #39), not id order: the three
        # registrations land within a second of each other and
        # last_seen has 1 s granularity, so a straddled second boundary
        # flips a/b. Assert contiguity in either order, not a-before-b.
        sequential = bool(ia) and bool(ib) and (max(ia) < min(ib) or max(ib) < min(ia))
        check(
            "E warm start: sequential (one account at a time)",
            sequential,
            f"a@{ia[0] if ia else -1}..{ia[-1] if ia else -1} "
            f"b@{ib[0] if ib else -1}..{ib[-1] if ib else -1}",
        )
        time.sleep(1.0)
        check("E warm start: paused account untouched",
              not any(f"troubadour-{c}" in ln for ln in log_lines(log)),
              str(log_lines(log))[:240])
    finally:
        halt(srv)
    log.write_text("")
    srv = boot(base_env(tmp, stub, log, TROUBADOUR_SANDBOX_MODE="elastic"))
    try:
        time.sleep(3.0)
        lines = log_lines(log)
        check("E elastic control: no warm start at boot",
              not any(ln.startswith(("port ", "run ", "start "))
                      for ln in lines), str(lines)[:240])
    finally:
        halt(srv)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb39-"))
    stub = write_stub(tmp)
    log = tmp / "docker.log"
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), Fake)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    threading.Thread(target=novnc.serve_forever, daemon=True).start()
    try:
        part_a(tmp, stub)
        part_d(tmp, stub)
        ids = {}
        try:
            ids = part_b_c(tmp, stub, log)
        except Exception as exc:  # noqa: BLE001 - report, keep going
            check("B/C suite ran to completion", False, repr(exc))
        if ids:
            part_e(tmp, stub, log, ids)
    finally:
        fake.shutdown()
        novnc.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
