"""Unsupported transcript events are neutral, accessible and logged once per page."""
from journey_kit import Env
from playwright.sync_api import expect, sync_playwright

TYPES = ("future_widget", "second_future_widget", "future_widget")


def seed(store, uid, chat_id):
    store.claim_greeting(uid)
    for kind in TYPES:
        store.events_append(chat_id, kind, {})


def main():
    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(service_workers="block")
            page.context.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
            warnings = []

            def read_console(message):
                if message.type == "warning" and message.text.startswith("Unsupported chat event:"):
                    warnings.append(message.text)

            page.on("console", read_console)
            page.goto(env.base)
            seqs = [e["seq"] for e in env.store.events_after(env.chat, 0) if e["type"] in TYPES]
            rows = page.locator(", ".join(f'.chat__inner [data-event-seq="{seq}"]' for seq in seqs))
            expect(rows).to_have_count(len(TYPES))
            for row, kind in zip(rows.all(), TYPES, strict=True):
                expect(row.get_by_text("Unsupported event", exact=True)).to_be_visible()
                assert kind not in row.inner_text()
                expect(row).to_have_attribute("title", kind)
                expect(row.locator(".copybtn")).to_have_count(0)
            print("PASS neutral label, raw type confined to tooltip, no copy button")

            row = rows.first
            timestamp = row.locator("time")
            expect(timestamp).to_be_hidden()
            row.hover()
            expect(timestamp).to_be_visible()
            page.mouse.move(0, 0)
            expect(timestamp).to_be_hidden()
            row.focus()
            expect(row).to_be_focused()
            expect(timestamp).to_be_visible()
            print("PASS timestamp visible on hover or keyboard focus")

            page.evaluate("renderChat()")
            expect(rows).to_have_count(len(TYPES))
            assert warnings == [
                "Unsupported chat event: 1",
                "Unsupported chat event: 2",
            ], warnings
            page.reload()
            expect(rows).to_have_count(len(TYPES))
            assert len(warnings) == 4, warnings
            assert warnings[2:] == warnings[:2]
            print("PASS one numeric-only warning per type across rerenders, reset on new page")

            missing_time = page.evaluate("""() => {
                const row = renderEvent({type: 'future_widget'});
                return {tabIndex: row.tabIndex, title: row.title, hasTime: !!row.querySelector('time')};
            }""")
            assert missing_time == {"tabIndex": 0, "title": "future_widget", "hasTime": False}
            print("PASS unknown row is keyboard reachable even without a timestamp")

            browser.close()
    finally:
        env.stop()


if __name__ == "__main__":
    main()
