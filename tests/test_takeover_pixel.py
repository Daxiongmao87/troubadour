"""gh #59 visual gate: the desktop-control state is readable from any
view, private port 8186.

Taking control used to leave one transient toast and a sentence inside
the desktop drawer, which is display:none until opened; the loudest
remaining trace of "the human holds the mouse" was the status row the
agent wrote into the transcript. This test drives the real page and
pins the new surfaces against WRITTEN expected values rather than
"something rendered".

Expected values, declared before measuring:
  free, live       header chip absent; pane button "Take control",
                   aria-pressed=false, not disabled, ghost background
  taken            header chip visible with the exact text
                   "You have control"; pane button "You have control",
                   aria-pressed=true, class is-on, background exactly
                   rgb(168, 90, 0) (--warn)
  with the drawer    the header chip still paints: .pane has no .open
  closed
  pressed toggle   with the drawer open the button carries the taken
                   label whole -- no clipped label, inside the viewport
  another client     a takeover taken over the API, with the page idle,
                     paints without a reload inside the poll window
  hand back          clicking the button returns every surface to the
                     free state and the server flag to off
  desktop 1280       chip visible, text exactly "You have control",
                     right edge <= 1280, no overflow
  mobile 375         horizontal overflow delta <= 1px, the chip fully
                     inside the viewport, and the label is the short
                     "Your control" at <=100px: the 118px long label
                     squeezed the tab strip to one letter

Screenshots land in /tmp (ephemeral, never committed).
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = os.environ.get("TB_PORT", "8186")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"take59{int(time.time())}@x.io"
PASSWORD = "take59-pass-1"
POLL_WAIT_S = 14          # APPROVAL_POLL_MS is 8000; one cycle plus slack
EXP_TAKEN = "You have control"
EXP_TAKEN_SHORT = "Your control"
EXP_FREE = "Take control"
EXP_WARN_RGB = "rgb(168, 90, 0)"  # --warn (tokens.css, light)
EXP_MOBILE_CHIP_W = 100    # the long label measured 118px and squeezed
                          # the tab strip to one letter at 375px
RESULTS = []

PROBE = """
() => {
  const chip = document.querySelector('.header__takeover');
  const btn = document.querySelector('.pane__takeover');
  const pane = document.querySelector('.pane');
  const rect = (e) => {
    const r = e.getBoundingClientRect();
    return {left: Math.round(r.left), right: Math.round(r.right),
            top: Math.round(r.top), width: Math.round(r.width),
            height: Math.round(r.height)};
  };
  // Visibility is measured off the render, never off the intent: the
  // hidden attribute is a UA-level display:none and any author display
  // rule (.chip { display: inline-block }) beats it. The first run of
  // this suite caught exactly that -- the chip stayed painted while
  // chip.hidden said otherwise.
  const shown = (e) => {
    if (!e) return false;
    const cs = getComputedStyle(e);
    return cs.display !== 'none' && cs.visibility !== 'hidden'
           && e.getClientRects().length > 0;
  };
  const visText = (chip) => {
    const kids = [...chip.children].filter(shown);
    return (kids.length ? kids : [chip])
        .map((k) => k.textContent.trim()).join(' ').trim();
  };
  const cs = btn ? getComputedStyle(btn) : null;
  return {
    chipExists: !!chip,
    chipShown: shown(chip),
    chipText: chip ? visText(chip) : null,
    chipRect: shown(chip) ? rect(chip) : null,
    btnText: btn ? btn.textContent.trim() : null,
    btnPressed: btn ? btn.getAttribute('aria-pressed') : null,
    btnIsOn: btn ? btn.classList.contains('is-on') : null,
    btnDisabled: btn ? btn.disabled : null,
    btnBg: cs ? cs.backgroundColor : null,
    btnColor: cs ? cs.color : null,
    paneOpen: !!pane && pane.classList.contains('open'),
    overflow: document.scrollingElement.scrollWidth - window.innerWidth,
  };
}
"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail
                                                 else ""))


def write_stub(tmp):
    """Docker stand-in that answers the one call the status read makes
    (docker inspect -f {{.State.Status}} <name>) with `running`, so the
    pane reports live and the takeover button is enabled."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text('#!/usr/bin/env bash\n'
                    'if [ "$1" = "inspect" ]; then echo running; fi\n'
                    'exit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp):
    write_stub(tmp)
    env = dict(os.environ, PATH=f"{tmp}/bin:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               SANDBOX_STATUS_TTL_S="0",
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


def login(pg, s):
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")


def takeover(on):
    return s.post(f"{BASE}/api/sandbox/takeover", json={"on": on},
                  timeout=10).json()["takeover"]


def wait_probe(pg, want, timeout_s=POLL_WAIT_S):
    """Poll the DOM until `want(p)` holds, and report the last read."""
    deadline = time.time() + timeout_s
    p = pg.evaluate(PROBE)
    while time.time() < deadline and not want(p):
        time.sleep(0.4)
        p = pg.evaluate(PROBE)
    return p


def taken(p):
    return p["chipShown"] and p["btnPressed"] == "true"


def free(p):
    return not p["chipShown"] and p["btnPressed"] == "false"


def run_ui(pg):
    login(pg, s)
    # --- the free state, drawer closed ---------------------------------
    p = pg.evaluate(PROBE)
    check("1a live desktop leaves the takeover button usable",
          p["btnText"] == EXP_FREE and p["btnDisabled"] is False,
          json.dumps({k: p[k] for k in ("btnText", "btnDisabled")}))
    check("1b nothing claims control while the agent has it",
          p["chipExists"] and not p["chipShown"]
          and p["btnPressed"] == "false" and not p["btnIsOn"],
          json.dumps({k: p[k] for k in
                      ("chipExists", "chipShown", "btnPressed")}))
    check("1c the free button is the ghost default",
          p["btnBg"] != EXP_WARN_RGB, f"bg={p['btnBg']}")
    pg.locator(".header").screenshot(path="/tmp/tb59_header_free.png")
    pg.screenshot(path="/tmp/tb59_free_desktop.png")

    # --- taken by another client, page idle: the poll must catch it ----
    check("2a the API accepts the takeover", takeover(True) is True)
    p = wait_probe(pg, taken)
    check("2b a control taken elsewhere paints without a reload",
          taken(p), json.dumps({k: p[k] for k in
                                ("chipShown", "chipText", "btnPressed")}))
    check("2c the header chip says it in the exact words",
          p["chipShown"] and p["chipText"] == EXP_TAKEN,
          f"text={p['chipText']!r}")
    check("2d the chip paints with the desktop drawer closed",
          not p["paneOpen"] and p["chipShown"],
          f"paneOpen={p['paneOpen']} chip={p['chipShown']}")
    check("2e the drawer button becomes a pressed toggle",
          p["btnText"] == EXP_TAKEN and p["btnPressed"] == "true"
          and p["btnIsOn"],
          json.dumps({k: p[k] for k in
                      ("btnText", "btnPressed", "btnIsOn")}))
    check("2f the taken state is filled --warn, not the ghost default",
          p["btnBg"] == EXP_WARN_RGB, f"bg={p['btnBg']}")
    pg.locator(".header").screenshot(path="/tmp/tb59_header_taken.png")
    pg.screenshot(path="/tmp/tb59_taken_desktop.png")

    # --- hand back through the button itself ---------------------------
    pg.locator(".header__toggle").click()
    pg.wait_for_selector(".pane.open", timeout=8000)
    # The pressed toggle only exists in this view: capture it while the
    # drawer is open and the flag is still taken.
    pg.screenshot(path="/tmp/tb59_taken_pane.png")
    geo = pg.evaluate("""() => {
      const b = document.querySelector('.pane__takeover');
      const r = b.getBoundingClientRect();
      return {text: b.textContent.trim(), w: Math.round(r.width),
              h: Math.round(r.height),
              clipped: b.scrollWidth > b.clientWidth + 1,
              inside: r.left >= 0 && r.right <= window.innerWidth};
    }""")
    check("2g the pressed toggle renders whole, not a clipped label",
          geo["text"] == EXP_TAKEN and not geo["clipped"]
          and geo["inside"] and geo["h"] > 0, json.dumps(geo))
    pg.locator(".pane__takeover").click()
    pg.wait_for_selector(".toast:has-text('hand back sent')", timeout=8000)
    p = wait_probe(pg, free)
    check("3a handing back clears every surface",
          free(p) and not p["btnIsOn"],
          json.dumps({k: p[k] for k in
                      ("chipShown", "btnText", "btnPressed", "btnIsOn")}))
    check("3b the server agrees the flag is off",
          s.get(f"{BASE}/api/sandbox", timeout=10).json()["takeover"]
          is False)
    # buttons ease their background over 120 ms (shell.css .btn), so the
    # computed colour is read after the transition has had time to finish
    pg.wait_for_timeout(300)
    p = wait_probe(pg, free)
    check("3c the free background returns",
          p["btnBg"] != EXP_WARN_RGB, f"bg={p['btnBg']}")

    # --- desktop geometry with the chip showing ------------------------
    takeover(True)
    p = wait_probe(pg, taken)
    pg.screenshot(path="/tmp/tb59_taken_desktop.png")
    r = p["chipRect"] or {}
    check("4 desktop 1280: chip inside the viewport, no overflow",
          p["chipShown"] and int(p["overflow"]) <= 1
          and r.get("left", -1) >= 0 and r.get("right", 9999) <= 1280
          and r.get("height", 0) > 0,
          f"overflow={p['overflow']} chip={json.dumps(r)}")

    # --- minimum mobile (the gh #47 gate) ------------------------------
    pg.set_viewport_size({"width": 375, "height": 720})
    takeover(True)
    wait_probe(pg, taken)
    time.sleep(0.4)
    p = pg.evaluate(PROBE)
    m = p["chipRect"] or {}
    check("5a no horizontal overflow at 375px with the chip shown",
          int(p["overflow"]) <= 1, f"overflow={p['overflow']}px")
    check("5b the chip stays inside the 375px viewport",
          p["chipShown"] and m.get("left", -1) >= 0
          and m.get("right", 9999) <= 375,
          f"chip={json.dumps(m)}")
    check("5c phone width paints the short label, not the 118px one",
          p["chipText"] == EXP_TAKEN_SHORT
          and m.get("width", 9999) <= EXP_MOBILE_CHIP_W,
          f"text={p['chipText']!r} width={m.get('width')}")
    pg.locator(".header").screenshot(path="/tmp/tb59_header_mobile.png")
    pg.screenshot(path="/tmp/tb59_taken_mobile.png")
    pg.set_viewport_size({"width": 1280, "height": 900})


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb59pix-"))
    srv = boot_server(tmp)
    global s
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    check("register", r.status_code == 201, r.text[:80])
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            run_ui(pg)
            browser.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


s = None


if __name__ == "__main__":
    sys.exit(main())
