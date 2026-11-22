"""gh #60 visual gate: what a compaction leaves in the transcript.

A fold used to write a diagnostics sentence into the chat - token
estimates, char counts, the chars/token ratio, the summarizer's own
prompt-token count, the window's provenance - as a persisted `status`
row, which the page renders as a system bubble right in the reading
path. The row is now one sentence and the numbers live in the log
(pinned in tests/test_compaction_tokens.py); this gate measures the
rendered row.

Expected values, declared before measuring:
  the row's text     exactly "Compacted the earlier conversation to fit
                     the model's context." -- no digits, no "~", the
                     words "tokens" and "ratio" absent
  the shipped text   agentcore.loop._COMPACTED equals that sentence, so
                     re-wording the product fails here by name
  desktop 1280       the row occupies ONE line
  mobile 375         at most TWO lines, horizontal overflow delta <=1px,
                     the bubble's body fully inside the viewport
  measure control    a row carrying the old verbose sentence measures
                     MORE than one line under the same probe at 1280 and
                     at least four lines at 375, so the single-line
                     assertion cannot pass vacuously

Screenshots land in /tmp (ephemeral, never committed).
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PORT = os.environ.get("TB_PORT", "8185")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"cmp60{int(time.time())}@x.io"
PASSWORD = "cmp60-pass-1"
EXP_QUIET = ("Compacted the earlier conversation to fit the model's "
             "context.")
EXP_OLD = ("context compacted: ~62514 -> ~10558 tokens (~188792 -> "
           "~31885 chars, ratio 3.0); summarizer saw 1000 prompt "
           "tokens; turns older than the summarizer budget dropped")
RESULTS = []

PROBE = """
() => {
  // Line count must come from the text's own line boxes: the markdown
  // <p> inside the bubble carries margins, so a height/line-height
  // division over-counts (it read the one-line row as two).
  const lineBoxes = (node) => {
    const r = document.createRange();
    r.selectNodeContents(node);
    const tops = [];
    for (const rc of r.getClientRects()) {
      if (rc.width === 0 || rc.height === 0) continue;
      if (!tops.some((y) => Math.abs(y - rc.top) < 2)) tops.push(rc.top);
    }
    return tops.length;
  };
  const inner = document.querySelector('.chat__inner');
  const rows = [...inner.querySelectorAll('.bubble--system .b__body')]
      .map((b) => {
        const r = b.getBoundingClientRect();
        return {text: b.textContent.trim(),
                lines: lineBoxes(b),
                left: Math.round(r.left), right: Math.round(r.right),
                height: Math.round(r.height)};
      });
  return {rows,
          overflow: document.scrollingElement.scrollWidth
                    - window.innerWidth,
          vw: window.innerWidth};
}
"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail
                                                 else ""))


def boot_server(tmp):
    env = dict(os.environ, TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_SANDBOX_MODE="elastic")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    for _ in range(80):
        try:
            if requests.get(f"{BASE}/", timeout=1).status_code < 500:
                return srv
        except requests.ConnectionError:
            time.sleep(0.25)
    raise RuntimeError("server did not boot")


def seed_chat():
    """Write the transcript rows a real turn would have left: a human
    turn, the fold's row, the old verbose row as the measure control,
    and the reply. The fold itself is pinned in
    tests/test_compaction_tokens.py; this gate is about the row."""
    from server.db import Store
    store = Store(str(_TMP / "d.db"))
    uid = store.get_user_by_email(EMAIL)["id"]
    cid = store.chats_list(uid)[0]["id"]
    store.events_append(cid, "user_message", {"text": "summarise my notes"})
    store.events_append(cid, "status", {"text": EXP_QUIET})
    store.events_append(cid, "status", {"text": EXP_OLD})
    store.events_append(cid, "assistant_message",
                        {"text": "Here is the short version."})
    return cid


def run_ui(pg, s):
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")
    pg.wait_for_selector(".bubble--agent", timeout=15000)

    d = pg.evaluate(PROBE)
    quiet = [r for r in d["rows"] if r["text"] == EXP_QUIET]
    old = [r for r in d["rows"] if r["text"] == EXP_OLD]
    check("1 the fold's row renders as one system bubble",
          len(quiet) == 1 and len(d["rows"]) == 2,
          f"rows={len(d['rows'])} quiet={len(quiet)}")
    q = quiet[0] if quiet else {}
    check("2 the row carries no numbers and no diagnostics words",
          not any(ch.isdigit() for ch in q.get("text", ""))
          and "~" not in q.get("text", "")
          and "tokens" not in q.get("text", "")
          and "ratio" not in q.get("text", ""),
          f"text={q.get('text')!r}")
    check("3 the measure control wraps (the probe is not vacuous)",
          len(old) == 1 and old[0]["lines"] > 1,
          f"lines={old[0].get('lines') if old else None}")
    check("4 desktop 1280: the quiet row is one line",
          q.get("lines") == 1, f"lines={q.get('lines')} "
          f"height={q.get('height')}")
    pg.screenshot(path="/tmp/tb60_compaction_desktop.png")

    pg.set_viewport_size({"width": 375, "height": 720})
    time.sleep(0.4)
    m = pg.evaluate(PROBE)
    mq = next((r for r in m["rows"] if r["text"] == EXP_QUIET), {})
    check("5a no horizontal overflow at 375px",
          int(m["overflow"]) <= 1, f"overflow={m['overflow']}px")
    check("5b the quiet row stays inside the viewport in <=2 lines",
          mq.get("left", -1) >= 0 and mq.get("right", 9999) <= 375
          and 0 < mq.get("lines", 99) <= 2,
          f"lines={mq.get('lines')} left={mq.get('left')} "
          f"right={mq.get('right')}")
    pg.screenshot(path="/tmp/tb60_compaction_mobile.png")
    mo = next((r for r in m["rows"] if r["text"] == EXP_OLD), {})
    check("5c the control row is measurably worse at 375 too",
          mo.get("lines", 0) >= 4, f"control_lines={mo.get('lines')}")
    pg.set_viewport_size({"width": 1280, "height": 900})


_TMP = None


def main() -> int:
    global _TMP
    from agentcore.loop import _COMPACTED
    _TMP = Path(tempfile.mkdtemp(prefix="tb60pix-"))
    check("0 the shipped sentence matches the written expectation",
          _COMPACTED == EXP_QUIET, f"shipped={_COMPACTED!r}")
    srv = boot_server(_TMP)
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    check("register", r.status_code == 201, r.text[:80])
    seed_chat()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(viewport={"width": 1280, "height": 900})
            run_ui(pg, s)
            browser.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        import shutil
        shutil.rmtree(_TMP, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
