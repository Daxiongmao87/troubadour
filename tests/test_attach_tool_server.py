"""gh #45 Phase 2: the message.attach tool and the sandbox escape hatch.

Server-side suite: a scripted tool_calls turn against the real server,
a PATH docker stub serving fixture files over ``base64 -w0`` reads and
capturing ``base64 -d`` writes. Pins the tool contract (row stored with
direction='assistant', bytes on disk, the row riding the
assistant_message event), the shared upload caps (extension list and
MAX_UPLOAD_MB come from server.uploads, the single owner), the loud
failure paths (missing file, over-cap, dead sandbox: clear
``tool_result`` errors, no partial state), and the escape hatch: a
user-attached file is copied into workspace/uploads/<id>-<name> inside
the sandbox so shell/fs tools can read it on non-vision models.

Run: python3 tests/test_attach_tool_server.py  (ports 8951-8953)
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8951")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8952"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8953"))
PASSWORD = "passw0rd-x"

PNG = bytes.fromhex("89504e470d0a1a0a") + b"stub-png-bytes"
REPORT = b"attached from the sandbox\n"
BIG = PNG + b"\x00" * (1 << 20)

RESULTS: list[tuple[str, bool, str]] = []
SCRIPT: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:140]}]" if detail else ""))


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    """Replies from SCRIPT (message dicts); when empty, plain text.

    A tool turn is two calls: the scripted tool_call, then the loop's
    second pass for the final text. Falling back to plain content
    guarantees every turn terminates even if a scenario forgets to
    script the closer.
    """

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.rfile.read(length)
        msg = SCRIPT.pop(0) if SCRIPT else {"content": "here it is"}
        body = {
            "id": "c", "object": "chat.completion", "model": "fake",
            "choices": [{"index": 0,
                         "finish_reason": "stop",
                         "message": {"role": "assistant", **msg}}],
            "usage": {},
        }
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


def tool_call(path: str) -> dict:
    return {"content": None, "tool_calls": [{
        "id": "call-1", "type": "function",
        "function": {"name": "message.attach",
                     "arguments": json.dumps({"path": path})}}]}


_STUB = """#!/usr/bin/env bash
log() { echo "$*" >> "$STUB_LOG"; }
case "$1" in
  inspect) echo running ;;
  port) echo "6080/tcp -> 127.0.0.1:@NOVNC@" ;;
  exec)
    if [ -f "$STUB_DOWN" ]; then
      echo "Error: No such container: tb-sandbox" >&2; exit 125; fi
    cmd="${@: -1}"
    log "EXEC:$cmd"
    case "$cmd" in
      *"base64 -w0 "*)
        f="${cmd##*base64 -w0 }"
        p="$STUB_FIXTURES/$(basename "$f")"
        if [ -f "$p" ]; then base64 -w0 "$p"
        else echo "base64: $f: No such file" >&2; exit 1; fi ;;
      *"base64 -d"*)
        d="${cmd##*uploads/}"
        d="$(basename "${d//[^a-zA-Z0-9._-]/}")"
        base64 -d > "$STUB_WRITES/$d" ;;
      *) cat >/dev/null; echo ok ;;
    esac ;;
esac
exit 0
"""


def write_stub(tmp: Path) -> Path:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    fixtures = tmp / "fix"
    fixtures.mkdir(exist_ok=True)
    (fixtures / "report.md").write_bytes(REPORT)
    (fixtures / "big.png").write_bytes(BIG)
    (tmp / "wr").mkdir(exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(_STUB.replace("@NOVNC@", str(NOVNC_PORT)))
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp: Path) -> subprocess.Popen:
    stub = write_stub(tmp)
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_LOG=str(tmp / "docker.log"),
               STUB_FIXTURES=str(tmp / "fix"),
               STUB_WRITES=str(tmp / "wr"),
               STUB_DOWN=str(tmp / "down"),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_UPLOAD_ROOT=str(tmp / "upl"),
               TROUBADOUR_MAX_UPLOAD_MB="1",
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false")
    os.environ.update({k: env[k] for k in env if k.startswith("TROUBADOUR_")})
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
    novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
    for h in (fake, novnc):
        threading.Thread(target=h.serve_forever, daemon=True).start()
    for _ in range(60):
        time.sleep(0.25)
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code == 200:
                return srv
        except requests.RequestException:
            pass
    raise RuntimeError("server did not boot")


def register(email: str) -> requests.Session:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": email, "password": PASSWORD}, timeout=10)
    assert r.status_code == 201, r.text[:120]
    return s


def upload(s: requests.Session, name: str, blob: bytes,
           mime="application/octet-stream"):
    return s.post(f"{BASE}/api/uploads",
                  files={"file": (name, blob, mime)}, timeout=30)


def turn(dbs, s: requests.Session, chat_id: int, text: str,
         attachments=None, timeout: float = 12.0) -> None:
    """One user turn over WS, waited on the STORE, not the socket.

    /ws/chat replays stored events on connect (server/ws.py: "replay
    then live events"), so a drain that breaks on the first
    assistant_message seen breaks on the *previous* turn's replay in
    every turn after the first -- assertions would run before their
    own turn executed. engine.emit stores before publishing, so the
    socket only needs to deliver the frame: watermark the stored seq,
    send, then poll the store past the watermark for this turn's
    terminal event.
    """
    import websockets.sync.client as wsc
    seq0 = 0
    evs = dbs.events_after(chat_id, 0)
    if evs:
        seq0 = evs[-1]["seq"]
    frame = {"type": "user_message", "text": text}
    if attachments:
        frame["attachments"] = attachments
    cookie = s.cookies.get("tb_session")
    with wsc.connect(f"ws://127.0.0.1:{PORT}/ws/chat/{chat_id}",
                     additional_headers=[
                         ("Cookie", f"tb_session={cookie}")]) as ws:
        ws.send(json.dumps(frame))
    end = time.time() + timeout
    while time.time() < end:
        tail = dbs.events_after(chat_id, seq0)
        if any(e["type"] in ("assistant_message", "error")
               for e in tail):
            return
        time.sleep(0.1)


def events_of(dbs, chat_id: int, etype: str) -> list[dict]:
    return [e for e in dbs.events_after(chat_id, 0)
            if e["type"] == etype]


def last_payload(dbs, chat_id: int, etype: str) -> dict:
    evs = events_of(dbs, chat_id, etype)
    return evs[-1]["payload"] if evs else {}


def upl_files(tmp: Path) -> int:
    return len([p for p in (tmp / "upl").rglob("*") if p.is_file()])


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-att-"))
    try:
        srv = boot_server(tmp)
        try:
            from server import db as dbmod
            dbs = dbmod.Store(str(tmp / "d.db"))
            s1 = register("att-a@x.io")
            s1.put(f"{BASE}/api/settings", json={
                "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                "api_key": "sk-q", "model": "fake", "policy": "standard"},
                timeout=10)
            chat = dbs.ensure_main_chat(dbs.get_user_by_email(
                "att-a@x.io")["id"])

            # S1: agent attaches a sandbox file; row + bytes + event.
            SCRIPT[:] = [tool_call("workspace/report.md"),
                         {"content": "here it is"}]
            turn(dbs, s1, chat, "publish the report")
            tr = last_payload(dbs, chat, "tool_result")
            check("message.attach tool_result ok", tr.get("ok") is True,
                  f"tr={tr}")
            am = last_payload(dbs, chat, "assistant_message")
            atts = am.get("attachments") or []
            row = atts[0] if atts else {}
            check("assistant_message carries attachment row",
                  row.get("name") == "report.md"
                  and row.get("mime") == "text/markdown"
                  and row.get("size") == len(REPORT)
                  and row.get("id") is not None,
                  f"atts={atts}")
            if row.get("id") is not None:
                dbrow = dbs.attachment_get(row["id"])
                check("row stored with direction assistant",
                      dbrow and dbrow["direction"] == "assistant"
                      and dbrow["user_id"] == s1_user_id(dbs),
                      f"dbrow={dbrow}")
                stored = dbs.attachment_abs_path(dbrow)
                check("attached bytes match sandbox file",
                      Path(str(stored)).read_bytes() == REPORT)
                check("tool output names the attachment id",
                      str(row["id"]) in str(tr.get("output", "")),
                      f"out={tr.get('output', '')[:80]}")
            else:
                check("row stored with direction assistant", False,
                      "no row id")
                check("attached bytes match sandbox file", False,
                      "no row id")
                check("tool output names the attachment id", False,
                      "no row id")

            # S2: missing sandbox file -> loud error, no row.
            n0 = upl_files(tmp)
            SCRIPT[:] = [tool_call("workspace/ghost.png"),
                         {"content": "missing"}]
            turn(dbs, s1, chat, "attach the ghost")
            tr = last_payload(dbs, chat, "tool_result")
            check("missing file -> tool error naming the file",
                  tr.get("ok") is False
                  and "No such file" in str(tr.get("output", "")),
                  f"tr={tr}")
            check("missing file stored nothing", upl_files(tmp) == n0)

            # S3: over the shared MAX_UPLOAD_MB cap -> error, no bytes.
            SCRIPT[:] = [tool_call("workspace/big.png"),
                         {"content": "too big"}]
            turn(dbs, s1, chat, "attach the big one")
            tr = last_payload(dbs, chat, "tool_result")
            check("over-cap attach rejected naming the cap",
                  tr.get("ok") is False
                  and "cap" in str(tr.get("output", "")),
                  f"tr={tr}")
            check("over-cap stored no partial bytes",
                  upl_files(tmp) == n0)

            # S4: sandbox exec dead -> clear error, no silent drop.
            (tmp / "down").write_text("1")
            SCRIPT[:] = [tool_call("workspace/report.md"),
                         {"content": "sandbox down"}]
            turn(dbs, s1, chat, "attach while down")
            tr = last_payload(dbs, chat, "tool_result")
            check("dead sandbox attach errors with container message",
                  tr.get("ok") is False
                  and "No such container" in str(tr.get("output", "")),
                  f"tr={tr}")
            check("dead sandbox stored nothing", upl_files(tmp) == n0)
            (tmp / "down").unlink(missing_ok=True)

            # S5: escape hatch -- user upload lands in sandbox uploads/.
            r = upload(s1, "photo.png", PNG, "image/png")
            check("user png uploaded", r.status_code == 200,
                  f"{r.status_code} {r.text[:60]}")
            aid = r.json().get("id")
            SCRIPT[:] = [{"content": "looking"}]
            turn(dbs, s1, chat, "look at this photo", attachments=[aid])
            log_txt = ""
            if (tmp / "docker.log").exists():
                log_txt = (tmp / "docker.log").read_text()
            want = f"uploads/{aid}-photo.png"
            check("escape hatch: copy command targets uploads/<id>-name",
                  want in log_txt and "base64 -d" in log_txt,
                  f"log tail={log_txt[-160:]}")
            got = tmp / "wr" / f"{aid}-photo.png"
            check("escape hatch: sandbox copy bytes match upload",
                  got.exists() and got.read_bytes() == PNG,
                  f"got={got.exists()}")
        finally:
            srv.terminate()
            srv.wait(timeout=10)
    except Exception as exc:  # noqa: BLE001 - suite reports, never hides
        check("suite ran without crash", False, repr(exc)[:300])
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


def s1_user_id(dbs) -> int:
    return dbs.get_user_by_email("att-a@x.io")["id"]


if __name__ == "__main__":
    sys.exit(main())
