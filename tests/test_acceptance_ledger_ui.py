"""GitHub #93: the acceptance ledger in the Projects tab — every accepted
project with the evidence claimed, owner marks, and a visible overclaim rate.

Env + Playwright, 1280/375 px in light and dark, per CONTRIBUTING.md.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

MARKER = "audit-output: all 40 records imported"


def seed(store, uid, manager):
    store.claim_greeting(uid)
    now = time.time()
    proposal = {
        "summary": "Imported records.",
        "not_done": "No exports were requested.",
        "evidence": ["import-check"],
        "evidence_detail": [{"cmd": 'shell {"cmd": "import-check"}',
                             "out": MARKER, "ok": True}],
        "verdicts": [{"text": "Import all 40", "origin": "owner",
                      "verdict": "met", "how": "Checked the import log"}],
        "notes": ["Open objection from the independent reader: the export "
                  "was not verified."],
        "submitted_at": now,
    }
    first = store.project_add(uid, "Import audit", "Import all records",
                              now, 5, 1000)
    store.project_submit(first["id"], dict(proposal), now)
    store.project_decide(uid, first["id"], "accept", "", now)
    second = store.project_add(uid, "Second import", "Import the rest",
                               now, 5, 1000)
    store.project_submit(second["id"], dict(proposal), now)
    store.project_decide(uid, second["id"], "accept", "", now)
    seed.first = first["id"]
    seed.second = second["id"]
    seed.peer = store.create_user("another-owner@example.test", "different-pass")


def run():
    env = Env(seed=seed).start()
    failures = []

    def check(label, condition):
        print(f"{'PASS' if condition else 'FAIL'} {label}")
        if not condition:
            failures.append(label)

    try:
        with env.session() as session:
            ledger = session.get(f"{env.base}/api/projects/acceptance-ledger",
                                 timeout=10)
            check("the ledger endpoint lists every accepted project",
                  ledger.ok and len(ledger.json().get("acceptances", [])) == 2)
            first = ledger.json()["acceptances"][1]
            check("a ledger row carries the evidence claimed and the marker output",
                  first["evidence"] == ["import-check"]
                  and MARKER in str(first["evidence_detail"]))
            check("no acceptances are marked yet, so there is no rate",
                  ledger.json()["overclaim_rate"] is None)
            aid = first["id"]
            bad = session.post(
                f"{env.base}/api/projects/acceptances/{aid}/mark",
                json={"mark": "fine"}, timeout=10)
            check("an unknown mark is a 400", bad.status_code == 400)
            denied = session.post(
                f"{env.base}/api/projects/acceptances/{aid}/mark",
                json={"mark": "good"}, timeout=10,
                headers={"Cookie": f"tb_session={env.store.new_session(seed.peer)}"})
            check("another account cannot mark an acceptance",
                  denied.status_code == 404)
            marked = session.post(
                f"{env.base}/api/projects/acceptances/{aid}/mark",
                json={"mark": "overclaimed"}, timeout=10)
            check("the owner can mark an acceptance overclaimed",
                  marked.ok and marked.json().get("mark") == "overclaimed")
            again = session.get(f"{env.base}/api/projects/acceptance-ledger",
                                timeout=10).json()
            check("one of one marked overclaimed reads as a 100% rate",
                  again["marked"] == 1 and again["overclaim_rate"] == 1.0)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            Path("shots").mkdir(exist_ok=True)
            # The API half marked one acceptance overclaimed; each
            # iteration marks the newest row good, so the rate moves
            # from 1-of-1 to 1-of-2 on the first pass and stays there.
            marked, overclaimed = 1, 1
            for width in (1280, 375):
                for theme in ("light", "dark"):
                    pct = round(overclaimed / marked * 100)
                    expected = (f"Overclaim rate: {overclaimed} of {marked} "
                                f"marked ({pct}%)")
                    ctx = browser.new_context(
                        viewport={"width": width, "height": 900},
                        service_workers="block")
                    ctx.add_cookies([{"name": "tb_session", "value": env.cookie,
                                      "url": env.base}])
                    ctx.add_init_script(
                        f"localStorage.setItem('tb-theme', '{theme}')")
                    page = ctx.new_page()
                    page.goto(env.base)
                    page.locator('[data-tab="projects"]').click()
                    ledger_el = page.locator('.acceptance-ledger')
                    ledger_el.wait_for()
                    check(f"{width} {theme}: the ledger section is on the Projects tab",
                          ledger_el.count() == 1)
                    title = ledger_el.locator('.acceptance-ledger__title')
                    check(f"{width} {theme}: the ledger title is a heading "
                          "in the document outline",
                          title.count() == 1
                          and title.evaluate("el => el.tagName") == "H3")
                    check(f"{width} {theme}: the rate line shows the overclaim rate",
                          expected in ledger_el.inner_text())
                    check(f"{width} {theme}: the ledger names the accepted projects",
                          "Import audit" in ledger_el.inner_text()
                          and "Second import" in ledger_el.inner_text())
                    check(f"{width} {theme}: the ledger shows the disclosed caveats",
                          "Not done: No exports were requested." in ledger_el.inner_text()
                          and "Open objection from the independent reader" in ledger_el.inner_text())
                    row = ledger_el.locator('.acceptance-ledger__row').first
                    disclosure = row.get_by_text("Check output", exact=False).first
                    check(f"{width} {theme}: the evidence disclosure is on the ledger row",
                          disclosure.count() == 1)
                    if disclosure.count():
                        disclosure.press("Enter")
                    check(f"{width} {theme}: the evidence disclosure shows real output",
                          row.get_by_text(MARKER, exact=True).is_visible())
                    good = row.get_by_role("button", name="Good")
                    check(f"{width} {theme}: the mark buttons name the "
                          "project they mark",
                          good.count() == 1
                          and good.first.get_attribute("aria-label")
                          == "Good: Second import")
                    check(f"{width} {theme}: marking good updates the rate line",
                          good.count() == 1)
                    if good.count():
                        good.press("Enter")
                        page.wait_for_timeout(500)
                    # gh #93 review-o-tron: the active mark used to share
                    # the inactive button's border and a ~1.06:1 background,
                    # so bold was its only cue. Pin the computed styles apart.
                    styles = page.evaluate("""() => {
                      const row = document.querySelector(
                        '.acceptance-ledger__row');
                      const active = row.querySelector(
                        '.acceptance-mark--active');
                      const inactive = row.querySelector(
                        '.btn--ghost:not(.acceptance-mark--active)');
                      if (!active || !inactive) return null;
                      const a = getComputedStyle(active);
                      const b = getComputedStyle(inactive);
                      return { activeBorder: a.borderTopColor,
                               inactiveBorder: b.borderTopColor,
                               activeBg: a.backgroundColor,
                               inactiveBg: b.backgroundColor };
                    }""")
                    check(f"{width} {theme}: the active mark is visibly "
                          "distinct from inactive marks",
                          styles is not None
                          and styles["activeBorder"]
                          != styles["inactiveBorder"]
                          and styles["activeBg"] != styles["inactiveBg"])
                    marked = 2
                    pct = round(overclaimed / marked * 100)
                    expected = (f"Overclaim rate: {overclaimed} of {marked} "
                                f"marked ({pct}%)")
                    check(f"{width} {theme}: two marked, one overclaimed is a 50% rate",
                          expected in ledger_el.inner_text())
                    page.screenshot(
                        path=f"shots/acceptance-ledger-{width}-{theme}.png")
                    check(f"{width} {theme}: the ledger fits the viewport",
                          page.evaluate("document.documentElement.scrollWidth") == width)
                    ctx.close()
            browser.close()
    finally:
        env.stop()
    return bool(failures)


if __name__ == "__main__":
    sys.exit(run())
