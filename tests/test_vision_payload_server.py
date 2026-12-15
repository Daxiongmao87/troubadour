"""gh #45 Phase 3 (server): vision setting, image_url payload, fallback.

Drives real user turns over WS against a recording mock endpoint and
pins the issue's Phase-3 acceptance: ``vision: off|auto|on`` in the
settings allow-list; with on/auto the user turn's content becomes
OpenAI parts carrying the image attachment as a data URL, downscaled
to <= 1024px JPEG q85 before encode; on a 400-class rejection that
mentions images, ``auto`` retries text-only exactly once and emits
the status row "model rejected images - sent text only"; ``off``
never builds image parts; a bad enum is a 400 naming the options;
non-image rows never become parts; and the legacy boolean vision
gate keeps mapping (True=auto, False=off).

Run: python3 tests/test_vision_payload_server.py  (ports 8957-8959)
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import zlib
import struct
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests
from _boot import wait_up

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8957")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8958"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8959"))
PASSWORD = "vis-pass-1-xyz"
RESULTS: list[tuple[str, bool, str]] = []
BODIES: list[dict] = []
REJECT = [0]  # 0 never, 1 reject image calls once, 2 reject everything

PDF = b"%PDF-1.4\n%stub-stub\n"


def big_png(w=1600, h=1200) -> bytes:
    """A solid-colour PNG made with stdlib only (no PIL at build)."""
    raw = b"".join(b"\x00" + bytes((10, 120, 200)) * w for _ in range(h))

    def chunk(t, d):
        c = t + d
        return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b""))


SMALL = big_png(2, 2)

def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:140]}]" if detail else ""))


def has_img(body: dict) -> bool:
    for m in body.get("messages", []):
        c = m.get("content")
        if isinstance(c, list) and any(
                isinstance(p, dict) and p.get("type") == "image_url"
                for p in c):
            return True
    return False


def img_urls(body: dict) -> list[str]:
    out = []
    for m in body.get("messages", []):
        c = m.get("content")
        if isinstance(c, list):
            out += [p["image_url"]["url"] for p in c
                    if isinstance(p, dict) and p.get("type") == "image_url"]
    return out


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    """Records bodies; rejects per REJECT mode (see header)."""

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) or b"{}"
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {}
        BODIES.append(body)
        if REJECT[0] == 2 or (REJECT[0] == 1 and has_img(body)):
            if REJECT[0] == 1:
                REJECT[0] = 0
            err = json.dumps({"error": {
                "message": "this model does not support image input"}
            }).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return
        reply = {
            "id": "c", "object": "chat.completion", "model": "fake",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant",
                                     "content": "done here"}}],
            "usage": {},
        }
        out = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


_STUB = """#!/usr/bin/env bash
if [[ "$*" == *"ffmpeg -nostdin"* ]]; then cat >/dev/null; echo out_time_us=1000000; echo progress=end; exit 0; fi
case "$1" in
  inspect) echo running ;;
  port) echo "6080/tcp -> 127.0.0.1:@NOVNC@" ;;
  exec) cat >/dev/null; echo ok ;;
esac
exit 0
"""


def boot_server(tmp: Path) -> subprocess.Popen:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(_STUB.replace("@NOVNC@", str(NOVNC_PORT)))
    stub.chmod(stub.stat().st_mode | 0o111)
    env = dict(os.environ,
               PATH=f"{bin_dir}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_UPLOAD_ROOT=str(tmp / "upl"),
               TROUBADOUR_MAX_UPLOAD_MB="1",
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false")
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
    r = s.put(f"{BASE}/api/settings", json={
        "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
        "api_key": "sk-q", "model": "fake", "policy": "standard"},
        timeout=10)
    assert r.status_code == 200, r.text[:120]
    return s


def upload(s: requests.Session, name: str, blob: bytes,
           mime: str) -> int:
    r = s.post(f"{BASE}/api/uploads",
               files={"file": (name, blob, mime)}, timeout=30)
    assert r.status_code == 200, r.text[:120]
    return r.json()["id"]


def turn(dbs, s: requests.Session, chat_id: int, text: str,
         attachments=None, timeout: float = 15.0) -> None:
    """One WS turn; waited on the STORE past a seq watermark (the
    socket replays old events, so socket-side waits hit the previous
    turn). Pattern copied from tests/test_attach_tool_server.py."""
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
        if any(e["type"] in ("assistant_message", "error") for e in tail):
            return
        time.sleep(0.1)
    raise TimeoutError(f"turn {text!r} produced no terminal event")


def run_suite(dbs) -> None:
    # V8 first: the gate maps the legacy bool and the tri-state.
    try:
        from agentcore.loop import _vision_mode
        ok = (_vision_mode({"vision": True}) == "auto"
              and _vision_mode({"vision": False}) == "off"
              and _vision_mode({"vision": "off"}) == "off"
              and _vision_mode({"vision": "on"}) == "on"
              and _vision_mode({}) == "auto")
        check("_vision_mode maps tri-state and legacy bool", ok)
    except Exception as exc:
        check("_vision_mode maps tri-state and legacy bool", False,
              repr(exc)[:120])

    def fresh(email: str, vision: str) -> tuple[requests.Session, int]:
        s = register(email)
        r = s.put(f"{BASE}/api/settings",
                  json={"vision": vision}, timeout=10)
        assert r.status_code == 200, f"{email} vision set: {r.text[:120]}"
        uid = dbs.get_user_by_email(email)["id"]
        return s, dbs.assistant_chat(uid)

    # V6: the settings API accepts the tri-state and rejects junk.
    s = register("v6@x.io")
    r = s.put(f"{BASE}/api/settings", json={"vision": "banana"},
              timeout=10)
    msg = ""
    try:
        msg = str(r.json().get("detail") or r.json().get("error")
                  or r.json())
    except Exception:
        msg = r.text[:120]
    check("vision=bogus is a 400 naming off/auto/on",
          r.status_code == 400 and all(
              w in msg for w in ("off", "auto", "on")),
          f"{r.status_code} {msg[:90]}")
    r = s.put(f"{BASE}/api/settings", json={"vision": "on"}, timeout=10)
    got = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("vision=on round-trips through GET",
          r.status_code == 200 and got.get("vision") == "on",
          f"got={got.get('vision')}")

    # V1: vision on sends the attachment as an image_url data URL.
    BODIES.clear()
    s, chat = fresh("v1@x.io", "on")
    att = upload(s, "photo.png", SMALL, "image/png")
    turn(dbs, s, chat, "what is this", [att])
    urls = img_urls(BODIES[-1]) if BODIES else []
    check("vision on: body carries image_url data URL (jpeg)",
          bool(urls) and urls[0].startswith("data:image/jpeg;base64,"),
          f"n={len(urls)} head={urls[0][:30] if urls else '-'}")

    # V2: that URL is downscaled to <= 1024px JPEG q85.
    BODIES.clear()
    s, chat = fresh("v2@x.io", "on")
    att = upload(s, "big.png", big_png(1600, 1200), "image/png")
    turn(dbs, s, chat, "describe", [att])
    urls = img_urls(BODIES[-1]) if BODIES else []
    try:
        from PIL import Image
        raw = urls[0].split("base64,", 1)[1]
        import base64
        im = Image.open(io.BytesIO(base64.b64decode(raw)))
        check("big image downscaled: <=1024px JPEG",
              max(im.size) <= 1024 and im.format == "JPEG",
              f"size={im.size} fmt={im.format}")
    except Exception as exc:
        check("big image downscaled: <=1024px JPEG", False,
              repr(exc)[:120])

    # V3: vision off never builds image parts, turn still completes.
    BODIES.clear()
    s, chat = fresh("v3@x.io", "off")
    att = upload(s, "photo.png", SMALL, "image/png")
    turn(dbs, s, chat, "see it?", [att])
    check("vision off: no image_url in any body",
          not any(has_img(b) for b in BODIES),
          f"calls={len(BODIES)}")
    evs = dbs.events_after(chat, 0)
    check("vision off: turn completed normally",
          any(e["type"] == "assistant_message" for e in evs))

    # V4: auto + image-rejecting 400 -> text-only retry + status row.
    BODIES.clear()
    REJECT[0] = 1
    s, chat = fresh("v4@x.io", "auto")
    att = upload(s, "photo.png", SMALL, "image/png")
    turn(dbs, s, chat, "what is this", [att])
    check("auto+reject: retried text-only",
          len(BODIES) == 2 and has_img(BODIES[0])
          and not has_img(BODIES[1]),
          f"calls={len(BODIES)}")
    evs = dbs.events_after(chat, 0)
    check("auto+reject: status row tells the user",
          any(e["type"] == "status" and e["payload"].get("text")
              == "model rejected images — sent text only" for e in evs),
          f"types={[e['type'] for e in evs][-4:]}")
    check("auto+reject: turn completed after fallback",
          any(e["type"] == "assistant_message" and
              e["payload"].get("text") == "done here" for e in evs))

    # V5: auto + every call rejected -> exactly two tries, then error.
    BODIES.clear()
    REJECT[0] = 2
    s, chat = fresh("v5@x.io", "auto")
    att = upload(s, "photo.png", SMALL, "image/png")
    turn(dbs, s, chat, "what is this", [att])
    REJECT[0] = 0
    check("auto+always-400: retry happens exactly once",
          len(BODIES) == 2 and not has_img(BODIES[1]),
          f"calls={len(BODIES)}")
    evs = dbs.events_after(chat, 0)
    check("auto+always-400: failure surfaces as an error event",
          any(e["type"] == "error" for e in evs))

    # V7: a PDF attachment never becomes an image part.
    BODIES.clear()
    s, chat = fresh("v7@x.io", "on")
    att = upload(s, "doc.pdf", PDF, "application/pdf")
    turn(dbs, s, chat, "read this", [att])
    check("pdf never becomes an image part",
          bool(BODIES) and not any(has_img(b) for b in BODIES),
          f"calls={len(BODIES)}")

    # #161: exercise the wire payload, not just the history projection.
    import wave
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, 24000, 0, "NONE", ""))
        wav.writeframes(bytes(48000))
    s, chat = fresh("audio@example.invalid", "off")
    aid = upload(s, "clip.wav", data.getvalue(), "audio/wav")
    for prompt in ("", "What song is this?"):
        BODIES.clear()
        turn(dbs, s, chat, prompt, [aid])
        messages = [m["content"] for b in BODIES for m in b["messages"] if m["role"] == "user"]
        last = messages[-1] if messages else ""
        check("audio reference reaches provider with original instructions" if prompt
              else "audio-only message reaches provider with nonempty content",
              bool(last) and last.startswith(prompt) and f"/uploads/{aid}-clip.wav" in last
              and "audio/wav" in last and "troubadour-audio" in last
              and not any(has_img(b) for b in BODIES))



def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb-vis-"))
    srv = None
    try:
        srv = boot_server(tmp)
        from server import db as dbmod
        dbs = dbmod.Store(str(tmp / "d.db"))
        run_suite(dbs)
        dbs._conn.close()
    except Exception as exc:  # noqa: BLE001 - suite reports, never hides
        check("suite ran without crash", False, repr(exc)[:300])
    finally:
        if srv is not None:
            srv.terminate()
            try:
                srv.wait(timeout=10)
            except Exception:
                srv.kill()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
