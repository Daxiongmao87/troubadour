"""gh #77 visual gate: a desktop frame's trip is a row the human can read.

The owner's question was "did the agent actually take that screenshot, and
did the model get it?" The old harness answered it in neither direction: a
frame resurrected from history rode every later request silently, and a
frame that could not be read vanished without a trace. Both are now events
(``agentcore/loop.py`` ``_attach_image``), and this suite proves they REACH
THE SCREEN, driven through the real flow: register, send a message, the
model calls ``desktop.screenshot``, look at the transcript.

Expected values, declared before measuring:
  capture turn       one visual action in activity, no standalone bubble
  after reload       the same count and accessible description
  turn with no
     capture         the count is UNCHANGED -- this is the resurrection
                     control: the older capture is in the replayed history
                     and must not paint a second row
  capture whose
     bytes are gone  exactly one row containing "could not be read", and
                     zero new attach rows
  desktop 1280       no horizontal overflow (scrollWidth <= 1280) and the
                     attach row's right edge <= 1280
  mobile 375         horizontal overflow delta <= 1px

Screenshots land in /tmp (ephemeral, never committed). Private ports
8291/8292/8293 so a live server is never touched.
"""
import io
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
from _ui import new_chat
from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PORT = "8291"
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = 8292
NOVNC_PORT = 8293
PASSWORD = "frame-pass-1234"

RESULTS: list[tuple[str, bool, str]] = []

_buf = io.BytesIO()
Image.new("RGB", (1600, 900), (12, 40, 90)).save(_buf, format="PNG")
PNG = _buf.getvalue()

#: The scripted capture fires exactly once per (model, human ask). The
#: engine's own first-meeting turn asks different text, so it can never
#: spend the call, and any later pass of the same turn gets plain text and
#: ends. A once-per-model flag let the greeting consume the frame.
THREAD = "look at the screen"  # the side chat the gate sends into
CAPTURE_ASK = {("fake-shot", THREAD), ("fake-miss", "and again?")}
REPLY = {"fake-shot": "The screen shows a blue window.",
         "fake-miss": "The capture did not come back.",
         "fake-plain": "Nothing to capture here."}

SPENT: set = set()  # (model, ask) whose scripted capture already fired


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{detail[:150]}]" if detail else ""))


class OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class FakeLLM(BaseHTTPRequestHandler):
    """Tool call once per scripted ask, plain text on every other pass.

    ``desktop.screenshot`` is the scripted call; the loop's second pass
    for the closing text falls through to plain content, so every turn
    terminates."""

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{}")
        model = body.get("model", "fake-plain")
        msgs = body.get("messages") or []
        # Key the capture on the human ask, once per ask -- not on a shared
        # flag, and not on the request tail. The tail cannot work: a
        # successful tool round is answered with an attached-frame USER row
        # (agentcore/loop.py _attach_image), so the closing request does not
        # end with a tool message, and a failed round appends nothing at
        # all. Answering either with another call loops the turn until the
        # harness caps it (242 attach rows, no reply).
        last_user = next((m for m in reversed(msgs)
                          if m.get("role") == "user"), None)
        content = (last_user or {}).get("content")
        ask = content if isinstance(content, str) else " ".join(
            str(p.get("text", "")) for p in content or []
            if isinstance(p, dict))
        key = (model, ask.strip())
        if key in CAPTURE_ASK and key not in SPENT:
            SPENT.add(key)
            msg = {"content": None, "tool_calls": [{
                "id": "call-shot", "type": "function",
                "function": {"name": "desktop.screenshot",
                             "arguments": "{}"}}]}
        else:
            msg = {"content": REPLY.get(model, "Noted.")}
        raw = json.dumps({
            "id": "c", "object": "chat.completion", "model": model,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", **msg}}],
            "usage": {},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *a):
        pass


_STUB = """#!/usr/bin/env bash
case "$1" in
  inspect) echo running ;;
  port) echo "6080/tcp -> 127.0.0.1:@NOVNC@" ;;
  exec)
    cmd="${@: -1}"
    case "$cmd" in
      *"base64 -w0 "*)
        f="${cmd##*base64 -w0 }"
        # The capture tool reads its own bytes back from /tmp/d.png
        # (agentcore/desktop.py:49-51); only the harness's re-read of the
        # SAVED frame under workspace/screenshots may fail, or the toggle
        # breaks the tool and the attach is never attempted at all.
        case "$f" in
          /home/guest/workspace/screenshots/*)
            if [ -f "$STUB_MISS" ]; then
              echo "base64: read failed" >&2; exit 1; fi ;;
        esac
        base64 -w0 "$STUB_FIXTURES/frame.png" ;;
      *) cat >/dev/null; echo ok ;;
    esac ;;
esac
exit 0
"""
# The container's capture file is named desktop-<epoch>.png at call time,
# so the stub serves the fixture for WHATEVER path the loop asks for: the
# point under test is the frame's trip through the harness, not the
# container's file naming.


def write_stub(tmp: Path) -> Path:
    bin_dir = tmp / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (tmp / "fix").mkdir(exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(_STUB.replace("@NOVNC@", str(NOVNC_PORT)))
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp: Path) -> subprocess.Popen:
    stub = write_stub(tmp)
    env = dict(os.environ,
               PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_FIXTURES=str(tmp / "fix"),
               STUB_MISS=str(tmp / "miss"),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_UPLOAD_ROOT=str(tmp / "upl"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    wait_up(BASE)
    return srv


def register(email: str) -> requests.Session:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": email, "password": PASSWORD}, timeout=10)
    assert r.status_code == 201, r.text[:120]
    return s


def use_model(s: requests.Session, model: str) -> None:
    r = s.put(f"{BASE}/api/settings", json={
        "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
        "api_key": "sk-fake", "model": model}, timeout=10)
    assert r.status_code == 200, r.text[:120]


def bubbles(pg) -> list[dict]:
    return pg.evaluate("""() => [...document.querySelectorAll(
        '.chat__inner .bubble')].map(n => ({cls: n.className,
                                            text: n.innerText}))""")


def frame_rows(pg) -> list[dict]:
    return [b for b in bubbles(pg)
            if "desktop frame attached to this request" in b["text"]]


def counts(pg):
    return pg.locator('.chat__inner [data-metric="vision"]').all_text_contents()


def lost_rows(pg) -> list[dict]:
    return [b for b in bubbles(pg) if "could not be read" in b["text"]]


def open_chat(pg, title: str) -> int:
    """Open the sidebar thread named `title`; return its chat id.

    A reload re-targets the anchor chat (web/app.js:587-590 opens the
    first non-agent chat), so a thread-scoped assertion must select it
    again first. Measuring whatever the boot draws reads a transcript the
    test never sent into."""
    cid = pg.evaluate("""async (t) => {
        const j = await (await fetch('/api/chats')).json();
        const c = (Array.isArray(j) ? j : (j.chats || []))
            .find((x) => x.title === t);
        return c ? c.id : null; }""", title)
    assert cid, f"no thread titled {title!r}"
    pg.locator(f"button.thread__title:has-text({title!r})").first.click()
    assert wait_for(lambda: pg.evaluate("() => state.chatId") == cid), \
        f"view never switched to chat {cid}"
    time.sleep(0.3)
    return cid


def user_rows(pg, needle: str) -> list[dict]:
    """Transcript rows the sender sees as their own bubble."""
    return [b for b in bubbles(pg)
            if needle in b["text"] and "bubble--user" in b["cls"]]


def wait_for(pred, timeout: float = 25.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.25)
    return False


def send(pg, text: str) -> None:
    pg.fill(".composer__ta", text)
    pg.keyboard.press("Enter")


def run_ui(pg, s, tmp: Path) -> None:
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")
    pg.set_viewport_size({"width": 1280, "height": 800})

    # --- turn 1: the model really calls desktop.screenshot -------------
    # Rows are measured after a reload -- the full render the app performs
    # from STORED events, which is what makes the transcript answer the
    # owner's question. Measured live they do not appear, and the reason is
    # NOT this feature: a control socket subscribed to the chat before the
    # turn received only ['user_message', 'assistant_message'] for a turn
    # that also emitted tool_call, tool_result and the frame status row,
    # all of which are in the store. Every mid-turn row (tool rows, the
    # compaction notice) shares that gap, so live delivery is reported as
    # its own defect instead of being pinned here as expected behaviour.
    use_model(s, "fake-shot")
    pg.reload(wait_until="networkidle")
    anchor = pg.evaluate("() => state.chatId")
    new_chat(pg)
    time.sleep(0.4)
    send(pg, THREAD)
    landed = wait_for(lambda: any("blue window" in b["text"]
                                  for b in bubbles(pg)), timeout=30)
    check("capture turn ends with its reply (control)", landed, "")
    check("the capture turn is this send, not the anchor's greeting",
          pg.evaluate("() => state.chatId") != anchor,
          f"view={pg.evaluate('() => state.chatId')} anchor={anchor}")

    # From here every frame assertion is scoped to the chat this send
    # opened. An earlier run of this gate measured whatever the reload
    # re-targeted (the anchor), where the frame row had been produced by
    # the engine's first-meeting turn, not by the send under test.
    pg.reload(wait_until="networkidle")
    open_chat(pg, THREAD)
    check("the sender's own message renders as a user bubble",
          len(user_rows(pg, THREAD)) == 1,
          str([b["cls"] for b in bubbles(pg) if THREAD in b["text"]]))
    check("capture turn counts one visual action", counts(pg) == ["1"], str(counts(pg)))
    check("no standalone capture notice", not frame_rows(pg), str(frame_rows(pg)))
    summary = pg.locator('.actgroup__sum:has([data-metric="vision"])').first
    check("count is accessible", "1 visual input action" in summary.get_attribute("aria-label"), "")
    summary.press("Enter")
    detail = pg.locator(".actgroup[open] .bubble--system", has_text="Desktop screenshot")
    check("keyboard expansion shows one visual detail", detail.count() == 1 and detail.is_visible(), "")
    summary.press("Enter")
    for width in (1280, 375):
        pg.set_viewport_size({"width": width, "height": 812})
        for dark in (False, True):
            pg.evaluate("dark => document.documentElement.classList.toggle('dark', dark)", dark)
            summary.scroll_into_view_if_needed()
            pg.screenshot(path=f"/tmp/tb77-frame-{width}-{dark}.png", animations="disabled")
    pg.set_viewport_size({"width": 1280, "height": 800})
    pg.evaluate("document.documentElement.classList.remove('dark')")
    pg.screenshot(path="/tmp/tb77_frame_desktop.png")

    # --- reload: the row is a stored event, not a live status ----------
    pg.reload(wait_until="networkidle")
    open_chat(pg, THREAD)
    check("reload keeps the visual count",
          counts(pg) == ["1"] and not frame_rows(pg), str(counts(pg)))

    # --- control: a turn with no capture paints no frame row -----------
    use_model(s, "fake-plain")
    pg.reload(wait_until="networkidle")
    open_chat(pg, THREAD)
    send(pg, "and now?")
    ok = wait_for(lambda: any("Nothing to capture here." in b["text"]
                              for b in bubbles(pg)), timeout=30)
    check("no-capture turn still ends with its reply (control)", ok, "")
    time.sleep(0.6)
    check("no-capture turn paints no second frame row (gh #77 defect)",
          counts(pg) == ["1"] and not frame_rows(pg), str(counts(pg)))

    # --- a capture whose bytes are gone says so ------------------------
    (tmp / "miss").write_text("1")
    use_model(s, "fake-miss")
    pg.reload(wait_until="networkidle")
    open_chat(pg, THREAD)
    send(pg, "and again?")
    ok = wait_for(lambda: any("did not come back" in b["text"]
                              for b in bubbles(pg)), timeout=30)
    check("failed capture ends with its reply (control)", ok, "")
    pg.reload(wait_until="networkidle")
    open_chat(pg, THREAD)
    lr = lost_rows(pg)
    check("unreadable capture paints the lost-frame row", len(lr) == 1,
          lr[0]["text"][:150] if lr else "no lost-frame row")
    check("lost frame adds no attach row (nothing was sent)",
          counts(pg) == ["1"] and not frame_rows(pg), str(counts(pg)))

    # --- geometry at both widths the design claims ---------------------
    pg.set_viewport_size({"width": 1280, "height": 800})
    time.sleep(0.3)
    sw = pg.evaluate("() => document.documentElement.scrollWidth")
    edge = pg.evaluate("""() => document.querySelector('[data-metric="vision"]')
                       ?.getBoundingClientRect().right || -1""")
    check("desktop 1280: no horizontal overflow, row inside",
          sw <= 1280 and 0 < edge <= 1280, f"scrollWidth={sw} right={edge}")

    pg.set_viewport_size({"width": 375, "height": 720})
    time.sleep(0.3)
    sw375 = pg.evaluate("() => document.documentElement.scrollWidth")
    check("mobile 375: overflow delta <= 1px", sw375 - 375 <= 1,
          f"scrollWidth={sw375}")
    # The lost-frame row is the row this fix introduces, so its pixels
    # belong to the gate: an earlier run asserted it in the DOM only, and
    # the capture showed the transcript above it. Expected: the row is
    # scrolled clear of the fixed composer and fully inside a 375-wide
    # viewport (1px tolerance, as above). Measuring only "rect inside the
    # viewport" passed while the composer covered the row at bottom 720,
    # so occlusion is asserted against the composer's own edge.
    box = pg.evaluate(
        """() => { const b = [...document.querySelectorAll(
             '.chat__inner .bubble')].find(n => n.innerText.includes(
             'could not be read'));
           if (!b) return null;
           b.scrollIntoView({block: 'center'});
           const r = b.getBoundingClientRect();
           const c = document.querySelector('.composer');
           const cr = c ? c.getBoundingClientRect() : null;
           return {left: Math.round(r.left), right: Math.round(r.right),
                   top: Math.round(r.top), bottom: Math.round(r.bottom),
                   composerTop: cr ? Math.round(cr.top) : 9999};
        }""")
    check("mobile 375: lost-frame row visible and clear of the composer",
          bool(box) and box["left"] >= 0 and box["right"] <= 376
          and box["top"] >= 0 and box["bottom"] <= box["composerTop"],
          str(box))
    time.sleep(0.3)
    pg.screenshot(path="/tmp/tb77_frame_mobile.png")
    # Exercise the common live/replay ingest route with a duplicate delivery,
    # two different click actions and a cancelled exchange.
    result = pg.evaluate("""() => {
      const root = document.querySelector('.chat__inner');
      const insert = node => root.appendChild(node);
      exReset();
      for (const id of ['a', 'a', 'b']) {
        ingestRun({type:'status', seq:id, payload:{kind:'activity', text:'desktop.click → frame',
          visual_action:id}}, insert, {live:true});
      }
      exSettle('cancelled');
      const group = exGroup.det;
      const legacy = renderEvent({type:'status', payload:{
        text:'desktop frame attached to this request (desktop.click: desktop-1.png)'}});
      return [group.querySelector('[data-metric=vision]').textContent,
              group.querySelectorAll('.bubble--system').length, group.dataset.actState,
              legacy === null, group.getBoundingClientRect().right <= innerWidth];
    }""")
    check("duplicate event, stopped exchange and legacy notice", result == ["2", 2, "cancelled", True, True],
          str(result))


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb77pix-"))
    srv = None
    fake = novnc = None
    try:
        fake = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), FakeLLM)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        novnc = ThreadingHTTPServer(("127.0.0.1", NOVNC_PORT), OkHandler)
        threading.Thread(target=novnc.serve_forever, daemon=True).start()
        srv = boot_server(tmp)
        s = register("frame77@x.io")
        (tmp / "fix" / "frame.png").write_bytes(PNG)
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(bypass_csp=True)
            try:
                run_ui(pg, s, tmp)
            finally:
                b.close()
    finally:
        if srv:
            srv.terminate()
            try:
                srv.wait(timeout=5)
            except subprocess.TimeoutExpired:
                srv.kill()
        if fake:
            fake.shutdown()
        if novnc:
            novnc.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
