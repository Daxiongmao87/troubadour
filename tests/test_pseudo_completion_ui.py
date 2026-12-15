"""A repeated text tool call must end the turn and return control to the user."""
from journey_kit import Env
from playwright.sync_api import sync_playwright

PSEUDO = '<tool_call>\n<function=chat.list>\n</tool_call>'


def seed(store, uid, chat):
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})


def check(label, ok):
    print("PASS" if ok else "FAIL", label)
    assert ok, label


def run(browser, width):
    env = Env(seed=seed, steps=[{"content": PSEUDO}, {"content": PSEUDO},
                               {"content": "Recovered."}], stream_delay=0.04, chunk=2).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812}, service_workers="block")
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base)
        box = page.locator(".composer__ta")
        box.fill("List chats")
        box.press("Enter")
        page.locator(".composer__stop").wait_for()
        failure = page.locator(".bubble--error").filter(has_text="tool call as plain text")
        failure.wait_for()
        page.wait_for_function("() => !state.busy[state.chatId]")
        check(f"{width} composer leaves Stop mode", page.locator(".composer__send:not(.composer__stop)").is_visible())
        rows = env.store.events_after(env.chat, 0)
        check(f"{width} terminal error retains the model text", rows[-1]["type"] == "error"
              and PSEUDO in rows[-1]["payload"]["model_text"])
        check(f"{width} no prose call executed", not any(r["type"] == "tool_call" for r in rows))
        page.reload()
        failure.wait_for()
        check(f"{width} reload remains idle", page.evaluate("!state.busy[state.chatId]"))
        box.fill("Continue")
        box.press("Enter")
        page.locator(".bubble--agent", has_text="Recovered.").wait_for()
        check(f"{width} next message gets the third scripted response", failure.count() == 1)
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            run(browser, width)
        browser.close()
