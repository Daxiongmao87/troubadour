"""Regression suite for gh #1 (secret vault + secret.exec), port 8166.

Pins the issue's acceptance criteria at the real layers:

- CRUD: POST 201 / duplicate 409 / bad name 400 / empty value 400;
  GET lists names and creation order, never a value; PUT rotates an
  existing secret and 404s on unknown; DELETE removes and 404s twice;
- no response body and no chat event ever carries the plaintext, its
  base64 form, or its URL-encoded form;
- the agent tool path is real: a scripted fake LLM issues a genuine
  ``secret.exec`` tool_call through the live loop, and the docker stub
  (which echoes stdin to stdout/stderr in raw + base64 + URL-encoded
  forms, like a CLI asked to log in with a token) proves the mask at
  the manager boundary;
- the strongest check: every LLM request body the fake endpoint ever
  received is searched for the value — the secret must never enter the
  model context, in any form, at any call;
- rotate takes effect on the next exec; revoke takes effect without
  the sandbox ever being exec'd again (the stub's exec log is the
  negative control: its line count must not grow on the revoked turn);
- the vault file is created 0600.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
import websockets

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from scripts.release_smoke import STARTUP_POLL_S, STARTUP_WINDOW_S  # noqa: E402

PORT = os.environ.get("TB_PORT", "8166")
BASE = f"http://127.0.0.1:{PORT}"
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8197"))
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8198"))
EMAIL = f"vault{int(time.time())}@x.io"
PASSWORD = "vault-pass-1"

SECRET = "s3cr+et/9f2a"
SECRET2 = "r0tat+ed/7b1c"
FAKE_LOG: list[str] = []
RESULTS: list[tuple[str, bool, str]] = []


def forms(value: str) -> list[str]:
    """Every form the mask must neutralise."""
    raw = value.encode()
    return [value,
            base64.b64encode(raw).decode(),
            base64.b64encode(raw).decode().rstrip("="),
            base64.urlsafe_b64encode(raw).decode().rstrip("="),
            urllib.parse.quote(value, safe=""),
            urllib.parse.quote_plus(value)]


def check(name: str, ok: bool, detail="") -> None:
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


class Fake(BaseHTTPRequestHandler):
    """Scripted OpenAI-compatible endpoint; model "fake-tool" issues a
    real secret.exec tool_call, then answers once a tool result lands.
    Every request body is kept for the never-in-context check."""

    def do_POST(self):
        body = self.rfile.read(
            int(self.headers.get("Content-Length", 0)) or 0).decode()
        FAKE_LOG.append(body)
        parsed = json.loads(body or "{}")
        msgs = parsed.get("messages") or []
        if parsed.get("model") == "fake-tool" and msgs:
            if any(m.get("role") == "tool" for m in msgs):
                out = {"choices": [{"message": {
                    "role": "assistant", "content": "login complete"}}]}
            else:
                out = {"choices": [{"message": {
                    "role": "assistant", "content": "",
                    "tool_calls": [{"id": "c1", "type": "function",
                                    "function": {
                                        "name": "secret.exec",
                                        "arguments": json.dumps(
                                            {"id": "gh_token",
                                             "cmd": "gh auth login "
                                                    "--with-token"})}}]}}]}
            self._send(json.dumps(out).encode())
        else:
            self._send(b'{"choices":[{"message":{"content":"?"}}]}')

    def _send(self, payload: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *a):
        pass


def write_stub(tmp: Path) -> Path:
    """Docker stub: inspect/port as in test_thinking; ``exec`` logs the
    argv, reads stdin, and echoes it back in every form — the worst
    case for leakage a login CLI could produce."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'LOG="${TB_EXEC_LOG:-/dev/null}"\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
        '  exec)\n'
        '    printf "exec %s\\n" "$*" >> "$LOG"\n'
        '    data="$(cat)"\n'
        '    echo "welcome: $data"\n'
        '    printf "b64:%s url:%s\\n" \\\n'
        '      "$(printf %s "$data" | base64 -w0)" \\\n'
        '      "$(printf %s "$data" | python3 -c \'import '
        'sys,urllib.parse;print(urllib.parse.quote_plus('
        'sys.stdin.read()))\')" >&2\n'
        '    ;;\n'
        'esac\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def drive(s: requests.Session, chat_id: int, text: str) -> list[dict]:
    """WS-drive one user message; return stored frames until its end."""
    events: list[dict] = []

    async def run() -> None:
        url = BASE.replace("http", "ws") + f"/ws/chat/{chat_id}"
        cookie = s.cookies.get("tb_session", "")
        async with websockets.connect(
                url, additional_headers={
                    "Cookie": f"tb_session={cookie}"}) as ws:
            replay = 0
            end = time.time() + 3
            while time.time() < end:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, end - time.time()))
                except (asyncio.TimeoutError, TimeoutError):
                    break
                replay = max(replay, json.loads(raw).get("seq") or 0)
            await ws.send(json.dumps({"type": "user_message",
                                      "text": text}))
            end = time.time() + 40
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
                if ev.get("type") == "assistant_message":
                    return

    asyncio.run(run())
    return events


def run_checks(tmp: Path, exec_log: Path) -> None:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    check("register", r.status_code == 201, r.text[:80])


    # unauth is refused
    check("vault unauth 401",
          requests.get(f"{BASE}/api/vault", timeout=10).status_code == 401)

    # --- CRUD ---------------------------------------------------------
    r = s.post(f"{BASE}/api/vault",
               json={"name": "gh_token", "value": SECRET}, timeout=10)
    check("POST 201", r.status_code == 201, r.text[:80])
    check("POST response never carries the value", SECRET not in r.text,
          r.text[:120])
    dup = s.post(f"{BASE}/api/vault",
                 json={"name": "gh_token", "value": "other"}, timeout=10)
    check("duplicate POST 409", dup.status_code == 409, dup.text[:80])
    bad = s.post(f"{BASE}/api/vault",
                 json={"name": "Bad Name!", "value": "x"}, timeout=10)
    check("bad name 400", bad.status_code == 400, bad.text[:80])
    empty = s.post(f"{BASE}/api/vault",
                   json={"name": "ok_name", "value": ""}, timeout=10)
    check("empty value 400", empty.status_code == 400, empty.text[:80])
    r = s.get(f"{BASE}/api/vault", timeout=10)
    names = [n["name"] for n in r.json().get("names", [])]
    check("GET lists names in order, no value",
          names == ["gh_token"] and SECRET not in r.text, r.text[:120])
    check("rotate unknown 404",
          s.put(f"{BASE}/api/vault/nope", json={"value": "v"},
                timeout=10).status_code == 404)
    check("rotate 200",
          s.put(f"{BASE}/api/vault/gh_token",
                json={"value": SECRET2}, timeout=10).status_code == 200)
    # #116: rotating with the value already stored is a no-op — the
    # entry is not rewritten (vault file mtime and created_at do not
    # move). A genuinely changed value still rotates, covered above
    # and by the secret.exec turn that follows.
    vault_file = tmp / "vault.json"
    created_before = [n for n in s.get(f"{BASE}/api/vault", timeout=10).json()
                      .get("names", []) if n["name"] == "gh_token"][0]["created_at"]
    mtime_before = vault_file.stat().st_mtime_ns
    check("rotate same value 200",
          s.put(f"{BASE}/api/vault/gh_token",
                json={"value": SECRET2}, timeout=10).status_code == 200)
    names_after = s.get(f"{BASE}/api/vault", timeout=10).json().get("names", [])
    created_after = [n for n in names_after if n["name"] == "gh_token"][0]["created_at"]
    check("rotate same value does not rewrite the entry",
          vault_file.stat().st_mtime_ns == mtime_before
          and created_after == created_before,
          f"mtime {mtime_before}->{vault_file.stat().st_mtime_ns} "
          f"created_at {created_before}->{created_after}")
    check("DELETE unknown 404",
          s.delete(f"{BASE}/api/vault/nope", timeout=10).status_code == 404)

    vp = tmp / "vault.json"
    check("vault file 0600",
          vp.exists() and stat.S_IMODE(vp.stat().st_mode) == 0o600,
          oct(stat.S_IMODE(vp.stat().st_mode)) if vp.exists()
          else "missing")

    # --- agent path: real loop, real tool_call, masked output ---------
    s.put(f"{BASE}/api/settings", json={
        "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
        "api_key": "sk-fake", "model": "fake-tool", "policy": "standard"},
        timeout=10)
    cid = s.post(f"{BASE}/api/chats", json={}, timeout=10).json()["id"]
    n_exec = len(exec_log.read_text().splitlines()) if exec_log.exists() else 0
    evs = drive(s, cid, "log me in")
    types = [e.get("type") for e in evs]
    tcalls = [e for e in evs if e.get("type") == "tool_call"
              and e["payload"].get("name") == "secret.exec"]
    tres = [e for e in evs if e.get("type") == "tool_result"]
    check("tool_call secret.exec fired", len(tcalls) == 1, str(types))
    out = tres[0]["payload"]["output"] if tres else ""
    check("tool result masked, value absent",
          "[redacted:gh_token]" in out and SECRET2 not in out,
          out[:160])
    for form in forms(SECRET2):
        check(f"masked form absent from tool output: {form[:12]}",
              form not in out)
    raw = s.get(f"{BASE}/api/chats/{cid}/events?after=0",
                timeout=10).text
    for form in forms(SECRET2):
        check(f"stored events clean of form {form[:12]}", form not in raw)
    check("assistant completed the turn", "assistant_message" in types
          and any("login complete" in (e["payload"].get("text") or "")
                  for e in evs), str(types))

    n_exec2 = len(exec_log.read_text().splitlines()) if exec_log.exists() else 0
    check("secret.exec reached the sandbox once", n_exec2 == n_exec + 1,
          f"{n_exec}->{n_exec2}")
    check("secret never on the exec argv (stdin only)",
          exec_log.exists() and SECRET2 not in exec_log.read_text())
    leaked = [b for b in FAKE_LOG
              if any(f in b for f in forms(SECRET) + forms(SECRET2))]
    check("secret never entered any LLM request body", not leaked,
          f"{len(leaked)} leak(s)")

    # --- revoke: effective immediately, sandbox never touched ---------
    r = s.delete(f"{BASE}/api/vault/gh_token", timeout=10)
    check("DELETE 200", r.status_code == 200, r.text[:80])
    cid2 = s.post(f"{BASE}/api/chats", json={}, timeout=10).json()["id"]
    evs2 = drive(s, cid2, "log me in again")
    tr2 = [e for e in evs2 if e.get("type") == "tool_result"]
    check("revoked secret exec refused",
          tr2 and "unknown secret" in tr2[0]["payload"]["output"]
          and not tr2[0]["payload"]["ok"],
          tr2[0]["payload"]["output"][:120] if tr2 else "none")
    n_exec3 = len(exec_log.read_text().splitlines()) if exec_log.exists() else 0
    check("revoked exec never reached the sandbox", n_exec3 == n_exec2,
          f"{n_exec2}->{n_exec3}")
    check("names empty after delete",
          s.get(f"{BASE}/api/vault", timeout=10).json().get("names") == [])


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-vault-"))
    stub = write_stub(tmp)
    exec_log = tmp / "exec.log"
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), Fake)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    threading.Thread(target=novnc.serve_forever, daemon=True).start()
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               TB_EXEC_LOG=str(exec_log),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sandboxes"),
               TROUBADOUR_CRON_ENABLED="false",
               SANDBOX_STATUS_TTL_S="0")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    try:
        started = time.monotonic()
        while srv.poll() is None and time.monotonic() - started < STARTUP_WINDOW_S:
            try:
                if requests.get(f"{BASE}/healthz", timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(STARTUP_POLL_S)
        else:
            check("Vault server ready", False,
                  f"elapsed={time.monotonic() - started:.2f}s rc={srv.poll()}")
            return 1
        run_checks(tmp, exec_log)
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
