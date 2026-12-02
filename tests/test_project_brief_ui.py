"""GitHub #4 and #13: the owner can read a briefing, archive and restore."""

from pathlib import Path
import os
from unittest.mock import patch
import time

from journey_kit import Env
from playwright.sync_api import sync_playwright


def seed(store, uid, chat_id):
    store.claim_greeting(uid)
    row = store.project_add(uid, "Upgrade runner", "Test and report", time.time() + 300, 5, 2000)
    store.project_set(row["id"], {"status": "done", "last_report": "Verified the build."})
    from server import config, project_brief
    sandbox = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"])
    (sandbox / str(uid) / "config").mkdir(parents=True, exist_ok=True)
    with patch.object(config, "SANDBOX_ROOT", sandbox):
        project_brief.create(uid, row["id"], "Run python3 -m unittest from the workspace.")
        project_brief.create(uid, row["id"], "Add tests/test_api.py to the check.", proposal=True)


def check(browser, width, theme):
    """Render the briefing across the archive round trip."""
    env = Env(seed=seed).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812}, service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
    ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
    page = ctx.new_page()
    try:
        page.goto(env.base)
        page.locator('[data-tab="projects"]').click()
        page.get_by_role("button", name="Briefing").click()
        dialog = page.get_by_role("dialog", name="Briefing for Upgrade runner")
        dialog.wait_for()
        assert "Run python3 -m unittest" in dialog.inner_text()
        assert "Add tests/test_api.py" in dialog.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth") == width
        page.screenshot(path=f"shots/project-brief-{width}-{theme}.png")
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")
        page.get_by_role("button", name="Archive", exact=True).click()
        toggle = page.get_by_role("button", name="Show archived")
        toggle.wait_for()
        assert not page.get_by_text("Upgrade runner", exact=True).count()
        assert not page.get_by_text("No projects yet", exact=True).count()
        toggle.click()
        page.get_by_role("button", name="Restore", exact=True).wait_for()
        page.screenshot(path=f"shots/project-archive-{width}-{theme}.png")
        page.get_by_role("button", name="Restore", exact=True).click()
        page.get_by_text("Upgrade runner", exact=True).wait_for()
        page.get_by_text("Verified the build.", exact=True).wait_for()
        print(f"PASS {width}px {theme}: briefing, proposal, archive and restore")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    Path("shots").mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (1280, 375):
            for theme in ("light", "dark"):
                check(browser, width, theme)
        browser.close()
