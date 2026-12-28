"""Actual account API and Projects promotion disclosure at both viewports/themes."""
import time
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright, expect


def seed(store, uid, manager):
    store.claim_greeting(uid)
    store.settings_put(uid, {"project_worker_default": "subagent", "project_promotion": True})
    p = store.project_add(uid, "Promoted worker fixture", "Verify the scoped task", time.time() + 300)
    pid, chat = p["id"], p["chat_id"]
    store.project_model_begin(uid, pid, chat, p["stint"], "subagent", "helper")
    store.project_begin_turn(pid, 1, time.time())
    store.events_append(chat, "assistant_message", {"text": "Repeated failed checks."})
    for _ in range(3):
        store.project_supervision_finish_round(uid, pid, chat)
    entry = store.project_supervision_due(time.time())[0]
    seq = store.events_last_seq(chat)
    assert store.project_supervision_settle(entry, store.internal_channel(uid, "Test review"),
                                            "Observed failed checks", "", None,
                                            promotion=(p["stint"], "agent", "Repeated failed checks", seq))
    store.project_set(pid, {"status": "waiting"})
    seed.pid = pid
    seed.other = store.create_user("peer@example.test", "fixture")


def run():
    env = Env(seed=seed).start()
    try:
        with env.session() as session:
            got = session.get(env.base + f"/api/projects/{seed.pid}/supervision", timeout=10)
            assert got.ok and got.json()["model_runs"][0]["promotion_reason"] == "Repeated failed checks"
            peer = env.store.new_session(seed.other)
            got = session.get(env.base + f"/api/projects/{seed.pid}/supervision", timeout=10,
                              headers={"Cookie": f"tb_session={peer}"})
            assert got.status_code == 404
            bad = session.put(env.base + "/api/settings", json={"project_promotion": "yes"}, timeout=10)
            assert bad.status_code == 400
            print("PASS owner-scoped history and invalid opt-in refused")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            Path("shots").mkdir(exist_ok=True)
            for width in (1280, 375):
                for theme in ("light", "dark"):
                    ctx = browser.new_context(viewport={"width": width, "height": 812},
                                              service_workers="block", color_scheme=theme)
                    ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
                    page = ctx.new_page()
                    page.goto(env.base)
                    page.evaluate("dark => setTheme(dark)", theme == "dark")
                    page.locator('[data-tab="projects"]').click()
                    row = page.locator(f'.list-item[data-id="{seed.pid}"]')
                    expect(row.get_by_text("Promoted from helper to agent · Repeated failed checks", exact=True)).to_be_visible()
                    row.get_by_text("Manager reviews and questions", exact=True).click()
                    expect(row.get_by_text("Stint 1 · Promoted from helper to agent · Repeated failed checks", exact=True)).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth") == width
                    page.screenshot(path=f"shots/model-promotion-{width}-{theme}.png")
                    page.evaluate("nav('settings')")
                    sec = page.locator(".settings-priority")
                    expect(sec.get_by_label("Default project worker model")).to_have_value("subagent")
                    expect(sec.get_by_label("Allow project worker promotion")).to_be_checked()
                    sec.get_by_label("Allow project worker promotion").scroll_into_view_if_needed()
                    page.screenshot(path=f"shots/model-policy-{width}-{theme}.png")
                    print("PASS", width, theme, "recorded promotion visible and settings persist")
                    ctx.close()
            browser.close()
    finally:
        env.stop()


if __name__ == "__main__":
    run()
