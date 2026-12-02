"""The stakeholder (the owner) decides when a project is done: Stakeholder Review in the Projects tab.

Expected values, written before running:

1. a project the manager submitted sits under "Needs you to review" and shows
   what was submitted: the summary, "Not done: ...", the provenance note, the checks
   it ran; it offers Accept as done / Request changes / Stop. A running project
   offers none of these; a done one offers only Request changes (they may change
   their mind)
2. the checklist disclosure shows whose words each clause is
3. the ledger line: "1 waiting for your review, 1 accepted (1 as submitted),
   0 sent back for changes."
4. Request changes opens a dialog; Send with nothing written keeps it open; with
   their words it sends the project back: it moves to "Needs your agent", the row says
   "You asked for changes" and "You have sent this back 1 time", the ledger counts it
5. Accept as done moves the submission to Done
6. at 375 px nothing scrolls sideways

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def seed(store, uid, chat):
    a = store.project_add(uid, "indie release", "ship it", time.time(), 5, 1000, ask="make this an indie-level release",
                          criteria=[{"text": "has a licence", "origin": "owner"},
                                    {"text": "has a CI job", "origin": "manager"}])
    store.project_submit(a["id"], {
        "summary": "Added a licence and a CI job.", "not_done": "No audio, no Windows export.",
        "evidence": ["cat LICENSE", "cat ci.yml"],
        "notes": ["Criteria your agent chose itself, not from your words: has a CI job"],
        "submitted_at": time.time()}, time.time())
    b = store.project_add(uid, "second job", "do it", time.time(), 5, 1000)
    store.project_submit(b["id"], {"summary": "ok", "not_done": "nothing else asked", "evidence": ["ls"],
                                   "notes": [], "submitted_at": time.time()}, time.time())
    store.project_decide(uid, b["id"], "accept", "", time.time())
    c = store.project_add(uid, "still running", "go", time.time(), 5, 1000)
    store.project_set(c["id"], {"status": "running", "next_check_at": time.time() + 3600})


env = Env(seed=seed, steps=[{"role": "assistant", "content": "ok"}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, label in ((1280, "desktop"), (375, "phone")):
            ctx = browser.new_context(viewport={"width": width, "height": 900}, bypass_csp=True,
                                      service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
            page = ctx.new_page()
            page.goto(env.base, wait_until="domcontentloaded")
            page.wait_for_selector(".tab[data-tab='projects']", timeout=20000)
            page.click(".tab[data-tab='projects']")
            page.wait_for_selector(".list-item[data-id]", timeout=15000)

            def row(title):
                return page.locator(f".list-item:has(.list-item__tool:has-text('{title}'))")

            if width == 1280:
                r = row("indie release")
                txt = r.text_content()
                check("1a. a submission waits under 'Needs you to review' and shows what was submitted",
                      page.locator(".group-title:has-text('Needs you to review')").count() == 1
                      and "Added a licence and a CI job." in txt and "Not done: No audio, no Windows export." in txt
                      and "chose itself" in txt and "cat LICENSE; cat ci.yml" in txt, txt[:200])
                check("1c. a legacy submission names both missing parts of its proof",
                      "No verdicts were recorded for this submission" in txt
                      and "No check output was recorded for this submission" in txt, txt[:200])
                names = lambda rr: sorted(b.get_attribute("data-decision") or b.text_content()  # noqa: E731
                                          for b in rr.locator("button:not(:has-text('Transcript'))").all())
                check("1b. it offers Accept as done, Request changes and Stop; a running one none; a done one only Request changes",
                      r.locator("button[data-decision='accept']").count() == 1
                      and r.locator("button[data-decision='changes']").count() == 1
                      and r.locator("button:has-text('Stop')").count() == 1
                      and row("still running").locator("button[data-decision]").count() == 0
                      and row("second job").locator("button[data-decision='accept']").count() == 0
                      and row("second job").locator("button[data-decision='changes']").count() == 1,
                      str(names(r)))
                r.locator("details summary").click()
                t2 = r.text_content()
                check("2. the checklist shows whose words each clause is",
                      "You asked: has a licence" in t2 and "Agent chose: has a CI job" in t2, t2[-160:])
                led = page.locator(".field__hint:has-text('waiting for your review')").text_content()
                check("3. the ledger line", "1 waiting for your review, 1 accepted (1 as submitted), 0 sent back for changes." in led, led)
                page.screenshot(path=str(Path(env.tmp) / "stakeholder_review_1280.png"))
                row("second job").locator("button[data-decision='changes']").click()
                page.wait_for_selector(".modal__card textarea", timeout=5000)
                page.click(".modal__card button:has-text('Send back')")
                still_open = page.locator(".modal__card textarea").count() == 1
                page.fill(".modal__card textarea", "I changed my mind: it also needs audio.")
                page.click(".modal__card button:has-text('Send back')")
                try:
                    page.wait_for_selector(".group-title:has-text('Needs your agent')", timeout=10000)
                    r2 = row("second job")
                    t3 = r2.text_content()
                    ok = ("You asked for changes" in t3 and "You have sent this back 1 time" in t3)
                except Exception:  # noqa: BLE001
                    ok, t3 = False, ""
                check("4. Request changes needs their words, then sends it back to your agent with the round counted",
                      still_open and ok, t3[:200])
                led = page.locator(".field__hint:has-text('waiting for your review')").text_content()
                check("4b. the ledger counts it as sent back and awaiting the agent",
                      "1 sent back for changes" in led and "1 your agent is deciding on" in led, led)
                row("indie release").locator("button[data-decision='accept']").click()
                try:
                    page.wait_for_function(
                        "() => [...document.querySelectorAll('.group-title')].some(g => /^Done/.test(g.textContent))"
                        " && !document.body.textContent.includes('Needs you to review')", timeout=10000)
                    ok5 = True
                except Exception:  # noqa: BLE001
                    ok5 = False
                check("5. Accept as done moves it to Done", ok5)
                led = page.locator(".project-ledger").text_content()
                check("5a. a manager-only review queue doesn't mention zero awaiting the owner",
                      "1 your agent is deciding on" in led and "waiting for your review" not in led, led)
            if width == 375:
                page.screenshot(path=str(Path(env.tmp) / "stakeholder_review_375.png"))
            sw = page.evaluate("document.documentElement.scrollWidth")
            check(f"6. [{label}] nothing scrolls sideways", sw <= width, f"scrollWidth={sw}")
            page.screenshot(path=str(Path(env.tmp) / f"project_scope_{width}.png"))
            ctx.close()
        print("shots in", env.tmp)
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
