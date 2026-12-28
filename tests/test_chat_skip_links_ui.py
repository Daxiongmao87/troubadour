"""Keyboard bypass paths in the signed-in chat (J11-E01, #349)."""
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import expect, sync_playwright


def seed(store, uid, chat_id):
    store.claim_greeting(uid)
    for i in range(12):
        store.events_append(chat_id, "user_message", {"text": f"Question {i + 1}"})
        store.events_append(chat_id, "assistant_message",
                            {"text": f"[Answer {i + 1}](https://example.test/{i + 1})"})


def verify(env, browser, width, theme):
    ctx = browser.new_context(viewport={"width": width, "height": 800}, service_workers="block")
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}');")
        page = ctx.new_page()
        page.goto(env.base)
        page.get_by_role("link", name="Answer 12").wait_for()
        first = page.get_by_role("link", name="Skip to conversation")
        second = page.get_by_role("link", name="Skip to composer")
        page.keyboard.press("Tab")
        expect(page.get_by_role("link", name="Skip to content")).to_be_focused()
        page.keyboard.press("Tab")
        active = page.locator(":focus").inner_text()
        assert active == "Skip to conversation", f"Second Tab focused {active!r}"
        for link in (first, second):
            box = link.bounding_box()
            assert box and box["width"] > 1 and box["height"] > 1
            assert box["x"] >= 0 and box["x"] + box["width"] <= width
            assert box["y"] >= 0 and box["y"] + box["height"] <= 800
        assert first.evaluate("node => getComputedStyle(node).outlineStyle") != "none"
        shots = Path("shots/skip-links")
        shots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(shots / f"{width}-{theme}.png"))
        page.keyboard.press("Enter")
        expect(page.get_by_role("region", name="Conversation", exact=True)).to_be_focused()
        page.keyboard.press("Tab")
        assert page.evaluate("!!document.activeElement.closest('#chat-conversation')"), (
            "Tab did not continue inside the transcript: " + page.locator(":focus").inner_text())
        assert page.evaluate("location.hash") == ""
        print(f"PASS {width}px {theme} first Tab reveals both links and Enter skips to transcript")

        page.reload()
        page.get_by_role("link", name="Answer 12").wait_for()
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        page.keyboard.press("Tab")
        expect(second).to_be_focused()
        page.keyboard.press("Enter")
        composer = page.locator(".composer__ta")
        expect(composer).to_be_focused()
        page.keyboard.type("A keyboard draft")
        expect(composer).to_have_value("A keyboard draft")
        assert page.evaluate("location.hash") == ""
        print(f"PASS {width}px {theme} second Tab and Enter focus the editable composer")
    finally:
        ctx.close()


def main():
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            results = []
            for width in (1280, 375):
                for theme in ("light", "dark"):
                    try:
                        verify(env, browser, width, theme)
                    except AssertionError as exc:
                        print(f"FAIL {width}px {theme} chat skip links: {exc}")
                        results.append(False)
            return int(bool(results))
    finally:
        env.stop()


if __name__ == "__main__":
    raise SystemExit(main())
