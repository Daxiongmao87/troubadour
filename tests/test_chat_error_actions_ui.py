"""An error's structured action, not its text, owns Settings navigation."""
from journey_kit import Env
from playwright.sync_api import expect, sync_playwright


def seed(store, uid, chat):
    store.claim_greeting(uid)
    store.events_append(chat, "error", {"text": "Settings import was skipped."})
    store.events_append(chat, "error", {"text": "A model is required.", "action": "settings"})
    store.events_append(chat, "error", {"text": "Settings are unchanged.", "action": "unknown"})


def main():
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(service_workers="block")
            page.context.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
            page.goto(env.base)
            errors = page.locator(".bubble--error")
            unsupported = errors.filter(has_text="Settings are unchanged.")
            missing = errors.filter(has_text="Settings import was skipped.")
            actionable = errors.filter(has_text="A model is required.")
            for row in (unsupported, missing):
                expect(row).to_be_visible()
                expect(row.get_by_role("button", name="Open Settings")).to_have_count(0)
            expect(actionable.get_by_role("button", name="Open Settings")).to_be_visible()
            print("PASS plain and unknown actions do not navigate; explicit action works without matching text")

            reply = page.request.put(f"{env.base}/api/settings", data={"base_url": "", "model": ""})
            assert reply.ok
            page.wait_for_function("state.ws && state.ws.readyState === WebSocket.OPEN")
            page.evaluate("""() => state.ws.send(JSON.stringify({
                type: 'user_message', text: 'Check the model configuration'
            }))""")
            emitted = errors.filter(has_text="set the LLM base URL and model in Settings")
            action = emitted.get_by_role("button", name="Open Settings")
            expect(action).to_be_visible()
            history = page.request.get(f"{env.base}/api/chats/{env.chat}/events").json()
            assert any(r["type"] == "error" and r["payload"].get("action") == "settings"
                       and "LLM base URL" in r["payload"].get("text", "") for r in history)
            action.click()
            page.wait_for_function("state.view === 'settings'")
            print("PASS real server error includes the structured action and opens Settings")
            browser.close()
    finally:
        env.stop()


if __name__ == "__main__":
    main()
