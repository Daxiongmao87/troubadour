"""An in-flight busy snapshot must not undo the live stop frame (#191)."""
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright


def seed(store, uid, chat):
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 32768})


def run(browser, width, dark):
    env = Env(seed=seed, steps=[{"content": "Partial reply. " * 100}],
              stream_delay=0.1, chunk=14).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812},
                              service_workers="block", color_scheme="dark" if dark else "light")
    try:
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base, wait_until="networkidle")
        page.evaluate("dark => setTheme(dark)", dark)
        assert page.evaluate("""() => {
          const before = busyFrames.size;
          for (const bad of ["constructor", "__proto__", "3.1", -1, 0, null, true, {}, []]) {
            liveBusy(bad, true);
          }
          return before === busyFrames.size && !Object.hasOwn(state.busy, "constructor");
        }"""), "invalid chat ID changed composer state"
        box = page.locator(".composer__ta")
        box.fill("Start long answer")
        box.press("Enter")
        page.locator(".bubble--stream", has_text="Partial").wait_for()
        # Hold a genuine GET /api/chats result in the browser until the
        # same socket has seen Stopped. No model or server state is forged.
        page.evaluate("""() => {
          const original = api;
          const release = new Promise(resolve => window.resumeList = resolve);
          api = async (...args) => {
            const rows = await original(...args);
            if (args[0] === '/api/chats') {
              window.capturedBusy = rows.some(c => c.id === state.chatId && c.busy);
              api = original;
              await release;
            }
            return rows;
          };
          window.pendingList = loadChats().then(() => state.refreshSend());
        }""")
        page.wait_for_function("() => window.capturedBusy === true")
        page.get_by_role("button", name="Stop the running turn").click()
        page.wait_for_function("""() => state.events.some(e =>
          e.type === 'assistant_message' && e.payload.text === 'Stopped.')""")
        page.evaluate("async () => { resumeList(); await pendingList; }")
        assert page.evaluate("!state.busy[state.chatId]"), "stale list restored busy"
        assert page.locator(".composer__send:not(.composer__stop)").is_visible()
        assert page.get_by_text("Partial reply", exact=True).is_visible()
        shots = Path(__file__).resolve().parents[1] / "shots"
        shots.mkdir(exist_ok=True)
        page.screenshot(path=shots / f"stopped-{width}-{dark}.png")
        print("PASS", width, dark, "delayed busy snapshot after Stop, partial preserved")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for w in (375, 1280):
            for theme in (False, True):
                run(browser, w, theme)
        browser.close()
