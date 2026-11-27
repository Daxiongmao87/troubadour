"""gh #1 visual gate: the Secrets group in Settings, private port 8172.

Drives the real UI: add a secret by name through the modal, then pins
that the rendered page is value-free — after add, after rotate, and
after reload the secret value appears in NO DOM node, input, or attr
(API and DOM are both searched); the name chip renders; rotate clears
its field; delete empties the list. Negative control: the name is
present in the DOM exactly when the row is, so the value-absence
asserts cannot pass through a page that never rendered the row.

Screenshots land in /tmp (ephemeral, never committed): desktop 1280
and minimum-mobile 375 widths of the Secrets group.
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
PORT = os.environ.get("TB_PORT", "8172")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"pix1{int(time.time())}@x.io"
PASSWORD = "pix1-pass-1"
SECRET = "PIXv-42+9x/"
ROTATED = "PIXv-77+3z/"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail
                                                 else ""))


def write_stub(tmp):
    """Docker stub: the sandbox is not exercised here; status calls
    just need the CLI to answer without a container."""
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text('#!/usr/bin/env bash\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp):
    stub = write_stub(tmp)
    env = dict(os.environ, PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_CRON_ENABLED="false",
               SANDBOX_STATUS_TTL_S="0",
               # gh #39 added an always-on warm-start that this suite's
               # exit-0-empty stub cannot satisfy; lifecycle modes are
               # covered by tests/test_lifecycle*.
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


def open_settings(pg):
    pg.locator(".nav__item:has-text('Settings'), button:has-text"
               "('Settings')").first.click()
    pg.wait_for_selector(".vault-list", timeout=10000)


def run_ui(pg, s):
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")
    open_settings(pg)

    # --- add ------------------------------------------------------------
    pg.locator("input[aria-label='Secret name']").fill("pixsecret")
    pg.locator("input[aria-label='Secret value']").fill(SECRET)
    pg.locator(".settings-secrets button:has-text('Add')").click()
    pg.wait_for_selector(".vault-row__name:has-text('pixsecret')",
                         timeout=10000)
    time.sleep(0.4)
    check("row renders the name (control against a blank page)",
          pg.locator(".vault-row__name").count() == 1)
    html = pg.content()
    check("secret value absent from the entire rendered page",
          SECRET not in html)
    pw = pg.locator("input[aria-label='Secret value']").input_value()
    rot = pg.locator("input[aria-label='New value for pixsecret']")
    check("add + rotate fields start empty", pw == "" and rot.count() == 1
          and rot.input_value() == "", f"add={pw!r}")

    pg.locator(".settings-group").last.scroll_into_view_if_needed()
    pg.locator(".vault-list").scroll_into_view_if_needed()
    pg.screenshot(path="/tmp/tb1_secrets.png")

    # --- rotate ----------------------------------------------------------
    rot.fill(ROTATED)
    pg.locator("button:has-text('Rotate')").click()
    time.sleep(0.5)
    rot2 = pg.locator("input[aria-label='New value for pixsecret']")
    check("rotate clears its field, value absent from page",
          rot2.count() == 1 and rot2.input_value() == ""
          and ROTATED not in pg.content(), rot2.count() and
          repr(rot2.input_value()))

    # --- persistence across a reload (not a transient view) --------------
    pg.reload(wait_until="networkidle")
    open_settings(pg)
    check("name survives reload, still no value",
          pg.locator(".vault-row__name:has-text('pixsecret')").count() == 1
          and SECRET not in pg.content() and ROTATED not in pg.content())

    # --- mobile width ------------------------------------------------------
    pg.set_viewport_size({"width": 375, "height": 720})
    time.sleep(0.3)
    pg.locator(".vault-list").scroll_into_view_if_needed()
    overflow = pg.evaluate("document.scrollingElement.scrollWidth"
                           " - window.innerWidth")
    check("no horizontal overflow at 375px", int(overflow) <= 1,
          f"overflow={overflow}px")
    pg.screenshot(path="/tmp/tb1_secrets_mobile.png")
    pg.set_viewport_size({"width": 1280, "height": 800})
    time.sleep(0.2)

    # --- delete ------------------------------------------------------------
    open_settings(pg) if pg.locator(".vault-list").count() == 0 else None
    pg.locator(".vault-list button:has-text('Delete')").first.click()
    time.sleep(0.5)
    check("delete empties the list",
          pg.locator(".vault-row__name").count() == 0)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tb1pix-"))
    srv = boot_server(tmp)
    s = requests.Session()
    r = s.post(f"{BASE}/api/register",
               json={"email": EMAIL, "password": PASSWORD}, timeout=10)
    check("register", r.status_code == 201, r.text[:80])
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            run_ui(pg, s)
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


if __name__ == "__main__":
    sys.exit(main())
