"""#458: heading navigation and a single finished-reply live update."""
from journey_kit import Env
from playwright.sync_api import sync_playwright


def seed(store, uid, chat):
    store.claim_greeting(uid)
    store.events_append(chat, "user_message", {"text": "Earlier question."})
    store.events_append(chat, "assistant_message", {"text": "Earlier answer."})
    store.events_append(chat, "notice", {"title": "Earlier update", "text": "Done."})


ANSWER = "A streamed reply is available when the assistant finishes. " * 5
env = Env(seed=seed, steps=[{"content": ANSWER}] * 2,
          chunk=16, stream_delay=0.10).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(service_workers="block")
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        page.add_init_script("""(() => {
          window.announcements = [];
          new MutationObserver(records => {
            for (const record of records) {
              if (!record.target.matches?.('.chat__announcer')) continue;
              for (const node of record.addedNodes) {
                if (node.textContent) window.announcements.push(node.textContent);
              }
            }
          }).observe(document, {subtree: true, childList: true});
        })()""")
        page.goto(env.base, wait_until="networkidle")
        transcript = page.locator(".chat__inner")
        transcript.get_by_text("Earlier answer.", exact=True).wait_for()
        assert transcript.get_by_role("heading", level=3).all_text_contents() == [
            "Your message", "Assistant reply"]
        assert transcript.locator(".bubble--user > :first-child").text_content() == "Your message"
        assert transcript.locator(".bubble--agent > :first-child").text_content() == "Assistant reply"
        assert not transcript.locator('[aria-live], [role="status"], [role="log"]').count()
        live = page.locator(".chat__announcer[aria-live=polite][aria-atomic=true]")
        assert live.count() == 1 and live.text_content() == ""
        ax = ctx.new_cdp_session(page).send("Accessibility.getFullAXTree")
        names = [n.get("name", {}).get("value") for n in ax["nodes"]
                 if n.get("role", {}).get("value") == "heading" and not n.get("ignored")]
        assert "Your message" in names and "Assistant reply" in names
        print("PASS headings are visible to accessibility APIs and history stays silent")
        for number in range(1, 3):
            box = page.locator(".composer__ta")
            box.fill(f"Question {number}.")
            box.press("Enter")
            transcript.locator(".bubble--stream").wait_for()
            assert page.evaluate("announcements.length") == number - 1
            page.wait_for_function("n => announcements.length === n", arg=number)
            assert transcript.get_by_role("heading", name="Assistant reply").count() == 1 + number
        assert page.evaluate("announcements") == ["Assistant reply ready."] * 2
        print("PASS each completed reply announces once, including consecutive identical replies")
        page.reload(wait_until="networkidle")
        assert transcript.get_by_role("heading", name="Assistant reply").count() == 3
        assert live.text_content() == "" and page.evaluate("announcements") == []
        # Force a real WebSocket catch-up with a newly stored, unseen reply.
        page.evaluate("disconnectWs()")
        env.store.events_append(env.chat, "assistant_message", {"text": "Replayed reply."})
        page.evaluate("connectWs({resume: true})")
        transcript.get_by_text("Replayed reply.", exact=True).wait_for()
        assert page.evaluate("announcements") == [] and live.text_content() == ""
        print("PASS reload and socket catch-up do not re-announce saved replies")
        browser.close()
finally:
    env.stop()
