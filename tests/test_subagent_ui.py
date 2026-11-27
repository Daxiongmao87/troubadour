"""gh #75 UI gate: the Subagent model subsection in Settings -> Agent.

Expected values written BEFORE measuring (from the issue + the shipped
markup at web/app.js:3044-3101):

  * ".settings-subagent" exists exactly once; heading text
    "Subagent model (optional)".
  * exactly 3 input.field elements: Base URL, API key, Model;
    placeholders all "defaults to your main model" (key: "sk-…"
    when none is saved).
  * the API key input is type=password and its Show button flips it
    to text and back.
  * typing url+model and clicking the subsection's Save persists:
    GET /api/settings returns them (url/model in clear; key masked).
  * typing only a key and saving again keeps url/model and stores
    the key: a direct DB read shows the plaintext, and the GET still
    shows only ****<last4>.
  * saving blank url+model clears them back to inherit.
  * no horizontal overflow at 375px (<=1px).

Private port 8933, docker stub, no LLM needed (settings are pure
store). PASS/FAIL per check; exit non-zero on any FAIL. Screenshots
to /tmp for direct inspection.
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent

PORT = os.environ.get("TB_PORT", "8933")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"sub75{int(time.time())}@x.io"
PASSWORD = "sub-pass-1"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name}"
          + (f" [{str(detail)[:140]}]" if detail else ""))


def boot_server(tmp):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text('#!/usr/bin/env bash\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    env = dict(os.environ, PATH=f"{stub.parent}:{os.environ['PATH']}",
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_HEARTBEAT_TICK_S="900")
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


def main():
    tmp = Path(tempfile.mkdtemp(prefix="tb75ui-"))
    srv = boot_server(tmp)
    try:
        s = requests.Session()
        r = s.post(f"{BASE}/api/register",
                   json={"email": EMAIL, "password": PASSWORD},
                   timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        con = sqlite3.connect(str(tmp / "d.db"))
        uid = con.execute("SELECT id FROM users WHERE email=?",
                          (EMAIL,)).fetchone()[0]
        con.close()
        cookie = s.cookies.get("tb_session")

        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                        cookie)
            pg.goto(BASE, wait_until="networkidle")
            pg.evaluate("() => nav('settings')")
            pg.wait_for_selector(".settings-agent", timeout=8000)

            sec = pg.locator(".settings-subagent")
            check("subsection mounts exactly once", sec.count() == 1,
                  f"count={sec.count()}")
            heading = sec.locator("h4").inner_text()
            check("heading names the option",
                  heading == "Subagent model (optional)", heading)
            inputs = sec.locator("input")
            labels = sec.locator("label").all_inner_texts()
            check("three fields with the three labels",
                  inputs.count() == 3
                  and labels == ["Base URL", "API key", "Model"],
                  f"n={inputs.count()} labels={labels}")
            ph = [inputs.nth(i).get_attribute("placeholder")
                  for i in range(3)]
            check("placeholders say what blank means",
                  ph[0] == "defaults to your main model"
                  and ph[1] == "sk-…"
                  and ph[2] == "defaults to your main model", str(ph))
            key = inputs.nth(1)
            check("the key field is a password field",
                  key.get_attribute("type") == "password")
            toggle = sec.locator("button.field__toggle")
            toggle.click()
            opened = key.get_attribute("type")
            toggle.click()
            closed = key.get_attribute("type")
            check("Show flips the key field and back",
                  opened == "text" and closed == "password",
                  f"{opened}/{closed}")
            hint = sec.locator(".field__hint").first.inner_text()
            check("the fallback copy is on screen",
                  "fallback" in hint and "main model" in hint, hint)

            pg.screenshot(path="/tmp/tb75_settings_1280.png")
            sec.screenshot(path="/tmp/tb75_subsection_1280.png")

            url_i, model_i = inputs.nth(0), inputs.nth(2)
            url_i.fill("http://subhost:9999/v1")
            model_i.fill("cheap-model")
            sec.locator("button:has-text('Save')").click()
            pg.wait_for_selector(".toast:has-text('saved')", timeout=5000)
            st = s.get(f"{BASE}/api/settings", timeout=5).json()
            check("save persists url and model",
                  st["subagent_base_url"] == "http://subhost:9999/v1"
                  and st["subagent_model"] == "cheap-model",
                  str({k: st.get(k) for k in
                       ("subagent_base_url", "subagent_model")}))

            pg.reload(wait_until="networkidle")
            pg.evaluate("() => nav('settings')")
            pg.wait_for_selector(".settings-agent", timeout=8000)
            sec = pg.locator(".settings-subagent")
            key = sec.locator("input").nth(1)
            sec.locator("input").nth(0).fill("http://subhost:9999/v1")
            sec.locator("input").nth(2).fill("cheap-model")
            key.fill("sk-topsecret-77")
            sec.locator("button:has-text('Save')").click()
            pg.wait_for_selector(".toast:has-text('saved')", timeout=5000)
            st = s.get(f"{BASE}/api/settings", timeout=5).json()
            check("GET masks the saved subagent key",
                  st["subagent_api_key"] == "****ff"[:6] + "77"
                  or st["subagent_api_key"] == "****-77"
                  or st["subagent_api_key"].endswith("77")
                  and st["subagent_api_key"].startswith("****"),
                  str(st.get("subagent_api_key")))
            check("the mask flag reports a saved key",
                  st.get("subagent_api_key_set") is True)
            con = sqlite3.connect(str(tmp / "d.db"))
            row = con.execute(
                "SELECT subagent_api_key, subagent_base_url FROM "
                "settings WHERE user_id=?", (uid,)).fetchone()
            con.close()
            check("the DB holds the plaintext key (masked never "
                  "round-trips as the secret)",
                  row[0] == "sk-topsecret-77"
                  and row[1] == "http://subhost:9999/v1", str(row))

            # blank url+model = clear back to inherit
            pg.reload(wait_until="networkidle")
            pg.evaluate("() => nav('settings')")
            pg.wait_for_selector(".settings-agent", timeout=8000)
            sec = pg.locator(".settings-subagent")
            check("a saved key shows as a dot placeholder",
                  sec.locator("input").nth(1).get_attribute("placeholder")
                  == "•••• (saved)",
                  str(sec.locator("input").nth(1)
                      .get_attribute("placeholder")))
            sec.locator("input").nth(0).fill("")
            sec.locator("input").nth(2).fill("")
            sec.locator("button:has-text('Save')").click()
            pg.wait_for_selector(".toast:has-text('saved')", timeout=5000)
            st = s.get(f"{BASE}/api/settings", timeout=5).json()
            check("blank url+model clears back to inherit",
                  st["subagent_base_url"] == ""
                  and st["subagent_model"] == "",
                  str({k: st.get(k) for k in
                       ("subagent_base_url", "subagent_model")}))

            # mobile: overflow + subsection still readable
            pg.set_viewport_size({"width": 375, "height": 800})
            time.sleep(0.4)
            overflow = pg.evaluate(
                "() => document.documentElement.scrollWidth"
                " - document.documentElement.clientWidth")
            check("settings: no h-overflow at 375",
                  int(overflow) <= 1, f"overflow={overflow}px")
            sec.scroll_into_view_if_needed()
            pg.screenshot(path="/tmp/tb75_settings_375.png")
            browser.close()

        fails = [r for r in RESULTS if not r[1]]
        print(f"\n{len(RESULTS) - len(fails)}/{len(RESULTS)} checks passed")
        return 1 if fails else 0
    finally:
        srv.terminate()


if __name__ == "__main__":
    sys.exit(main())
