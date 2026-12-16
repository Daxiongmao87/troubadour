"""GitHub #14: cards render, show unsupported components and leave chat idle."""

import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright
from test_chat_cards import VALID


def seed(store, uid, chat_id):
    store.claim_greeting(uid)
    sampled = {**VALID, "components": [
        {**VALID["components"][0], "sampled_from": 200, "values": VALID["components"][0]["values"][:120]},
        VALID["components"][1],
        {"type": "gauge", "label": "Completion", "value": 72.5},
        {"type": "future-widget", "text": "Future"},
    ]}
    store.events_append(chat_id, "card", {"spec": sampled, "source": "Telemetry", "as_of": "2026-12-01"})


def main():
    Path("shots").mkdir(exist_ok=True)
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, theme in [(1280, "light"), (375, "dark")]:
                ctx = browser.new_context(viewport={"width": width, "height": 812},
                                          service_workers="block")
                ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
                ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
                page = ctx.new_page()
                page.goto(env.base)
                card = page.locator(".chat-card")
                card.wait_for()
                assert card.locator("svg rect").count() == 120
                assert card.get_by_text("Ready", exact=True).is_visible()
                assert card.get_by_text("Showing 120 of 200 points.").is_visible()
                assert card.get_by_text("72.5%", exact=True).is_visible()
                assert card.get_by_text("Source: Telemetry · As of 2026-12-01", exact=True).is_visible()
                assert card.get_by_text("Unsupported component: future-widget").is_visible()
                assert card.get_by_role("heading", name="Measurements").is_visible()
                assert card.get_by_text("Monday", exact=True).is_visible()
                assert card.get_by_text("Ready", exact=True).is_visible()
                card.get_by_text("Chart data", exact=True).click()
                assert card.get_by_text("876000", exact=True).is_visible()
                assert page.evaluate("document.documentElement.scrollWidth") == width
                assert page.get_by_role("button", name="Send message").is_visible()
                response = page.request.get(f"{env.base}/api/chats")
                assert not next(c for c in response.json() if c["id"] == env.chat)["busy"]
                page.screenshot(path=f"shots/chat-card-{width}-{theme}.png")
                page.reload()
                card.wait_for()
                assert page.get_by_role("button", name="Send message").is_visible()
                print(f"PASS {width}px {theme}: bounded SVG, chart data, visible fallback and idle replay")
                ctx.close()
            browser.close()
    finally:
        env.stop()


if __name__ == "__main__":
    sys.exit(main())
