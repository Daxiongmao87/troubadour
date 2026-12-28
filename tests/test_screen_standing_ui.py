"""Actual owner Settings and approval UI at desktop/mobile, both themes."""
import json
from pathlib import Path
from playwright.sync_api import expect, sync_playwright
from journey_kit import Env


def seed(store, uid, chat):
    store.claim_greeting(uid)
    store.settings_put(uid, {"vision": "on"})
    entry = store.node_enroll_start("screen-fixture", "Fixture laptop", "linux", "x86_64",
                                    capabilities={"desktop": True})
    store.node_enroll_approve(uid, entry["user_code"])
    nid = store.node_enroll_poll(entry["enroll_id"], "screen-fixture")["node_id"]
    assert nid == 1
    store.node_update(uid, nid, {"permissions": {"desktop": True}})


def exercise(browser, width, dark):
    step = dict(role="assistant", content=None, tool_calls=[
        dict(id="screen", type="function", function={
            "name": "node.exec", "arguments": json.dumps({"node_id": 1, "op": "desktop.screenshot"})})])
    done = dict(role="assistant", content="Fixture finished.")
    env = Env(seed=seed, steps=[step, done]*4).start()
    context = browser.new_context(viewport={"width": width, "height": 812},
                                  service_workers="block", color_scheme="dark" if dark else "light",
                                  has_touch=width == 375)
    context.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
    context.add_init_script(f"localStorage.setItem('tb-theme','{'dark' if dark else 'light'}')")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    tag = f"{width}-{'dark' if dark else 'light'}"
    try:
        page.goto(env.base)
        page.wait_for_selector(".composer__ta",timeout=10000)
        def request():
            page.fill(".composer__ta","Inspect the fixture laptop")
            page.press(".composer__ta","Enter")
            card=page.locator(".approval").filter(has_text="Share a screenshot from node").last
            card.get_by_role("button",name="Deny",exact=True).wait_for(timeout=20000)
            return card
        card=request()
        expect(card.get_by_role("button",name="Allow always")).to_have_count(0)
        card.get_by_role("button",name="Deny",exact=True).click()
        expect(page.locator(".composer__stop")).to_have_count(0,timeout=20000)
        page.evaluate("nav('settings')")
        toggle=page.get_by_role("checkbox",name="Offer Allow always for screen sharing and control")
        expect(toggle).to_be_enabled()
        expect(toggle).not_to_be_checked()
        hint=page.locator(".node-box").filter(has_text="Standing screen approval")
        assert "configured model provider" in hint.inner_text()
        assert "off by default" in hint.inner_text().lower()
        toggle.check()
        expect(toggle).to_be_enabled()
        assert env.store.screen_standing_enabled(env.uid)
        page.reload()
        page.evaluate("nav('settings')")
        expect(toggle).to_be_checked()
        Path("shots").mkdir(exist_ok=True)
        hint.screenshot(path=f"shots/screen-standing-settings-{tag}.png")
        page.evaluate("nav('chat')")
        card=request()
        expect(card.get_by_role("button",name="Allow always")).to_be_visible()
        card.screenshot(path=f"shots/screen-standing-card-{tag}.png")
        if dark:
            page.evaluate("nav('approvals')")
            row=page.locator(".list-item").filter(has_text="Share a screenshot from node").filter(
                has=page.get_by_role("button",name="Allow always"))
            expect(row).to_have_count(1)
            row.screenshot(path=f"shots/screen-standing-list-{tag}.png")
            row.get_by_role("button",name="Allow always").click()
        else:
            card.get_by_role("button",name="Allow always").click()
        expect(page.locator(".toast--error")).to_have_count(0)
        page.wait_for_function("() => document.querySelector('.approval__tool') || document.querySelector('.list-item')")
        # The actual broker is intentionally offline, but the user's decision
        # is durable. The backend suite exercises a connected synthetic node.
        expect(page.get_by_text("always allowed",exact=True).first).to_be_visible(timeout=10000)
        assert env.store.screen_grant_check(env.uid, {"node_id":1,"op":"desktop.screenshot"},
                                            env.store.settings_get(env.uid))
        page.evaluate("nav('settings')")
        expect(toggle).to_be_checked()
        toggle.uncheck()
        expect(toggle).to_be_enabled()
        assert not env.store.screen_standing_enabled(env.uid)
        assert not env.store.screen_grant_check(env.uid, {"node_id":1,"op":"desktop.screenshot"},
                                                env.store.settings_get(env.uid))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors
        print("PASS",tag,"default hidden, persisted opt-in, real approval card, revoked scoped grant")
    finally:
        context.close()
        env.stop()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser=playwright.chromium.launch(headless=True)
        for width in (1280,375):
            for dark in (False,True):
                exercise(browser,width,dark)
        browser.close()
