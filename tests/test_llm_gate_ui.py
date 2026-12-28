"""The person can see and set who gets the model first.

Expected values, written before running:

1. Settings has a "Sharing the model" section with "Your chat comes first"
   (on by default) and the two "Requests at once" fields (blank = no limit)
2. saving writes the settings: unchecking, 2 and 1 reload as unchecked, 2, 1
3. a bad value is refused with the server's message, not saved
4. a project whose worker is waiting for the model says why in the Projects tab:
   "Paused while you are chatting" (and no such line for others)
5. at 375 px nothing scrolls sideways

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def seed(store, uid, chat):
    a = store.project_add(uid, "waits for the model", "go", time.time())
    store.project_set(a["id"], {"status": "running", "next_check_at": time.time() + 3600})
    SEED["pid"] = a["id"]
    SEED["wait_chat"] = a["chat_id"]
    b = store.project_add(uid, "runs freely", "go", time.time())
    store.project_set(b["id"], {"status": "running", "next_check_at": time.time() + 3600})


SEED: dict = {}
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
            page.wait_for_selector(".composer__ta", timeout=30000)
            if width == 1280:
                page.evaluate("nav('settings')")
                page.wait_for_selector(".settings-priority", timeout=15000)
                sec = page.locator(".settings-priority")
                cb = sec.get_by_role("checkbox", name="Your chat comes first")
                nums = sec.locator("input[type=number]")
                check("1. a 'Sharing the model' section: chat first on by default, two blank limits",
                      "Sharing the model" in sec.text_content() and cb.is_checked()
                      and nums.count() == 2 and nums.nth(0).input_value() == "" and nums.nth(1).input_value() == "",
                      sec.text_content()[:120])
                routing = sec.locator(".project-routing")
                check("automatic routing by default", routing.input_value() == "")
                routing.select_option("overflow")
                cb.evaluate("e => e.click()")
                nums.nth(0).fill("2")
                nums.nth(1).fill("1")

                def save_priority():
                    with page.expect_response(
                        lambda r: r.request.method == "PUT" and r.url == env.base + "/api/settings"
                    ) as response:
                        sec.locator("button:has-text('Save')").click()
                    return response.value

                result = save_priority()
                saved = env.store.settings_get(env.uid)
                check("account routing saved", result.status == 200 and saved["project_routing"] == "overflow")
                check("2. saving writes the settings",
                      saved["user_first"] == "off" and saved["llm_concurrency"] == 2 and saved["subagent_concurrency"] == 1,
                      str({k: saved[k] for k in ("user_first", "llm_concurrency", "subagent_concurrency")}))
                nums.nth(0).fill("-3")
                rejected = save_priority()
                detail = rejected.json().get("detail")
                if detail:
                    page.locator(".toast--error").filter(has_text=detail).wait_for()
                saved = env.store.settings_get(env.uid)
                check("3. a bad value is refused and not saved",
                      rejected.status == 400 and bool(detail) and saved["llm_concurrency"] == 2,
                      str(saved["llm_concurrency"]))
                page.screenshot(path=str(Path(env.tmp) / "sharing_1280.png"))
            # 4: the listing says one worker is paused (the server's own field is checked in
            # test_llm_gate_engine); this checks what the tab does with it
            def inject(route):
                resp = route.fetch()
                rows = resp.json()
                for r in rows:
                    if r["chat_id"] == SEED["wait_chat"]:
                        r["llm_wait"] = "pause"
                route.fulfill(response=resp, json=rows)
            page.route("**/api/projects", inject)
            page.evaluate("nav('projects')")
            page.wait_for_selector(".list-item[data-id]", timeout=15000)
            rows_ = page.locator(".list-item[data-id]")
            waiting = page.locator(".list-item:has(.list-item__tool:has-text('waits for the model'))")
            free = page.locator(".list-item:has(.list-item__tool:has-text('runs freely'))")
            if width == 1280:
                check("4. a paused worker says so in the Projects tab; another does not",
                      "Paused while you are chatting" in waiting.text_content()
                      and "Paused while" not in free.text_content(), waiting.text_content()[:160])
                page.screenshot(path=str(Path(env.tmp) / "paused_1280.png"))
            route = waiting.locator(".project-routing")
            check(f"{label} project routing", route.input_value() == ("" if width == 1280 else "main"))
            with page.expect_response(lambda r: r.url.endswith("/routing")) as changed:
                route.select_option("main" if width == 1280 else "")
            check(f"{label} override persisted", changed.value.ok and
                  env.store.project_get(SEED["pid"])["model_routing"] == ("main" if width == 1280 else ""))
            sw = page.evaluate("document.documentElement.scrollWidth")
            check(f"5. [{label}] nothing scrolls sideways", sw <= width, f"scrollWidth={sw}")
            ctx.close()
        print("shots in", env.tmp)
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
