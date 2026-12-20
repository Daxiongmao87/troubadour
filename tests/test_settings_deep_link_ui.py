"""J13-E26 browser-side Settings hand-off regression (#493)."""
import time
from pathlib import Path
from urllib.parse import quote

from journey_kit import Env
from playwright.sync_api import expect, sync_playwright


def verify(env, browser, width, theme):
    ctx = browser.new_context(viewport={"width": width, "height": 800}, service_workers="block")
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}');")
        page = ctx.new_page()
        page.route("**/api/android", lambda r: r.fulfill(json={
            "available": True, "version": "0.1.0", "url": "/android/troubadour.apk",
        }))
        page.goto(env.base + "/#settings")
        content = page.locator(".content")
        link = page.get_by_role("link", name="Open the app", exact=True)
        link.wait_for()
        content.evaluate("(node) => node.scrollTop = 180")
        page.wait_for_function("() => state.tabScroll.settings === 180")

        # A response arriving after the old 80 ms fallback must behave like
        # a fast one. Only latency is injected; the server supplies Settings.
        def delayed_response(route):
            response = route.fetch()
            time.sleep(0.25)
            route.fulfill(response=response)

        page.route("**/api/settings", delayed_response)
        page.route("**/api/notifications/preferences", delayed_response)
        page.goto(env.base + "/#settings/android-app")
        page.wait_for_function("() => state.pendingSettingsSection === null && !location.hash")
        link.wait_for()
        page.locator("#settings-notifications input[type=checkbox]").first.wait_for(state="attached")
        expect(link).to_be_in_viewport(timeout=2000)
        expect(page.get_by_role("heading", name="Android app", exact=True)).to_be_focused()
        assert link.evaluate("""(anchor) => {
            const r = anchor.getBoundingClientRect();
            return anchor.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
        }"""), "the hand-off link is obscured"
        shots = Path("shots/settings-deep-link")
        shots.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(shots / f"{width}-{theme}.png"))
        expect(link).to_have_attribute("href", "troubadour://connect?server=" + quote(env.base, safe=""))
        print(f"PASS {width}px {theme} delayed Android app deep link takes precedence over saved Settings scroll")

        # A trusted keyboard move releases the anchor. Another late layout
        # change below the viewport must not pull the reader back to Android.
        page.keyboard.press("Home")
        page.wait_for_function("() => document.querySelector('.content').scrollTop === 0")
        page.evaluate("""async () => {
            const spacer = document.createElement('div');
            spacer.style.height = '100px';
            document.querySelector('#settings-notifications').append(spacer);
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        }""")
        assert content.evaluate("(node) => node.scrollTop") == 0

        # Ordinary re-entry, with no explicit target, keeps the saved scroll.
        content.evaluate("(node) => node.scrollTop = 180")
        page.wait_for_function("() => state.tabScroll.settings === 180")
        page.goto(env.base + "/#chat")
        page.locator(".composer__ta").wait_for()
        page.goto(env.base + "/#settings")
        link.wait_for()
        assert content.evaluate("(node) => node.scrollTop") == 180
        print(f"PASS {width}px {theme} keyboard movement releases the link anchor and ordinary navigation restores scroll")
    finally:
        ctx.close()


def main():
    env = Env(seed=lambda store, uid, cid: store.claim_greeting(uid)).start()
    failed = False
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width in (375, 1280):
                for theme in ("light", "dark"):
                    try:
                        verify(env, browser, width, theme)
                    except AssertionError as exc:
                        print(f"FAIL {width}px {theme} Settings deep link: {exc}")
                        failed = True
    finally:
        env.stop()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
