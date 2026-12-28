"""Exercise the reload handoff in Chromium with the app's user agent."""
from playwright.sync_api import expect, sync_playwright

from journey_kit import Env


def check(browser, env, app):
    options = {"user_agent": "TroubadourAndroid/abc123"} if app else {}
    ctx = browser.new_context(service_workers="block", **options)
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base, wait_until="domcontentloaded")
        box = page.locator(".composer__ta")
        expect(box).to_be_visible()
        message = "A draft\nwith café & <text>"
        box.fill(message)
        page.reload(wait_until="domcontentloaded")
        # #243: an unsent draft survives a reload in a browser as well as the app
        expect(box).to_have_value(message)
        print("PASS", "app restores text" if app else "browser restores text")
        if not app:
            return
        assert page.evaluate("sessionStorage.getItem('tb-reload-draft')") is None
        box.fill("")  # #243 keeps a draft per chat: leave only the next one
        # Force a non-default chat. A fallback to the first chat would misplace the draft.
        original = page.evaluate("state.chatId")
        page.locator(".sidebar__new").click()
        page.wait_for_function("id => state.chatId !== id", arg=original)
        side = page.evaluate("state.chatId")
        box.fill(message)
        loading = []

        def observe(route):
            loading.append(page.get_by_role("status", name="Loading chats").is_visible())
            route.continue_()

        page.route("**/api/chats", observe, times=1)
        page.reload(wait_until="domcontentloaded")
        expect(box).to_have_value(message)
        assert loading == [True] and page.evaluate("state.chatId") == side
        print("PASS loading indicator and non-default chat")
        box.fill("")
        page.reload(wait_until="domcontentloaded")
        expect(box).to_have_value("")
        print("PASS cleared text stays cleared")
        for kind in ("account", "chat"):
            box.fill(message)
            page.evaluate("""kind => addEventListener('pagehide', () => {
                // drop the web draft (#243) so only the app handoff is on test
                sessionStorage.removeItem('tb-chat-drafts');
                const key = 'tb-reload-draft';
                const record = JSON.parse(sessionStorage.getItem(key));
                if (kind === 'account') record.who = 'other@example.invalid';
                else record.chatId = 999999;
                sessionStorage.setItem(key, JSON.stringify(record));
            })""", kind)
            page.reload(wait_until="domcontentloaded")
            expect(box).to_have_value("")
            assert page.evaluate("sessionStorage.getItem('tb-reload-draft')") is None
            print("PASS discarded draft for wrong", kind)
    finally:
        ctx.close()


if __name__ == "__main__":
    env = Env()
    try:
        env.start()
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                check(browser, env, False)
                check(browser, env, True)
            finally:
                browser.close()
    finally:
        env.stop()
