"""gh #45 Phase 1 (server): uploads route, raw route, WS attachment ids.

Server-level suite (no browser): uploads stream to disk with the
extension-authoritative allow-list and a streaming size cap; the raw
route mirrors artifact_raw's owner scoping and adds nosniff + inline
disposition; WS user_message carries validated attachment ids into the
stored event, into the queue (#24 carry), and rejects foreign/bogus ids
with a stored error instead of a partial accept.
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
from _boot import wait_up

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8938")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8939"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8940"))
PASSWORD = "upload-pass-1"
RESULTS: list[tuple[str, bool, str]] = []
LLM_DELAY = [0.0]  # mutable knob: set >0 to hold a turn busy
from _png import PNG_1X1  # noqa: E402

PNG = PNG_1X1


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
    """Scripted assistant reply; LLM_DELAY[0] holds the turn busy."""

    def do_POST(self):
        if LLM_DELAY[0] > 0:
            time.sleep(LLM_DELAY[0])
        body = {
            "id": "c", "object": "chat.completion", "model": "fake",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant",
                                     "content": "done here"}}],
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


def write_stub(tmp: Path) -> Path:
    """Docker PATH stub answering the manager's lifecycle probes.

    ``inspect) running`` keeps ``ensure`` on its fast path; a bare
    ``exit 0`` reads as ``stopped`` and strands the turn in
    ``_wait_ports``' 60 s poll (manager.py:465), starving the queue
    drain this suite asserts. Recipe copied from test_feed_actions.py.
    """
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\nif [[ "$*" == *"ffmpeg -nostdin"* ]]; then cat >/dev/null; echo out_time_us=1000000; echo progress=end; exit 0; fi\n'
        'case "$1" in\n'
        '  inspect) echo running ;;\n'
        f'  port) echo "6080/tcp -> 127.0.0.1:{NOVNC_PORT}" ;;\n'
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
    wait_up(BASE)
    return srv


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


def ws_send(chat_id: int, cookie: str, payload: dict) -> list[dict]:
    """Open /ws/chat/{id}, send one frame, collect events for 2.5s."""
    import websockets.sync.client as wsc
    out: list[dict] = []
    url = f"ws://127.0.0.1:{PORT}/ws/chat/{chat_id}"
    with wsc.connect(url, additional_headers=[
            ("Cookie", f"tb_session={cookie}")]) as ws:
        ws.send(json.dumps(payload))
        end = time.time() + 2.5
        while time.time() < end:
            try:
                out.append(json.loads(ws.recv(timeout=0.5)))
            except TimeoutError:
                continue
            except Exception:
                break
    return out


def events_of(dbs, chat_id: int, etype: str) -> list[dict]:
    return [e for e in dbs.events_after(chat_id, 0)
            if e["type"] == etype]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-upl-"))
    try:
        srv = boot_server(tmp)
        try:
            from server import db as dbmod
            dbs = dbmod.Store(str(tmp / "d.db"))
            s1 = register("upl-a@x.io")
            s1.put(f"{BASE}/api/settings", json={
                "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                "api_key": "sk-q", "model": "fake", "policy": "standard"},
                timeout=10)
            r = upload(s1, "photo.png", PNG, "image/png")
            ok = r.status_code == 200
            row = r.json() if ok else {}
            check("upload png -> row", ok and row.get("name") == "photo.png"
                  and row.get("mime") == "image/png"
                  and row.get("size") == len(PNG),
                  f"{r.status_code} {r.text[:80]}")
            aid = row.get("id")
            stored = dbs.attachment_abs_path(dbs.attachment_get(aid))
            check("upload stored bytes match",
                  ok and Path(str(stored)).read_bytes() == PNG)

            r = upload(s1, "evil.exe", b"MZ", "application/x-msdownload")
            check("exe rejected with friendly type message",
                  r.status_code == 400 and "cannot upload" in r.text,
                  f"{r.status_code} {r.text[:80]}")
            r = upload(s1, "big.png", PNG + b"\x00" * (1 << 20))
            check("over-cap rejected, cap named, no partial stored",
                  r.status_code == 400 and "cap" in r.text
                  and len([p for p in (tmp / "upl").rglob("*")
                           if p.is_file()]) == 1,
                  f"{r.status_code} {r.text[:80]}")

            chat = dbs.assistant_chat(dbs.get_user_by_email(
                "upl-a@x.io")["id"])
            g = s1.get(f"{BASE}/api/attachments/{aid}/raw", timeout=10)
            cd = g.headers.get("content-disposition", "")
            check("raw owner download: bytes + filename + nosniff",
                  g.status_code == 200 and g.content == PNG
                  and "attachment" in cd and "photo.png" in cd
                  and g.headers.get("x-content-type-options") == "nosniff",
                  f"{g.status_code} cd={cd[:60]}")
            g = s1.get(f"{BASE}/api/attachments/{aid}/raw?inline=1",
                       timeout=10)
            cd = g.headers.get("content-disposition", "")
            check("raw inline=1 -> inline disposition",
                  g.status_code == 200 and "inline" in cd, cd[:60])
            s2 = register("upl-b@x.io")
            g = s2.get(f"{BASE}/api/attachments/{aid}/raw", timeout=10)
            check("foreign user raw -> 404", g.status_code == 404,
                  str(g.status_code))

            # #640: an id SQLite cannot hold is an unknown id, not a 500.
            # One connection per request: an unhandled 500 resets a kept-alive
            # one, which would hide the checks after the first failure.
            g = requests.get(f"{BASE}/api/attachments/{10 ** 30}/raw", cookies=s1.cookies, timeout=10)
            check("#640 raw with an id too large for SQLite -> 404 attachment not found",
                  g.status_code == 404 and "attachment not found" in g.text,
                  f"{g.status_code} {g.text[:80]}")
            g = requests.get(f"{BASE}/api/attachments/{-10 ** 30}/raw", cookies=s1.cookies, timeout=10)
            check("#640 raw with a hugely negative id -> 404",
                  g.status_code == 404, f"{g.status_code} {g.text[:80]}")
            before_avatar = dbs.settings_get(dbs.get_user_by_email("upl-a@x.io")["id"]).get("agent_avatar")
            for label, raw in (("a huge int", "1" + "0" * 30), ("1e999 (inf)", "1e999"),
                               ("-1e999 (-inf)", "-1e999"), ("1e99", "1e99"),
                               ("a huge numeric string", '"' + "9" * 40 + '"')):
                r = requests.put(f"{BASE}/api/settings", data='{"agent_avatar": ' + raw + "}",
                                 headers={"Content-Type": "application/json"},
                                 cookies=s1.cookies, timeout=10)
                check(f"#640 settings agent_avatar = {label} -> 400 with the store's message",
                      r.status_code == 400 and "agent_avatar must" in r.text,
                      f"{r.status_code} {r.text[:80]}")
            r = requests.put(f"{BASE}/api/settings", json={"agent_avatar": aid},
                             cookies=s1.cookies, timeout=10)
            check("#640 control: a real image id is still accepted as the avatar",
                  r.status_code == 200
                  and dbs.settings_get(dbs.get_user_by_email("upl-a@x.io")["id"]).get("agent_avatar") == aid,
                  f"{r.status_code} {r.text[:80]}")
            requests.put(f"{BASE}/api/settings", json={"agent_avatar": before_avatar},
                         cookies=s1.cookies, timeout=10)

            from test_audio_storage import clip
            audio = clip()
            before = set((tmp / "upl").rglob("*"))
            denied = upload(requests.Session(), "recording.wav", audio)
            check("audio requires authentication", denied.status_code == 401)
            foreign = s2.post(f"{BASE}/api/uploads", data={"chat_id": chat},
                              files={"file": ("recording.wav", audio)}, timeout=30)
            check("foreign chat refuses audio without storing a file",
                  foreign.status_code == 404 and set((tmp / "upl").rglob("*")) == before)
            recorded = upload(s1, "recording.wav", audio, "text/plain").json()
            raw = f"{BASE}/api/attachments/{recorded['id']}/raw?inline=1"
            check("owner keeps original WAV bytes", recorded["mime"] == "audio/wav"
                  and s1.get(raw, timeout=10).content == audio)
            check("other account cannot play clip", s2.get(raw, timeout=10).status_code == 404)
            cookie = s1.cookies.get("tb_session")
            LLM_DELAY[0] = 1.5
            evs = ws_send(chat, cookie,
                          {"type": "user_message", "text": "see photo",
                           "attachments": [aid]})
            LLM_DELAY[0] = 0.0
            um = [e for e in evs if e.get("type") == "user_message"]
            atts = um[0]["payload"].get("attachments") if um else None
            check("user_message event stores attachment ids",
                  bool(atts) and atts[0].get("id") == aid,
                  f"atts={atts}")

            evs = ws_send(chat, cookie,
                          {"type": "user_message", "text": "bogus",
                           "attachments": [aid + 999]})
            errs = [e for e in evs if e.get("type") == "error"]
            check("bogus attachment id -> stored error", bool(errs)
                  and "attachment" in errs[0]["payload"]["text"],
                  f"errs={errs[:1]}")
            check("bogus turn stored no user_message",
                  not events_of(dbs, chat, "user_message")[-1]
                  ["payload"]["text"].startswith("bogus"))

            # Queue carry (#24): hold the first turn busy, queue a second
            # message with the attachment; the queued row and the drained
            # user_message must both carry it.
            import websockets.sync.client as wsc
            url = f"ws://127.0.0.1:{PORT}/ws/chat/{chat}"
            LLM_DELAY[0] = 2.0
            with wsc.connect(url, additional_headers=[
                    ("Cookie", f"tb_session={cookie}")]) as ws:
                ws.send(json.dumps({"type": "user_message",
                                    "text": "busy turn"}))
                time.sleep(0.5)
                ws.send(json.dumps({"type": "user_message",
                                    "text": "queued with file",
                                    "attachments": [aid]}))
                got: list[dict] = []
                end = time.time() + 9
                while time.time() < end:
                    try:
                        got.append(json.loads(ws.recv(timeout=0.5)))
                    except TimeoutError:
                        continue
                    except Exception:
                        break
                try:
                    ws.close()
                except Exception:
                    pass
            LLM_DELAY[0] = 0.0
            qe = [e for e in got if e.get("type") == "queued"
                  and e["payload"].get("text") == "queued with file"]
            check("queued event carries attachment ids",
                  bool(qe) and qe[0]["payload"].get("attachments")
                  and qe[0]["payload"]["attachments"][0].get("id") == aid,
                  f"qe={qe[:1]}")
            drained = [e for e in got if e.get("type") == "user_message"
                       and e["payload"].get("text") == "queued with file"]
            stream_tail = [(e.get("type"), e["payload"].get("text"))
                           for e in got][-14:]
            check("drained user_message carries attachment ids",
                  bool(drained) and drained[0]["payload"].get(
                      "attachments")
                  and drained[0]["payload"]["attachments"][0].get(
                      "id") == aid,
                  f"got={stream_tail}")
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
