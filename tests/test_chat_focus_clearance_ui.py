"""Focused transcript controls remain clear of chat chrome (J11-E01, #462)."""
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import expect, sync_playwright


def seed(store, uid, chat_id):
    store.claim_greeting(uid)
    for i in range(20):
        store.events_append(chat_id, "user_message", {"text": f"Question {i}"})
        store.events_append(chat_id, "assistant_message", {"text": (
            f"[Entry {i} first](https://example.test/{i}/first)\n\n"
            f"[Entry {i} second](https://example.test/{i}/second)"
        )})


def bounds(page):
    return page.evaluate("""() => {
        const el = document.activeElement;
        const rect = el.getBoundingClientRect();
        const header = document.querySelector('.header').getBoundingClientRect();
        const composer = document.querySelector('.composer').getBoundingClientRect();
        const port = document.querySelector('.content').getBoundingClientRect();
        return {name: el.textContent, top: rect.top, bottom: rect.bottom,
                header: header.bottom, composer: composer.top,
                min: Math.max(header.bottom, port.top),
                max: Math.min(composer.top, port.bottom),
                isRow: Boolean(el.closest('.chat__inner'))};
    }""")


def verify(env, browser, width, theme):
    ctx = browser.new_context(viewport={"width": width, "height": 800}, service_workers="block")
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}');")
        page = ctx.new_page()
        page.goto(env.base)
        page.get_by_role("link", name="Entry 19 second", exact=True).wait_for()
        first = page.get_by_role("link", name="Entry 8 first", exact=True)
        second = page.get_by_role("link", name="Entry 8 second", exact=True)
        composer = page.locator(".composer")
        original_height = composer.bounding_box()["height"]
        for label in ("compact", "grown"):
            if label == "grown":
                page.locator(".composer__ta").fill("\n".join(["Draft line"] * 9))
                assert composer.bounding_box()["height"] > original_height
                page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            first.evaluate("(node) => node.focus({preventScroll: true})")
            second.evaluate("""node => {
                const sc = document.querySelector('.content');
                const cover = sc.querySelector('.composer').getBoundingClientRect().top;
                // Put the next control under the sticky composer, but
                // still inside the browser's raw scrollport.
                sc.scrollTop += node.getBoundingClientRect().bottom - cover - 14;
            }""")
            before = second.bounding_box()
            assert before["y"] + before["height"] > composer.bounding_box()["y"]

            # Check each real Tab, not a programmatic scrollIntoView call.
            for step in range(6):
                page.keyboard.press("Tab")
                if step == 0:
                    expect(second).to_be_focused()
                r = bounds(page)
                assert r["isRow"] and r["top"] >= r["min"] - 1 and r["bottom"] <= r["max"] + 1, r
                if label == "grown" and step == 0:
                    shots = Path("shots/chat-focus")
                    shots.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(shots / f"{width}-{theme}.png"))
            # Reverse navigation starts with the next target partially
            # clipped at the top of the scrollport, under the header edge.
            second.evaluate("(node) => node.focus({preventScroll: true})")
            first.evaluate("""node => {
                const sc = node.closest('.content');
                sc.scrollTop += node.getBoundingClientRect().top - sc.getBoundingClientRect().top + 6;
            }""")
            page.keyboard.press("Shift+Tab")
            expect(first).to_be_focused()
            r = bounds(page)
            assert r["top"] >= r["min"] - 1 and r["bottom"] <= r["max"] + 1, r
            padding = page.locator(".content").evaluate(
                "(node) => parseFloat(getComputedStyle(node).scrollPaddingBlockEnd)")
            assert padding >= composer.bounding_box()["height"]
            print(f"PASS {width}px {theme} {label} composer: Tab and Shift+Tab clear header and composer")

        page.goto(env.base + "/#settings")
        page.locator("#settings-llm-endpoint").wait_for()
        assert page.locator(".content").evaluate(
            "(node) => !node.style.getPropertyValue('--chat-composer-height')")
        print(f"PASS {width}px {theme}: non-chat view releases composer spacing")
    finally:
        ctx.close()


def main():
    env = Env(seed=seed).start()
    failed = False
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width in (375, 1280):
                for theme in ("light", "dark"):
                    try:
                        verify(env, browser, width, theme)
                    except AssertionError as exc:
                        print(f"FAIL {width}px {theme} focus clearance: {exc}")
                        failed = True
    finally:
        env.stop()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
