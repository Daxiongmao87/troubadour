"""gh #45 Phase 1 (UI): composer paperclip, pending chips, bubble strip.

Drives the real UI end to end against a stub-booted server with a fake
LLM: the paperclip and hidden file input exist in the composer; picking
a file uploads it and paints a removable pending chip (name only, never
a blob path); sending carries the attachment into the user bubble as a
strip - an inline <img> from the raw route for images, a name chip for
documents; empty text with a pending file still sends and auto-titles a
fresh chat from the file name; a message sent while a turn runs carries
its attachment through the pending row and into the drained bubble; the
strip survives reload; nothing overflows at the 375 minimum width.

Red semantics: every scenario is a guarded block, so a missing selector
records a FAIL line rather than crashing before the TOTAL footer.
Negative controls: the chip name proves the page rendered the pick; the
strip img must report loaded bytes so a 404 src cannot pass; the bubble
count must increase, so a wait can never match an older bubble vacuously.
Red before the feature: the paperclip selector finds nothing.

Screenshots land in /tmp/evidence_upl45ui (ephemeral, never committed).
"""
from __future__ import annotations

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
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8941")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8942"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8943"))
PASSWORD = "ui-upl-pass-1"
EVID = Path("/tmp/evidence_upl45ui")
RESULTS: list[tuple[str, bool, str]] = []
LLM_DELAY = [0.0]  # mutable knob: set >0 to hold a turn busy
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00"
       b"\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc"
       b"\x00\x01\x00\x01\x05\x18\x0b\x80\x00\x00\x00\x00IEND\xaeB`\x82")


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
    """Docker PATH stub: ``running`` + novnc port map, per uploads suite.

    A bare ``exit 0`` reads as a stopped sandbox and strands turns in
    ``_wait_ports`` (manager.py:465), starving the queue drain asserted
    below; recipe copied from tests/test_uploads_server.py.
    """
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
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
    for _ in range(80):
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code < 500:
                return srv
        except requests.ConnectionError:
            time.sleep(0.25)
    raise RuntimeError("server did not boot")


def register(email: str) -> requests.Session:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": email, "password": PASSWORD}, timeout=10)
    assert r.status_code == 201, r.text[:120]
    return s


def open_new_chat(pg):
    """Create and open a fresh chat: sidebar New chat button."""
    pg.locator("button:has-text('New chat')").first.click()
    pg.wait_for_selector(".composer__ta", timeout=10000)


def pick_file(pg, name: str, blob: bytes):
    """Drive the hidden composer input directly (no native picker)."""
    path = EVID / name
    path.write_bytes(blob)
    pg.locator(".composer input[type=file]").set_input_files(str(path))


def run_ui(pg, s):
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")
    open_new_chat(pg)

    # -- S1: the composer exposes paperclip + hidden file input ----------
    try:
        clip = pg.locator("button[aria-label='Attach files']")
        has_input = pg.locator(".composer input[type=file]").count() == 1
        check("paperclip button exists", clip.count() == 1,
              f"count={clip.count()}")
        check("hidden file input exists", has_input)
        if clip.count() != 1 or not has_input:
            return  # everything below drives them; stop cleanly red
    except Exception as exc:
        check("S1 paperclip probe (exception)", False, repr(exc)[:120])
        return

    # -- S2: pick paints a removable pending chip -------------------------
    try:
        pick_file(pg, "photo.png", PNG)
        pg.wait_for_selector(".attach-chip:has-text('photo.png')",
                             timeout=8000)
        chip_html = pg.locator(".attach-chip").first.inner_html()
        check("pending chip names the file", "photo.png" in chip_html)
        pg.locator(".attach-chip button").first.click()
        time.sleep(0.3)
        check("chip remove empties the tray",
              pg.locator(".attach-chip").count() == 0,
              f"chips={pg.locator('.attach-chip').count()}")
        pg.screenshot(path=str(EVID / "s2_chip.png"))
        pick_file(pg, "photo.png", PNG)  # re-pick for the send below
        pg.wait_for_selector(".attach-chip:has-text('photo.png')",
                             timeout=8000)
    except Exception as exc:
        check("S2 chip flow (exception)", False, repr(exc)[:120])

    # -- S3: image send -> inline strip in the user bubble ----------------
    try:
        before = pg.locator(".bubble--user").count()
        pg.locator(".composer__ta").fill("look at this")
        pg.locator(".composer__send").click()
        pg.wait_for_function(
            "n => document.querySelectorAll('.bubble--user').length > n",
            arg=before, timeout=10000)
        pg.wait_for_selector(
            ".bubble--user .b__attach img[src*='/api/attachments/']",
            timeout=10000)
        loaded = pg.evaluate(
            "() => { const i = document.querySelector"
            "('.bubble--user .b__attach img');"
            " return i ? i.naturalWidth : 0; }")
        check("bubble strip image loaded (not a 404 src)", loaded >= 1,
              f"naturalWidth={loaded}")
        src = pg.locator(".bubble--user .b__attach img").first.get_attribute(
            "src") or ""
        check("strip img served by raw route inline",
              "inline=1" in src, src[:90])
        pg.screenshot(path=str(EVID / "s3_bubble.png"))
    except Exception as exc:
        check("S3 image strip (exception)", False, repr(exc)[:120])

    # -- S4: empty text with a fresh pick still sends ---------------------
    try:
        before = pg.locator(".bubble--user").count()
        pick_file(pg, "notes.txt", b"quarterly numbers")
        pg.wait_for_selector(".attach-chip:has-text('notes.txt')",
                             timeout=8000)
        pg.locator(".composer__send").click()  # textarea intentionally empty
        pg.wait_for_function(
            "n => document.querySelectorAll('.bubble--user').length > n",
            arg=before, timeout=10000)
        strip = pg.locator(".bubble--user").last.locator(".b__attach").first
        check("txt attachment is a name chip, never an img",
              "notes.txt" in strip.inner_text()
              and strip.locator("img").count() == 0)
    except Exception as exc:
        check("S4 empty-text send (exception)", False, repr(exc)[:120])

    # -- S5: queue carry - attachment rides the busy-turn queue -----------
    try:
        LLM_DELAY[0] = 2.5
        pg.locator(".composer__ta").fill("busy turn")
        pg.locator(".composer__send").click()
        time.sleep(0.5)
        pick_file(pg, "queued-doc.md", b"# queued")
        pg.wait_for_selector(".attach-chip:has-text('queued-doc.md')",
                             timeout=8000)
        pg.locator(".composer__send").click()
        pg.wait_for_selector(".queued-row:has-text('queued-doc.md')",
                             timeout=8000)
        check("pending row names the queued attachment", True)
        pg.wait_for_selector(
            ".bubble--user .b__attach:has-text('queued-doc')",
            timeout=15000)
        check("drained bubble carries the attachment", True)
    except Exception as exc:
        check("S5 queue carry (exception)", False, repr(exc)[:120])
    finally:
        LLM_DELAY[0] = 0.0

    # -- S6: reload persistence (reopen by row, titles are ambiguous ------
    # while auto-title is the very feature under test: both chats read
    # "New chat"; rows are div.thread > button.thread__title per
    # app.js:565-569; the right row is the one whose view shows the strip)
    try:
        pg.reload(wait_until="networkidle")
        pg.wait_for_selector(".thread__title", timeout=10000)
        n = pg.locator(".thread__title").count()
        found = False
        for i in range(n):
            pg.locator(".thread__title").nth(i).click()
            pg.wait_for_selector(".composer__ta", timeout=8000)
            time.sleep(0.6)  # drawChat fills bubbles from the event fetch
            if pg.locator(".bubble--user .b__attach img").count() >= 1:
                found = True
                break
        check("strip survives reload in reopened chat", found, f"rows={n}")
    except Exception as exc:
        check("S6 reload (exception)", False, repr(exc)[:120])

    # -- S7: 375 minimum width keeps composer + strip inside --------------
    try:
        pg.set_viewport_size({"width": 375, "height": 720})
        time.sleep(0.3)
        overflow = pg.evaluate("document.scrollingElement.scrollWidth")
        inner = pg.evaluate("window.innerWidth")
        check("no horizontal overflow at 375", overflow <= inner,
              f"scrollWidth={overflow} inner={inner}")
        pg.screenshot(path=str(EVID / "s7_mobile.png"))
    except Exception as exc:
        check("S7 mobile width (exception)", False, repr(exc)[:120])


def run_title_case(s: requests.Session):
    """Empty-text send auto-titles a fresh chat from the file name."""
    r = s.post(f"{BASE}/api/chats", json={"title": ""}, timeout=10)
    # chats_create returns the row bare -> FastAPI 200 (register differs:
    # explicit 201). Read from routes.py:181-186 after the first red run
    # crashed asserting 201 against a body that proved creation worked.
    assert r.status_code in (200, 201), r.text[:120]
    cid = r.json()["id"]
    up = s.post(f"{BASE}/api/uploads",
                files={"file": ("sunset.png", PNG, "image/png")},
                data={"chat_id": str(cid)}, timeout=30)
    assert up.status_code == 200, up.text[:120]
    aid = up.json()["id"]
    import websockets.sync.client as wsc
    url = f"ws://127.0.0.1:{PORT}/ws/chat/{cid}"
    with wsc.connect(url, additional_headers=[
            ("Cookie", f"tb_session={s.cookies.get('tb_session')}")]) as ws:
        ws.send(json.dumps({"type": "user_message", "text": "",
                            "attachments": [aid]}))
        deadline = time.time() + 8
        while time.time() < deadline:
            try:
                msg = json.loads(ws.recv(timeout=0.5))
            except TimeoutError:
                continue
            except Exception:
                break
            if msg.get("type") == "user_message":
                break
    chats = s.get(f"{BASE}/api/chats", timeout=10).json()
    title = next((c["title"] for c in chats if c["id"] == cid), "")
    check("empty-text send titles chat from file name",
          title == "sunset.png", f"title={title!r}")


def main() -> int:
    EVID.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="tb-upl-ui-"))
    try:
        srv = boot_server(tmp)
        try:
            s = register(f"ui{int(time.time())}@x.io")
            s.put(f"{BASE}/api/settings", json={
                "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
                "api_key": "sk-q", "model": "fake", "policy": "standard"},
                timeout=10)
            run_title_case(s)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(
                    args=["--no-sandbox", "--disable-dev-shm-usage"])
                ctx = browser.new_context(bypass_csp=True, viewport={"width": 1280,
                                                    "height": 800})
                pg = ctx.new_page()
                try:
                    run_ui(pg, s)
                finally:
                    browser.close()
        finally:
            srv.terminate()
            try:
                srv.wait(timeout=10)
            except subprocess.TimeoutExpired:
                srv.kill()
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
