"""gh #39 visual gate: sandbox chip + Settings › Agent, private port 8944.

Drives the real UI against a private server (always-on mode, docker PATH
stub logging argv; no real containers) and pins:
- the pane has NO sandbox Start button and its Stop is "Stop task";
- the chip renders only the gh #39 vocabulary - live, paused by you,
  failed (+ Retry), connecting - and the words "missing" / "stopped"
  never appear in the chip DOM in any state reached;
- Settings renders an Agent group with a Paused checkbox bound to
  settings.paused (round-trips through a reload) and a destructive
  subsection with Restart / Reset / Delete; the Reset confirm names the
  data loss and Cancel sends nothing (stub log shows no docker rm);
- no horizontal overflow at 375 px.
Negative control: the failed state is forced by the stub (docker run
fails), so the Retry assert cannot pass on a page that never renders it.

Screenshots land in /tmp (ephemeral, never committed) at 1280 and 375.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = os.environ.get("TB_PORT", "8944")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"pix39{int(time.time())}@x.io"
PASSWORD = "pix39-pass-1"
RESULTS = []
BAD_WORDS = ("missing", "stopped")


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail
                                                 else ""))


def write_stub(tmp):
    """Docker stub: logs argv; inspect->running unless $STUB_FLAG exists,
    in which case inspect and run fail (sandbox missing + create fails)."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text(
        '#!/usr/bin/env bash\n'
        'echo "$*" >> "$STUB_LOG"\n'
        'if [ -e "$STUB_FLAG" ]; then\n'
        '  case "$1" in inspect|run) exit 1 ;; esac\n'
        'fi\n'
        'case "$1" in inspect) echo running ;; esac\n'
        'exit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp):
    stub = write_stub(tmp)
    env = dict(os.environ, PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_LOG=str(tmp / "docker.log"),
               STUB_FLAG=str(tmp / "broken"),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="always-on",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_CRON_ENABLED="false",
               SANDBOX_STATUS_TTL_S="0")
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


def open_settings(pg):
    pg.locator(".nav__item:has-text('Settings'), button:has-text"
               "('Settings')").first.click()
    pg.wait_for_selector("#set-paused", state="attached", timeout=10000)


def open_pane(pg):
    if not pg.evaluate("state.paneOpen"):
        pg.click(".header__toggle")
    pg.wait_for_selector(".pane__chip", timeout=10000)


def chip_state(pg, want, timeout=15000):
    try:
        pg.wait_for_selector(f".pane__chip[data-state='{want}']",
                             state="attached", timeout=timeout)
    except Exception:  # noqa: BLE001 - reported by the caller's check
        pass
    text = pg.locator(".pane__status").inner_text()
    return pg.locator(f".pane__chip[data-state='{want}']").count() == 1, text


def no_bad_words(name, text):
    low = text.lower()
    check(f"{name}: chip DOM has no missing/stopped",
          not any(w in low for w in BAD_WORDS), repr(text))


def shoot(pg, sel, path):
    pg.locator(sel).first.scroll_into_view_if_needed()
    pg.screenshot(path=path)


def run_ui(pg, s, tmp):
    log = tmp / "docker.log"
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")
    open_pane(pg)

    # --- pane controls --------------------------------------------------
    pane = pg.locator(".pane")
    check("pane: no sandbox Start button",
          pane.locator("button:text-is('Start')").count() == 0)
    check("pane: Stop is 'Stop task'",
          pane.locator("button:text-is('Stop task')").count() == 1
          and pane.locator("button:text-is('Stop')").count() == 0)
    check("pane: X close kept", pane.locator(".pane__close").count() == 1)

    # --- live ------------------------------------------------------------
    ok, text = chip_state(pg, "live")
    check("chip live renders", ok and "live" in text.lower(), repr(text))
    no_bad_words("live", text)
    pg.screenshot(path="/tmp/tb39_chip_live_1280.png")
    pg.set_viewport_size({"width": 375, "height": 800})
    time.sleep(0.4)
    ok, text = chip_state(pg, "live", 3000)
    check("chip live at 375", ok, repr(text))
    pg.screenshot(path="/tmp/tb39_chip_live_375.png")
    pg.set_viewport_size({"width": 1280, "height": 900})
    time.sleep(0.3)

    # --- Settings › Agent -------------------------------------------------
    open_settings(pg)
    agent = pg.locator(".settings-agent")
    check("settings: Agent group renders",
          agent.count() == 1
          and agent.locator("h3").inner_text().strip() == "Agent")
    cb = pg.locator("#set-paused")
    check("settings: Paused checkbox present, unchecked",
          cb.count() == 1 and cb.get_attribute("type") == "checkbox"
          and not cb.is_checked())
    danger = agent.locator(".settings-danger")
    labels = [b.inner_text().strip() for b in
              danger.locator("button").all()]
    check("settings: destructive subsection has restart/reset/delete",
          labels == ["Restart desktop", "Reset desktop", "Delete desktop"],
          str(labels))
    # Reset confirm names the data loss; Cancel sends nothing
    before = log.read_text() if log.exists() else ""
    danger.locator("button:text-is('Reset desktop')").click()
    pg.wait_for_selector(".modal__card", timeout=5000)
    title = pg.locator(".modal__card h3").inner_text()
    check("reset confirm names the data loss",
          "erases" in title.lower() and "files" in title.lower(), title)
    pg.locator(".modal__card button:text-is('Cancel')").click()
    time.sleep(0.6)
    after = log.read_text() if log.exists() else ""
    check("reset Cancel sends nothing (no docker rm)",
          "rm -f" not in after[len(before):], after[len(before):][-160:])
    danger.locator("button:text-is('Delete desktop')").click()
    pg.wait_for_selector(".modal__card", timeout=5000)
    dtitle = pg.locator(".modal__card h3").inner_text()
    check("delete confirm names the data loss",
          "erases" in dtitle.lower() and "files" in dtitle.lower(), dtitle)
    pg.locator(".modal__card button:text-is('Cancel')").click()
    shoot(pg, ".settings-agent", "/tmp/tb39_settings_agent_1280.png")

    # --- pause round-trip --------------------------------------------------
    cb.check()
    time.sleep(0.8)
    got = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("Paused toggle PUTs paused=true", got.get("paused") is True,
          str(got.get("paused")))
    pg.reload(wait_until="networkidle")
    open_settings(pg)
    check("Paused survives reload",
          pg.locator("#set-paused").is_checked())
    pg.set_viewport_size({"width": 375, "height": 800})
    time.sleep(0.4)
    overflow = pg.evaluate("document.scrollingElement.scrollWidth"
                           " - window.innerWidth")
    check("settings: no horizontal overflow at 375px", int(overflow) <= 1,
          f"overflow={overflow}px")
    shoot(pg, ".settings-agent", "/tmp/tb39_settings_agent_375.png")
    pg.set_viewport_size({"width": 1280, "height": 900})
    time.sleep(0.3)

    open_pane(pg)
    ok, text = chip_state(pg, "paused-by-you")
    check("chip paused-by-you renders",
          ok and "paused by you" in text.lower(), repr(text))
    no_bad_words("paused", text)
    pg.screenshot(path="/tmp/tb39_chip_paused_1280.png")

    # --- failed + Retry (stub forces create failure) -----------------------
    (tmp / "broken").write_text("1")
    open_settings(pg)
    pg.locator("#set-paused").uncheck()
    time.sleep(0.8)
    check("Paused off round-trips",
          s.get(f"{BASE}/api/settings", timeout=10).json().get("paused")
          is False)
    open_pane(pg)
    ok, text = chip_state(pg, "failed", 20000)
    check("chip failed renders with Retry",
          ok and pg.locator(".pane__retry").count() == 1, repr(text))
    no_bad_words("failed", text)
    pg.screenshot(path="/tmp/tb39_chip_failed_1280.png")
    pg.set_viewport_size({"width": 375, "height": 800})
    time.sleep(0.4)
    pg.screenshot(path="/tmp/tb39_chip_failed_375.png")
    overflow = pg.evaluate("document.scrollingElement.scrollWidth"
                           " - window.innerWidth")
    check("pane: no horizontal overflow at 375px", int(overflow) <= 1,
          f"overflow={overflow}px")
    pg.set_viewport_size({"width": 1280, "height": 900})

    # Retry recovers once the stub is healthy again (-> live)
    (tmp / "broken").unlink()
    pg.locator(".pane__retry").click()
    ok, text = chip_state(pg, "live", 20000)
    check("Retry -> restart -> chip live", ok, repr(text))
    no_bad_words("retry", text)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb39pix-"))
    srv = boot_server(tmp)
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    check("register", r.status_code == 201, r.text[:80])
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            run_ui(pg, s, tmp)
            browser.close()
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
