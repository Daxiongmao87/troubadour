"""A stale chat list must not hide the terminal error after a prose tool call (#191)."""
from playwright.sync_api import sync_playwright

from journey_kit import Env

PSEUDO = '<tool_call>\n<function=chat.list>\n</tool_call>'


def seed(store, uid, chat):
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})


def check(browser, width):
    steps = [{"content": PSEUDO}, {"content": PSEUDO}, {"content": "Recovered."}]
    env = Env(seed=seed, steps=steps, stream_delay=0.04, chunk=2).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812}, service_workers="block")
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base, wait_until="networkidle")
        box = page.locator(".composer__ta")
        box.fill("List chats")
        box.press("Enter")
        page.locator(".composer__stop").wait_for()
        page.evaluate("""() => {
            const original = api;
            const release = new Promise(resolve => window.releaseList = resolve);
            api = async (...args) => {
                if (args[0] !== '/api/chats') return original(...args);
                api = original;
                const rows = await original(...args);
                window.wasBusy = rows.some(c => c.id === state.chatId && c.busy);
                await release;
                return rows;
            };
            window.pendingList = loadChats().then(() => state.refreshSend());
        }""")
        page.wait_for_function("() => window.wasBusy !== undefined")
        assert page.evaluate("window.wasBusy"), "fixture missed the running turn"
        page.locator(".bubble--error", has_text="tool call as plain text").wait_for()
        page.wait_for_function("() => !state.busy[state.chatId]")
        rows = env.store.events_after(env.chat, 0)
        assert rows[-1]["type"] == "error" and PSEUDO in rows[-1]["payload"]["model_text"]
        assert not any(row["type"] == "tool_call" for row in rows)
        page.evaluate("async () => { releaseList(); await pendingList; }")
        assert page.evaluate("!state.busy[state.chatId]"), "old list restored busy after refusal"
        assert page.locator(".composer__send:not(.composer__stop)").is_visible()
        box.fill("Continue")
        box.press("Enter")
        page.locator(".bubble--agent", has_text="Recovered.").wait_for()
        print("PASS", width, "terminal refusal survives an older list and next send works")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            check(browser, width)
        browser.close()
