"""gh #58 visual gate: the Context window field in Settings, private
port 8187.

The #49 compaction budget was invisible for the same reason this
issue's fix had to include a UI: seven settings had controls and
compact_chars had none. This test drives the real page and pins the
field against WRITTEN expected values (label text, control type,
placeholder wording, hint wording, order in the group, persisted
value) rather than "something rendered", then looks at the desktop
(1280) and minimum-mobile (375) renders it produced.

Expected values, declared before measuring:
  label            "Context window"
  control          <input type=number>, blank when the account is auto
  placeholder      "auto - not detected" with nothing discovered;
                   "auto - detected 262144 tokens" after a discovery
  hint             "blank = auto-detect from the endpoint" with no
                   samples; "... measured 3.21 chars/token on your
                   traffic" once the calibration map has a number
  order            directly after Model, before Policy
  save             a typed 131072 round-trips through GET; blank
                   saves 0 (auto); a typed 0 is refused with a named
                   toast and saves nothing
  mobile 375px     horizontal overflow delta 0 (<=1px), field fully
                   inside the viewport (the gh #47 gate procedure)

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
PORT = os.environ.get("TB_PORT", "8187")
BASE = f"http://127.0.0.1:{PORT}"
EMAIL = f"ctx58{int(time.time())}@x.io"
PASSWORD = "ctx58-pass-1"
DETECT_N = 262144
RATIO = 3.214
EXP_LABEL = "Context window"
EXP_PLACEHOLDER_AUTO = "auto - not detected"
EXP_PLACEHOLDER_DET = f"auto - detected {DETECT_N} tokens"
EXP_HINT_AUTO = "blank = auto-detect from the endpoint"
EXP_HINT_RATIO = ("blank = auto-detect; measured 3.21 chars/token on "
                  "your traffic")
EXP_REJECT = "context window must be a positive whole number"
RESULTS = []

PROBE = """
(arg) => {
  const lab = [...document.querySelectorAll('.settings-group label')]
      .find(l => l.textContent.trim() === arg.label);
  if (!lab) return {found: false};
  const id = lab.htmlFor;
  const inp = document.getElementById(id);
  const field = inp.closest('.field');
  const hint = field.querySelector('.field__hint');
  const group = lab.closest('.settings-group');
  const inputs = [...group.querySelectorAll('.field label')]
      .map(l => l.textContent.trim());
  const r = inp.getBoundingClientRect();
  return {found: true, id,
          type: inp.getAttribute('type'),
          value: inp.value,
          placeholder: inp.placeholder,
          hint: hint ? hint.textContent.trim() : null,
          afterModel: inputs.indexOf(arg.label) === inputs.indexOf('Model') + 1,
          beforePolicy: inputs.indexOf('Policy') > inputs.indexOf(arg.label),
          left: r.left, right: r.right, top: r.top, height: r.height,
          visible: r.width > 0 && r.height > 0 && r.top >= 0};
}
"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail}]" if detail
                                                 else ""))


def write_stub(tmp):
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


def open_settings(pg):
    pg.locator(".nav__item:has-text('Settings'), button:has-text"
               "('Settings')").first.click()
    pg.wait_for_selector(f".settings-group label:has-text('{EXP_LABEL}')",
                         timeout=10000)


def run_ui(pg, s):
    pg.goto(BASE, wait_until="domcontentloaded")
    pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                s.cookies.get("tb_session"))
    pg.goto(BASE, wait_until="networkidle")
    open_settings(pg)

    # --- the untouched default: auto, not detected ---------------------
    f = pg.evaluate(PROBE, {"label": EXP_LABEL})
    check("1 field exists, blank, number-typed",
          f["found"] and f["type"] == "number" and f["value"] == "",
          json.dumps({k: f.get(k) for k in ("found", "type", "value")}))
    check("2 placeholder says not-detected",
          f["placeholder"] == EXP_PLACEHOLDER_AUTO,
          f"got={f['placeholder']!r}")
    check("3 hint says auto-detect with no ratio",
          f["hint"] == EXP_HINT_AUTO, f"got={f['hint']!r}")
    check("4 sits directly after Model, before Policy",
          f["afterModel"] and f["beforePolicy"],
          f"afterModel={f['afterModel']} beforePolicy={f['beforePolicy']}")

    # --- save a typed override and prove it persists -------------------
    pg.locator(f"#{f['id']}").fill("131072")
    pg.locator(".settings-group button:has-text('Save')").first.click()
    pg.wait_for_selector(".toast:has-text('saved')", timeout=8000)
    got = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("5 typed window saved to the account",
          got["context_window"] == 131072, f"api={got['context_window']}")
    pg.reload(wait_until="networkidle")
    open_settings(pg)
    f = pg.evaluate(PROBE, {"label": EXP_LABEL})
    check("6 the value survives a reload (not a transient view)",
          f["value"] == "131072", f"input={f['value']!r}")

    # --- blank means auto again ----------------------------------------
    pg.locator(f"#{f['id']}").fill("")
    pg.locator(".settings-group button:has-text('Save')").first.click()
    pg.wait_for_selector(".toast:has-text('saved')", timeout=8000)
    got = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("7 blank saves 0 (auto)", got["context_window"] == 0,
          f"api={got['context_window']}")
    pg.reload(wait_until="networkidle")
    open_settings(pg)
    f = pg.evaluate(PROBE, {"label": EXP_LABEL})
    check("8 blank re-renders the auto placeholder",
          f["value"] == "" and f["placeholder"] == EXP_PLACEHOLDER_AUTO)

    # --- a refused value names itself and saves nothing ----------------
    pg.locator(f"#{f['id']}").fill("0")
    pg.locator(".settings-group button:has-text('Save')").first.click()
    pg.wait_for_selector(f".toast--error:has-text('{EXP_REJECT}')",
                         timeout=8000)
    got = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("9 a typed 0 is refused by name and nothing is saved",
          got["context_window"] == 0, f"api={got['context_window']}")

    # --- what discovery and calibration would show ---------------------
    # The chain itself (GET /models -> context_window_detected) is
    # pinned in tests/test_settings_window.py; here the store is told
    # what it found so the placeholder text is what is under test.
    dbs = _store()
    uid = dbs.get_user_by_email(EMAIL)["id"]
    dbs.settings_set_window_detected(uid, DETECT_N)
    dbs.settings_record_ratio(uid, got["model"], RATIO)
    pg.reload(wait_until="networkidle")
    open_settings(pg)
    f = pg.evaluate(PROBE, {"label": EXP_LABEL})
    check("10 a discovered window shows in the placeholder",
          f["placeholder"] == EXP_PLACEHOLDER_DET,
          f"got={f['placeholder']!r}")
    check("11 the live measured ratio shows in the hint",
          f["hint"] == EXP_HINT_RATIO, f"got={f['hint']!r}")
    got = s.get(f"{BASE}/api/settings", timeout=10).json()
    check("12 the API exposes detected window and ratio, not the map",
          got["context_window_detected"] == DETECT_N
          and abs(got["token_ratio"] - RATIO) < 1e-6
          and isinstance(got["token_ratio"], float),
          f"det={got['context_window_detected']} r={got['token_ratio']}")

    # --- desktop screenshot of the group that carries the field --------
    pg.set_viewport_size({"width": 1280, "height": 900})
    time.sleep(0.3)
    pg.locator(f"#{f['id']}").scroll_into_view_if_needed()
    pg.screenshot(path="/tmp/tb58_ctx_desktop.png")
    wide = pg.evaluate(PROBE, {"label": EXP_LABEL})
    check("13 desktop render: field visible and inside the viewport",
          wide["visible"] and 0 <= wide["left"] and wide["right"] <= 1280,
          json.dumps({k: round(wide[k], 1) for k in
                      ("left", "right", "top", "height")}))

    # --- minimum mobile: the gh #47 gate (overflow delta 0) ------------
    pg.set_viewport_size({"width": 375, "height": 720})
    time.sleep(0.3)
    pg.locator(f"#{f['id']}").scroll_into_view_if_needed()
    overflow = pg.evaluate("document.scrollingElement.scrollWidth"
                           " - window.innerWidth")
    m = pg.evaluate(PROBE, {"label": EXP_LABEL})
    check("14 no horizontal overflow at 375px", int(overflow) <= 1,
          f"overflow={overflow}px")
    check("15 field fits the 375px viewport",
          m["visible"] and m["left"] >= 0 and m["right"] <= 375,
          json.dumps({k: round(m[k], 1) for k in ("left", "right")}))
    pg.screenshot(path="/tmp/tb58_ctx_mobile.png")
    pg.set_viewport_size({"width": 1280, "height": 900})


def _store():
    sys.path.insert(0, str(ROOT))
    from server.db import Store
    return Store(str(_TMP / "d.db"))


_TMP = None


def main() -> int:
    global _TMP
    _TMP = Path(tempfile.mkdtemp(prefix="tb58pix-"))
    srv = boot_server(_TMP)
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
        shutil.rmtree(_TMP, ignore_errors=True)
    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
