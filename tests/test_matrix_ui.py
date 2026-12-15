"""gh #45 Phase 2 (UI): the attachment preview matrix (issue #45).

Playwright suite over the real composer and bubbles. Pins the matrix
clauses: non-svg images inline lazily and open a lightbox; svg and
unknown kinds are download-only anchors with name + size (never an
img); text-ish rows <= 64 KiB expand to the file's content and larger
ones do not; audio rows get native controls; message.attach rows
render inside the AGENT bubble; and an over-cap pick surfaces the
friendly error toast with no chip left behind.

#52 on top: every row exposes BOTH affordances - image, audio and
small-text rows carry a download anchor (also inside the image
lightbox and the text summary, where the click must not close or
toggle anything), pdf and over-cap text gain a browser-tab Preview
anchor, svg stays download-only on the XSS decision.

Run: python3 tests/test_matrix_ui.py  (ports 8954-8956)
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
from _boot import wait_up

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = os.environ.get("TB_PORT", "8954")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8955"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8956"))
PASSWORD = "mtx-pass-1-xyz"
EVID = Path("/tmp/evidence_upl45m")
RESULTS: list[tuple[str, bool, str]] = []
ATTACH_PROMPT = "agent attach please"

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00"
       b"\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc"
       b"\x00\x01\x00\x01\x05\x18\x0b\x80\x00\x00\x00\x00IEND\xaeB`\x82")
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>x</script></svg>'
NOTES = b"line one of notes\nsecond line\n"
BIGTXT = b"x" * (70 << 10)
PDF = b"%PDF-1.4\n%stub-stub\n"
MP3 = b"ID3\x03\x00\x00\x00\x00stub-mp3-bytes"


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
    """Route the fixture by turn, not by the next request to arrive."""

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        messages = json.loads(self.rfile.read(length))["messages"]
        prompt = next((m.get("content") for m in reversed(messages)
                       if m["role"] == "user"), None)
        msg = {"content": "done here"}
        if prompt == ATTACH_PROMPT:
            msg = ({"content": "made it"} if messages[-1]["role"] == "tool"
                   else tool_call("workspace/shot.png"))
        body = {
            "id": "c", "object": "chat.completion", "model": "fake",
            "choices": [{"index": 0, "finish_reason": "stop",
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
if [[ "$*" == *"ffmpeg -nostdin"* ]]; then cat >/dev/null; echo out_time_us=1000000; echo progress=end; exit 0; fi
case "$1" in
  inspect) echo running ;;
  port) echo "6080/tcp -> 127.0.0.1:@NOVNC@" ;;
  exec)
    cmd="${@: -1}"
    case "$cmd" in
      *"base64 -w0 "*) base64 -w0 "$STUB_FIXTURES/shot.png" ;;
      *"base64 -d"*) cat >/dev/null ;;
      *) cat >/dev/null; echo ok ;;
    esac ;;
esac
exit 0
"""


def write_stub(tmp: Path) -> Path:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (tmp / "fix").mkdir(exist_ok=True)
    (tmp / "fix" / "shot.png").write_bytes(PNG)
    stub = bin_dir / "docker"
    stub.write_text(_STUB.replace("@NOVNC@", str(NOVNC_PORT)))
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp: Path) -> subprocess.Popen:
    stub = write_stub(tmp)
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_FIXTURES=str(tmp / "fix"),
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


def login(pg, s: requests.Session) -> None:
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")


def pick_file(pg, name: str, blob: bytes) -> None:
    path = EVID / name
    path.write_bytes(blob)
    pg.locator(".composer input[type=file]").set_input_files(str(path))


def send(pg, text: str) -> None:
    pg.fill(".composer__ta", text)
    pg.locator(".composer button[type=submit], .composer__send").first.click()


def wait_bubbles(pg, n: int, timeout: int = 12000) -> None:
    end = time.time() + timeout / 1000
    while time.time() < end:
        if pg.locator(".bubble").count() >= n:
            return
        time.sleep(0.2)


def run_matrix(pg) -> None:
    # M1: png lazily inline, click opens lightbox, click closes.
    open_chat = pg.locator("button:has-text('New chat')")
    previous_composer = pg.locator(".composer__ta").element_handle()
    open_chat.first.click()
    pg.wait_for_function("(old) => !old.isConnected", arg=previous_composer)
    pg.wait_for_selector(".composer__ta", timeout=10000)
    pick_file(pg, "photo.png", PNG)
    pg.wait_for_selector(".attach-chip:has-text('photo.png')", timeout=8000)
    send(pg, "look")
    img = pg.locator(".bubble--user .b__attach img").first
    img.wait_for(state="visible", timeout=15000)
    check("png strip img is lazy-loaded",
          img.get_attribute("loading") == "lazy",
          f"loading={img.get_attribute('loading')}")
    img.click()
    lb = pg.locator(".lightbox")
    check("click opens lightbox", lb.count() == 1, f"n={lb.count()}")
    if lb.count():
        lb.first.click()
        check("lightbox click closes it",
              pg.locator(".lightbox").count() == 0)
    else:
        check("lightbox click closes it", False, "no lightbox")

    # M2: svg is download-only, never an img; name + size + download.
    pick_file(pg, "pic.svg", SVG)
    pg.wait_for_selector(".attach-chip:has-text('pic.svg')", timeout=8000)
    send(pg, "svg")
    pg.wait_for_selector(".bubble--user:has-text('svg')", timeout=10000)
    time.sleep(0.6)
    svgb = pg.locator(".bubble--user:has-text('svg')").last
    check("svg renders no inline img in its bubble",
          svgb.locator(".b__attach img").count() == 0,
          f"imgs={svgb.locator('.b__attach img').count()}")
    dl = pg.locator("a.b__attach__file:has-text('pic.svg')").first
    check("svg has a download anchor", dl.count() == 1,
          f"n={dl.count()}")
    if dl.count():
        check("svg anchor targets raw route with download attr",
              "/raw" in (dl.get_attribute("href") or "")
              and dl.get_attribute("download") is not None,
              f"href={dl.get_attribute('href')}")
        check("download row shows the size", f"{len(SVG)} B" in
              (dl.inner_text()), f"text={dl.inner_text()[:60]}")
    else:
        check("svg anchor targets raw route with download attr", False,
              "no anchor")
        check("download row shows the size", False, "no anchor")

    # M3: small text expands to its content.
    pick_file(pg, "notes.txt", NOTES)
    pg.wait_for_selector(".attach-chip:has-text('notes.txt')", timeout=8000)
    send(pg, "notes")
    det = pg.locator("details.b__attach__text").first
    collapsed_ok = False
    try:
        det.wait_for(state="visible", timeout=8000)
        collapsed_ok = det.get_attribute("open") is None
        det.locator("summary").click()
        pre = pg.locator("details.b__attach__text pre")
        pre.first.wait_for(state="visible", timeout=5000)
        body_txt = pre.first.inner_text()
    except Exception as exc:
        body_txt = f"<exc {exc}>"
    check("text preview starts collapsed", collapsed_ok,
          "details missing" if not collapsed_ok else "")
    check("text preview expands to the file's content",
          "line one of notes" in body_txt, f"pre={body_txt[:60]}")

    # M4: text above 64 KiB gets no expander.
    pick_file(pg, "big.txt", BIGTXT)
    pg.wait_for_selector(".attach-chip:has-text('big.txt')", timeout=8000)
    send(pg, "bigtxt")
    pg.wait_for_selector(".bubble--user:has-text('bigtxt')", timeout=10000)
    time.sleep(0.8)
    check("text over 64 KiB never expands",
          pg.locator("details.b__attach__text:has-text('big.txt')")
          .count() == 0,
          f"details={pg.locator('details.b__attach__text').count()}")

    # M7: audio row gets native controls (needs an audio kind).
    pick_file(pg, "ding.mp3", MP3)
    chip = pg.locator(".attach-chip:has-text('ding.mp3')")
    try:
        chip.wait_for(state="visible", timeout=5000)
        send(pg, "audio")
        au = pg.locator(".b__attach audio[controls]").first
        au.wait_for(state="attached", timeout=10000)
        check("audio row renders native controls", True)
    except Exception as exc:
        check("audio row renders native controls", False, repr(exc)[:120])

    # M5: pdf is icon + name + size + download.
    pick_file(pg, "doc.pdf", PDF)
    pg.wait_for_selector(".attach-chip:has-text('doc.pdf')", timeout=8000)
    send(pg, "pdf")
    pg.wait_for_selector(".bubble--user:has-text('pdf')", timeout=10000)
    time.sleep(0.6)
    pdfrow = pg.locator("a.b__attach__file:has-text('doc.pdf')").first
    check("pdf download row: name and size", pdfrow.count() == 1
          and f"{len(PDF)} B" in pdfrow.inner_text(),
          f"row={pdfrow.inner_text()[:60] if pdfrow.count() else 'none'}")

    # M6: message.attach rows render inside the AGENT bubble.
    send(pg, ATTACH_PROMPT)
    agent_strip = pg.locator(".bubble--agent .b__attach img")
    try:
        agent_strip.first.wait_for(state="visible", timeout=12000)
        pg.get_by_text("made it", exact=True).wait_for(timeout=12000)
        events = pg.evaluate("async () => (await fetch(`/api/chats/${state.chatId}/events`)).json()")
        requested = next(e for e in events if e["type"] == "user_message"
                         and e["payload"]["text"] == ATTACH_PROMPT)
        finished = next(e for e in events if e["type"] == "assistant_message"
                        and e["payload"].get("text") == "made it")
        final_rows = finished["payload"].get("attachments", [])
        immediate_rows = [a for e in events if e["type"] == "attachment"
                          and requested["seq"] < e["seq"] < finished["seq"]
                          for a in e["payload"]["attachments"]]
        check("assistant_message attachment renders in agent bubble",
              len(immediate_rows) == len(final_rows) == 1
              and immediate_rows[0]["id"] == final_rows[0]["id"]
              and final_rows[0]["name"] == "shot.png"
              and agent_strip.count() == 1,
              "same file on the immediate and final events, rendered once")
    except Exception as exc:
        check("assistant_message attachment renders in agent bubble",
              False, repr(exc)[:120])

    # M8: over-cap pick -> friendly toast, no chip left behind.
    pick_file(pg, "huge.png", PNG + b"\x00" * (1 << 20))
    toast = pg.locator(".toast")
    try:
        toast.first.wait_for(state="visible", timeout=6000)
        toast_txt = toast.first.inner_text()
    except Exception as exc:
        toast_txt = f"<exc {exc}>"
    check("over-cap upload surfaces an error toast naming the cap",
          "cap" in toast_txt, f"toast={toast_txt[:80]}")
    check("rejected file leaves no pending chip",
          pg.locator(".attach-chip:has-text('huge.png')").count() == 0)


def run_dlpreview(pg) -> None:
    """gh #52: download + preview anchors on every safe row.

    Rides the bubbles run_matrix already produced - rows persist, so
    the checks target their owners directly. Behavioral guards: the
    lightbox download click must not dismiss the overlay, the summary
    download click must not toggle the disclosure, and svg must not
    gain a preview anchor (same-origin XSS refusal, issue #45).
    """
    # D1: image row carries a download anchor beside the img.
    try:
        dl = pg.locator(
            ".bubble--user:has(img) .b__attach a.b__attach__dlbtn").first
        dl.wait_for(state="attached", timeout=6000)
        href = dl.get_attribute("href") or ""
        check("gh #52 image row has download anchor on raw route",
              href.endswith("/raw")
              and dl.get_attribute("download") == "photo.png",
              f"href={href[:70]}")
    except Exception as exc:
        check("gh #52 image row has download anchor on raw route",
              False, repr(exc)[:120])

    # D2: lightbox carries its own download anchor; clicking it
    # downloads without dismissing; the background still dismisses.
    try:
        img = pg.locator(".bubble--user .b__attach img").first
        img.click()
        lb = pg.locator(".lightbox")
        lb_dl = lb.locator("a.b__attach__dlbtn[download]")
        lb_dl.first.wait_for(state="attached", timeout=6000)
        with pg.expect_download(timeout=8000):
            lb_dl.first.click()
        still = pg.locator(".lightbox").count()
        check("gh #52 lightbox download click keeps lightbox open",
              still == 1, f"n={still}")
        lb.first.click(position={"x": 8, "y": 8})
        check("gh #52 lightbox background click still closes",
              pg.locator(".lightbox").count() == 0)
    except Exception as exc:
        check("gh #52 lightbox download click keeps lightbox open",
              False, repr(exc)[:120])
        check("gh #52 lightbox background click still closes",
              False, "exception above")

    # D3: audio row gains the sibling download anchor.
    try:
        n = pg.locator(".b__attach:has(audio) a.b__attach__dlbtn").count()
        check("gh #52 audio row has a download anchor", n == 1, f"n={n}")
    except Exception as exc:
        check("gh #52 audio row has a download anchor", False,
              repr(exc)[:120])

    # D4: the text summary carries the anchor; clicking it downloads
    # and leaves the disclosure state exactly as it was (M3 left the
    # row OPEN, so a toggling click would flip it closed).
    try:
        sm_dl = pg.locator(
            "details.b__attach__text summary a.b__attach__dlbtn").first
        sm_dl.wait_for(state="attached", timeout=6000)
        det = pg.locator("details.b__attach__text").first
        before = det.get_attribute("open")
        with pg.expect_download(timeout=8000):
            sm_dl.click()
        after = (pg.locator("details.b__attach__text").first
                 .get_attribute("open"))
        check("gh #52 summary download keeps the disclosure state",
              before == after, f"before={before} after={after}")
    except Exception as exc:
        check("gh #52 summary download keeps the disclosure state",
              False, repr(exc)[:120])

    # D5: text above the preview cap gains a browser-tab Preview
    # anchor on the inline route.
    try:
        bub = pg.locator(
            ".bubble--user:has(a.b__attach__file:has-text('big.txt'))")
        op = bub.locator("a.b__attach__open")
        href = (op.first.get_attribute("href") or "") if op.count() else ""
        check("gh #52 big text gains a preview anchor",
              op.count() == 1 and "inline=1" in href
              and op.first.get_attribute("target") == "_blank",
              f"n={op.count()} href={href[:70]}")
    except Exception as exc:
        check("gh #52 big text gains a preview anchor", False,
              repr(exc)[:120])

    # D6: pdf keeps its download row intact AND gains the Preview
    # anchor (noopener, inline route).
    try:
        bub2 = pg.locator(
            ".bubble--user:has(a.b__attach__file:has-text('doc.pdf'))")
        op2 = bub2.locator("a.b__attach__open[href*='inline=1']")
        rel = (op2.first.get_attribute("rel") or "") if op2.count() else ""
        check("gh #52 pdf row: download intact plus preview anchor",
              bub2.locator("a.b__attach__file[download]").count() == 1
              and op2.count() == 1 and "noopener" in rel,
              f"dl={bub2.locator('a.b__attach__file[download]').count()}"
              f" open={op2.count()} rel={rel}")
    except Exception as exc:
        check("gh #52 pdf row: download intact plus preview anchor",
              False, repr(exc)[:120])

    # D7: svg stays download-only - the XSS refusal must not be
    # widened by the new preview affordance.
    try:
        svgb = pg.locator(
            ".bubble--user:has(a.b__attach__file:has-text('pic.svg'))")
        check("gh #52 svg stays download-only (no preview anchor)",
              svgb.locator("a.b__attach__open").count() == 0
              and svgb.locator("a.b__attach__file[download]").count() == 1,
              f"open={svgb.locator('a.b__attach__open').count()}")
    except Exception as exc:
        check("gh #52 svg stays download-only (no preview anchor)",
              False, repr(exc)[:120])

    # D8: the agent's own message.attach row is downloadable - the
    # owner's ask names AI-attached files specifically.
    try:
        ad = pg.locator(
            ".bubble--agent .b__attach a.b__attach__dlbtn").first
        ad.wait_for(state="attached", timeout=6000)
        check("gh #52 agent-attached file carries a download anchor",
              ad.get_attribute("download") == "shot.png",
              f"download={ad.get_attribute('download')}")
    except Exception as exc:
        check("gh #52 agent-attached file carries a download anchor",
              False, repr(exc)[:120])


def main() -> int:
    EVID.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="tb-mtx-"))
    srv = None
    try:
        srv = boot_server(tmp)
        from playwright.sync_api import sync_playwright
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": "mtx@x.io", "password": PASSWORD},
                   timeout=10)
        assert r.status_code == 201, r.text[:120]
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-q", "model": "fake", "policy": "standard"},
            timeout=10)
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 800})
            try:
                login(page, s)
                run_matrix(page)
                run_dlpreview(page)
            finally:
                browser.close()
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
