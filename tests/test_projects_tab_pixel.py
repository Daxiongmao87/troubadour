"""Projects-tab pixel suite for gh #72: renders at desktop and phone.

Mechanism: drawProjects (web/app.js) lists every project grouped in
PROJECT_ORDER; projectRow shows the title, the first report line
truncated at PROJECT_REPORT_MAX=160, check/budget meta lines, a
status chip, a Transcript button always, a Stop button only while
the status is in PROJECT_LIVE (queued/running/waiting/review), the
error line on failed/cancelled rows and, for a project in review, a
line saying why the worker handed it back. Mobile must not scroll
sideways and must keep the Stop target tappable.

Expected values (written before measuring):
  1280x800: heading "Projects"; four seeded rows grouped review
    -> running -> waiting -> failed; chips carry data-status and the
    review one reads "needs your agent" under a "Needs your agent" group with
    a line naming the stint cap; exactly three Stop buttons (none on
    failed); four Transcript buttons; the running row's meta reads
    exactly "Worker, stint 2: check 3 of 40, 1200 of 200000 chars"
    plus the line saying a worker limit never ends the project; the seeded 300-char report renders
    160 characters ending in the ellipsis; the failed row shows
    its error text; no horizontal overflow (scrollWidth <= 1280).
  375x667: scrollWidth <= 375; all four rows visible; chips not
    clipped; Stop buttons at least 24 px tall.

Harness: private server on $TB_PORT (default 8971) with a tmp DB
seeded BEFORE boot - one writer, no agent turn, no sandbox needed -
and the session cookie minted straight from the store. Captures
land in shots/projects_tab_1280.png and shots/projects_tab_375.png.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="tbprojpx-"))
os.environ["TROUBADOUR_SANDBOX_ROOT"] = str(TMP / "sandboxes")

from server.db import Store  # noqa: E402

PORT = int(os.environ.get("TB_PORT", "8971"))
BASE = f"http://127.0.0.1:{PORT}"
DB = str(TMP / "d.db")
RESULTS: list[tuple[str, bool, str]] = []
LONG = "r" * 300


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


store = Store(DB)
uid = store.create_user("px@e.dev", "pass-123")
p_run = store.project_add(uid, "ship the report", "write 200 words",
                          time.time() + 3600, 40, 200000)
p_wait = store.project_add(uid, "watch the bake", "monitor",
                           time.time() + 3600, 12, 50000)
p_fail = store.project_add(uid, "old job", "done badly",
                           time.time(), 5, 1000)
p_rev = store.project_add(uid, "audit the repo", "fix what you find",
                          time.time() + 3600, 8, 20000)
store.project_set(p_run["id"], {"status": "running", "checks": 9,
                                "stint": 2, "stint_checks": 3,
                                "spent_chars": 5200, "stint_chars": 1200,
                                "last_report": LONG})
store.project_set(p_wait["id"], {"status": "waiting", "checks": 7,
                                 "stint_checks": 7, "spent_chars": 900,
                                 "stint_chars": 900,
                                 "last_report": "waiting on the build"})
store.project_set(p_fail["id"], {"status": "failed", "checks": 5,
                                 "stint_checks": 5, "spent_chars": 1000,
                                 "stint_chars": 1000,
                                 "last_report": "final try",
                                 "error": "The sandbox could not start: "
                                          "docker is not running"})
store.project_set(p_rev["id"], {"status": "review", "checks": 8,
                                "stint_checks": 8, "stint_chars": 60000,
                                "review_reason": "cap", "stall_count": 1,
                                "last_report": "found three issues"})
cookie = store.new_session(uid)

env = dict(os.environ,
           TROUBADOUR_PORT=str(PORT),
           TROUBADOUR_DB_PATH=DB,
           TROUBADOUR_CRON_ENABLED="false",
           TROUBADOUR_NIGHTLY_ENABLED="false",
           TROUBADOUR_SUBAGENT_ENABLED="false")
proc = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                        cwd=str(ROOT), stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL)
ready = False
for _ in range(80):
    time.sleep(0.25)
    try:
        if requests.get(f"{BASE}/", timeout=1).status_code == 200:
            ready = True
            break
    except requests.RequestException:
        pass
if not ready:
    proc.terminate()
    raise SystemExit("private server did not boot")

shots = ROOT / "shots"
shots.mkdir(exist_ok=True)
try:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page(bypass_csp=True, viewport={"width": 1280, "height": 800})
        pg.goto(BASE, wait_until="domcontentloaded")
        pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'",
                    cookie)
        pg.goto(BASE, wait_until="networkidle")
        pg.click(".tab:has-text('Projects')")
        pg.wait_for_selector(".list-item[data-id]", timeout=8000)

        head = pg.text_content(".section__title")
        check("projects_heading", head == "Projects", str(head))
        ids = pg.eval_on_selector_all(
            ".list-item[data-id]", "es => es.map(e => e.dataset.id)")
        check("four_rows_rendered", len(ids) == 4, str(ids))
        statuses = pg.eval_on_selector_all(
            ".chip[data-status]", "es => es.map(e => e.dataset.status)")
        check("groups_review_running_waiting_failed",
              statuses == ["review", "running", "waiting", "failed"],
              str(statuses))
        labels = pg.eval_on_selector_all(
            ".chip[data-status]", "es => es.map(e => e.textContent)")
        titles = pg.locator(".group-title").all_text_contents()
        check("review_names_the_agent_and_waiting_names_the_owner",
              labels[0] == "needs your agent" and labels[2] == "waiting on you"
              and titles[0].startswith("Needs your agent"),
              f"{labels} {titles}")
        why = pg.locator(".list-item[data-id]").nth(0).locator(
            ".list-item__sub").all_text_contents()
        check("review_row_says_why_the_worker_handed_it_back",
              any("stint cap" in t for t in why), str(why))
        stops = pg.locator(".list-item button:has-text('Stop')").count()
        check("stop_on_live_rows_only", stops == 3, str(stops))
        trans = pg.locator(
            ".list-item button:has-text('Transcript')").count()
        check("transcript_on_every_row", trans == 4, str(trans))
        metas = pg.locator(".list-item[data-id]").nth(1).locator(
            ".list-item__meta").all_text_contents()
        check("meta_names_stint_checks_and_budget",
              metas == ["Worker, stint 2: check 3 of 40, 1200 of 200000 chars",
                        "A worker limit hands the project back to your agent;"
                        " it never ends it."],
              str(metas))
        rep = pg.locator(".list-item[data-id]").nth(1).locator(
            ".list-item__sub").first.text_content()
        check("long_report_truncated_to_160_ellipsis",
              len(rep) == 160 and rep.endswith("…"),
              f"len={len(rep)} tail={rep[-3:]!r}")
        err = pg.locator(".list-item[data-id]").nth(3).locator(
            ".list-item__sub").all_text_contents()
        check("failed_row_shows_error",
              any("could not start" in t for t in err), str(err))
        subs = " ".join(pg.locator(".list-item[data-id]").nth(0).locator(
            ".list-item__sub").all_text_contents())
        check("a stalled project says so, and an overrun shows both numbers",
              "Stalled: 2 stints in a row" in subs
              and "Overran its budget: 60000 of 20000" in subs
              and "3.0\u00d7" in subs, subs[:200])
        arch = pg.locator(".list-item[data-id]").nth(3).locator("button:has-text('Archive')")
        check("a finished project offers Archive; a live one does not",
              arch.count() == 1 and pg.locator(
                  ".list-item[data-id]").nth(0).locator("button:has-text('Archive')").count() == 0)
        arch.click()
        pg.wait_for_function("document.querySelectorAll('.list-item[data-id]').length === 3",
                             timeout=10000)
        toggle = pg.locator("button:has-text('Show archived (1)')")
        check("archiving takes it off the list and offers the archive", toggle.count() == 1)
        toggle.click()
        pg.wait_for_selector("button:has-text('Restore')", timeout=10000)
        check("the archive shows it with Restore",
              pg.locator(".list-item[data-id]").count() == 4
              and pg.locator("button:has-text('Restore')").count() == 1)
        pg.locator("button:has-text('Restore')").click()
        pg.wait_for_function("!document.querySelector('button.btn:not([disabled])') || "
                             "[...document.querySelectorAll('button')].every(b => b.textContent !== 'Restore')",
                             timeout=10000)
        pg.wait_for_timeout(600)
        check("restoring brings it back onto the list",
              pg.locator(".list-item[data-id]").count() == 4
              and pg.locator("button:has-text('Show archived')").count() == 0)
        sw = pg.evaluate("() => document.documentElement.scrollWidth")
        check("no_h_overflow_1280", sw <= 1280, str(sw))
        pg.locator(".section__title:has-text('Projects')") \
            .scroll_into_view_if_needed()
        pg.screenshot(path=str(shots / "projects_tab_1280.png"))

        pg.set_viewport_size({"width": 375, "height": 667})
        pg.wait_for_timeout(500)
        sw375 = pg.evaluate(
            "() => document.documentElement.scrollWidth")
        check("no_h_overflow_375", sw375 <= 375, str(sw375))
        vis = pg.eval_on_selector_all(
            ".list-item[data-id]",
            "es => es.length === 4 && es.every(e => "
            "e.getBoundingClientRect().height > 0 && "
            "e.getBoundingClientRect().width > 0)")
        check("rows_visible_375", vis)
        clip = pg.eval_on_selector_all(
            ".chip[data-status]",
            "es => es.every(e => e.scrollWidth <= e.clientWidth + 1)")
        check("chips_not_clipped_375", clip)
        taps = pg.eval_on_selector_all(
            ".list-item button:has-text('Stop')",
            "es => es.length === 3 && es.every(e => "
            "e.getBoundingClientRect().height >= 24)")
        check("stop_tappable_375", taps)
        pg.screenshot(path=str(shots / "projects_tab_375.png"))
        b.close()
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except Exception:  # noqa: BLE001
        proc.kill()

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)} -> {fails}")
sys.exit(1 if fails else 0)
