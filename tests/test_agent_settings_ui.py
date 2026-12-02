"""The owner enters a credential on the approval card using the real web UI."""

import json
import sys
import time
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

PROPOSAL = [{"tool_calls": [{"id": "settings-proposal", "type": "function", "function": {
    "name": "settings.set", "arguments": json.dumps({
        "fields": {"subagent_base_url": "https://worker.example.test/v1"},
        "capture_key": "subagent",
    })
}}]}, {"content": "The subagent endpoint is configured."}]


def seed(store, uid, chat_id):
    """Keep the scripted proposal reserved for the test's user message."""
    store.claim_greeting(uid)


def check(browser, width, theme, tab=False):
    """A masked field fits the panel and resolves without adding key text."""
    env = Env(seed=seed, steps=PROPOSAL).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812},
                              service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
    page = ctx.new_page()
    page.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
    try:
        page.goto(env.base)
        composer = page.locator(".composer__ta")
        composer.fill("Configure my subagent endpoint.")
        composer.press("Enter")
        # Password inputs have no implicit ARIA textbox role.
        secret = page.get_by_label("Subagent endpoint API key")
        secret.wait_for()
        if tab:
            page.locator('[data-tab="approvals"]').first.click()
            secret.wait_for()
        box = secret.bounding_box()
        assert box and 0 <= box["x"] and box["x"] + box["width"] <= width
        assert secret.get_attribute("type") == "password"
        fixture = "synthetic-owner-provided-key"
        secret.fill(fixture)
        page.screenshot(path=f"shots/settings-approval-{width}-{theme}-pending.png")
        target = secret.locator("..")
        target.get_by_role("button", name="Allow", exact=True).click()
        secret.wait_for(state="hidden")
        page.screenshot(path=f"shots/settings-approval-{width}-{theme}-decided.png")
        assert fixture not in page.locator("body").inner_text()
        settings = env.store.settings_get(env.uid)
        if settings["subagent_api_key"] != fixture:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                page.wait_for_timeout(50)
                settings = env.store.settings_get(env.uid)
                if settings["subagent_api_key"] == fixture:
                    break
        assert settings["subagent_api_key"] == fixture
        assert fixture not in json.dumps(env.store.events_after(env.chat, 0))
        print(f"PASS {width}px {theme}: secure approval in {'Approvals' if tab else 'Chat'}")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    Path("shots").mkdir(exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (1280, 375):
            for theme in ("light", "dark"):
                check(browser, width, theme, tab=(width == 375))
        browser.close()
    sys.exit(0)
