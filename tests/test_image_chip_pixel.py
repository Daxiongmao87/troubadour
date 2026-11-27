"""gh #76 visual gate: a picture the agent can no longer see says so.

The server half (agentcore/fold.py) marks the model's copy of a turn
whose picture fell out of the send window; nothing told the human, so
the preview in the transcript looked identical whether or not the
pixels were on the wire. The client now mirrors the window it is
given by GET /api/settings (`image_turns`) and marks the stale strip.
Driven through the real composer: paperclip -> hidden input -> send.

Expected values, declared before measuring (window is the shipped
default, 2):
  after send 1   zero stale strips: the only picture turn rides
  after send 2   still zero: both picture rides are inside the window
  after send 3   exactly one stale strip -- the OLDEST user bubble:
                 class b__attach--stale, img computed opacity 0.45,
                 note text exactly
                 "sent 2 turns ago · image not in this request"
                 the newest two strips: no class, no note, opacity 1
  reload         the same single stale strip repaints from persisted
                 state; nothing flickers fresh
  desktop 1280   the note is inside its bubble and the viewport
  mobile 375     horizontal overflow delta <= 1px and the note fully
                 inside the viewport

Negative controls: every stale count compares against the measured
total of .b__attach strips (3), so an empty transcript can never pass
"zero unexpected stale"; opacities are measured numbers, so a missing
class cannot read as dimmed.

Screenshots land in /tmp (ephemeral, never committed).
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

PORT = os.environ.get("TB_PORT", "8946")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8947"))
NOVNC_PORT = int(os.environ.get("TB_NOVNC_PORT", "8948"))
EMAIL = f"chip76{int(time.time())}@x.io"
PASSWORD = "chip76-pass-1"
SHOT_DESK = "/tmp/tb76_chips_desktop.png"
SHOT_MOBILE = "/tmp/tb76_chips_mobile.png"
EXP_WINDOW = 2
EXP_NOTE = "sent 2 turns ago · image not in this request"
EXP_DIM = "0.45"
EXP_FULL = "1"
RESULTS: list[tuple[str, bool, str]] = []
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00"
       b"\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc"
       b"\x00\x01\x00\x01\x05\x18\x0b\x80\x00\x00\x00\x00IEND\xaeB`\x82")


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
    def do_POST(self):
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


def register() -> requests.Session:
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    assert r.status_code == 201, r.text[:120]
    return s


def state_probe(pg):
    """(strips, stale, opacities, notes) for this chat's attach strips."""
    return pg.evaluate("""() => {
      const strips = [...document.querySelectorAll('.bubble--user .b__attach')];
      return {
        strips: strips.length,
        stale: strips.filter(s => s.classList.contains('b__attach--stale'))
                     .length,
        opac: strips.map(s => { const i = s.querySelector('img');
          return i ? getComputedStyle(i).opacity : 'none'; }),
        notes: [...document.querySelectorAll('.b__attach__note')]
                 .map(n => n.textContent.trim()),
      };
    }""")


def send_with_png(pg, tmp: Path, text: str) -> None:
    path = tmp / f"{text.replace(' ', '_')}.png"
    path.write_bytes(PNG)
    pg.locator(".composer input[type=file]").set_input_files(str(path))
    pg.wait_for_selector(".attach-chip img, .attach-chip", timeout=8000)
    pg.locator(".composer__ta").fill(text)
    before = pg.locator(".bubble--user").count()
    pg.locator(".composer__send").click()
    pg.wait_for_function(
        "n => document.querySelectorAll('.bubble--user').length > n",
        arg=before, timeout=15000)
    pg.wait_for_function(
        "n => document.querySelectorAll('.bubble--user .b__attach img')"
        ".length >= n", arg=before + 1, timeout=15000)


def run_ui(pg, s, tmp: Path):
    # contract: the published window is the shipped default
    got = s.get(f"{BASE}/api/settings", timeout=10).json().get("image_turns")
    check("settings publish the picture window as 2", got == EXP_WINDOW,
          f"image_turns={got!r}")

    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")
    pg.locator("button:has-text('New chat')").first.click()
    pg.wait_for_selector(".composer__ta", timeout=10000)

    # -- window floor: one and two picture turns are both inside it ------
    send_with_png(pg, tmp, "first picture")
    st = state_probe(pg)
    check("after send 1: one strip, none stale",
          st["strips"] == 1 and st["stale"] == 0
          and st["opac"] == [EXP_FULL], f"{st}")
    send_with_png(pg, tmp, "second picture")
    st = state_probe(pg)
    check("after send 2: two strips, none stale",
          st["strips"] == 2 and st["stale"] == 0
          and st["opac"] == [EXP_FULL, EXP_FULL], f"{st}")

    # -- the transition: the third picture pushes the first out ----------
    send_with_png(pg, tmp, "third picture")
    st = state_probe(pg)
    check("after send 3: three strips, exactly one stale",
          st["strips"] == 3 and st["stale"] == 1, f"{st}")
    check("the stale strip is dimmed, the others are not",
          st["opac"] == [EXP_DIM, EXP_FULL, EXP_FULL], f"opac={st['opac']}")
    check("the note names the distance in the agreed words",
          st["notes"] == [EXP_NOTE], f"notes={st['notes']}")
    first = pg.locator(".bubble--user").first
    check("the stale mark sits on the OLDEST user bubble",
          first.locator(".b__attach--stale").count() == 1
          and pg.locator(".bubble--user").nth(1)
              .locator(".b__attach--stale").count() == 0)

    # -- reload: persisted state repaints identically ---------------------
    # Reload boots to the anchored assistant chat (the probe showed the
    # page landing on chat 1 while the driven chat was 2); the reopen
    # goes through the sidebar row, the way a human reopens a chat.
    title = pg.evaluate(
        "() => (state.chats.find(c => c.id === state.chatId) || {}).title")
    pg.reload(wait_until="networkidle")
    pg.locator(".sidebar__list .thread").filter(
        has_text=title or "New chat").first.click()
    pg.wait_for_function(
        "() => document.querySelectorAll('.bubble--user .b__attach img')"
        ".length >= 3", timeout=15000)
    st = state_probe(pg)
    check("reload keeps the same single stale strip",
          st["strips"] == 3 and st["stale"] == 1 and st["notes"] == [EXP_NOTE],
          f"{st}")

    # -- desktop 1280 ------------------------------------------------------
    pg.set_viewport_size({"width": 1280, "height": 900})
    pg.wait_for_timeout(250)
    fit = pg.evaluate("""() => {
      const n = document.querySelector('.b__attach__note');
      const b = n && n.closest('.bubble--user');
      if (!n || !b) return null;
      const rn = n.getBoundingClientRect(), rb = b.getBoundingClientRect();
      return { inside: rn.right <= rb.right + 1 && rn.left >= rb.left - 1,
               visible: rn.right <= innerWidth && rn.bottom <= innerHeight,
               text: n.textContent.trim(), w: Math.round(rn.width) };
    }""")
    check("desktop 1280: note inside its bubble and viewport",
          bool(fit) and fit["inside"] and fit["visible"]
          and fit["text"] == EXP_NOTE, f"{fit}")
    pg.screenshot(path=SHOT_DESK)

    # -- mobile 375 ---------------------------------------------------------
    pg.set_viewport_size({"width": 375, "height": 780})
    pg.wait_for_timeout(250)
    ov = pg.evaluate("""() => document.documentElement.scrollWidth
                                   - innerWidth""")
    m = pg.evaluate("""() => {
      const n = document.querySelector('.b__attach__note');
      if (!n) return null;
      const r = n.getBoundingClientRect();
      return { inside: r.left >= 0 && r.right <= innerWidth,
               w: Math.round(r.width) };
    }""")
    check("mobile 375: no horizontal overflow", abs(ov) <= 1, f"delta={ov}")
    check("mobile 375: note fully inside the viewport",
          bool(m) and m["inside"], f"{m}")
    pg.screenshot(path=SHOT_MOBILE)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb76chip"))
    srv = boot_server(tmp)
    try:
        s = register()
        with sync_playwright() as p:
            b = p.chromium.launch()
            pg = b.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            try:
                run_ui(pg, s, tmp)
            except Exception as exc:            # guard: never die silent
                check("run_ui (exception)", False, repr(exc)[:200])
            b.close()
    finally:
        srv.terminate()
        try:
            srv.wait(5)
        except subprocess.TimeoutExpired:
            srv.kill()
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
