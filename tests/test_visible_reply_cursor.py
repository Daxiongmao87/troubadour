"""A focus acknowledgement cannot consume a future reply (#146)."""
import time

from journey_kit import Env
from playwright.sync_api import sync_playwright


def main():
    env = Env().start()
    try:
        s, uid = env.store, env.uid
        s.claim_greeting(uid)
        chat = s.assistant_chat(uid)
        since = time.time() - 1
        phone = env.session()
        browser_session = env.session()

        def reply(text):
            event = s.events_append(chat, "assistant_message", {"text": text})
            s.reply_notice_add(uid, chat, event_id=event["id"], title="Reply ready", body=text)
            return event

        def pending():
            response = phone.get(f"{env.base}/api/notifications", params={"since": since})
            response.raise_for_status()
            return [i["ref_id"] for i in response.json()["items"] if i["title"] == "Reply ready"]

        first = reply("first reply")
        second = reply("second reply")
        read = f"{env.base}/api/chats/{chat}/read"
        browser_session.post(read, params={"through": first["seq"]}).raise_for_status()
        assert pending() == pending() == [second["id"]]
        print("PASS a late first-device read and repeated second-device polling preserve the newer alert")
        for bad in (0, -1, 2**63):
            assert browser_session.post(read, params={"through": bad}).status_code == 400
        assert pending() == [second["id"]]
        print("PASS invalid sequences cannot consume a reply")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context()
            ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
            page = ctx.new_page()
            page.add_init_script("""window.awake = false;
                Object.defineProperty(document, 'hidden', {get: () => !window.awake});
                document.hasFocus = () => !!window.inFocus;""")
            page.goto(env.base)
            page.get_by_text("second reply", exact=True).first.wait_for()
            page.reload()
            page.get_by_text("second reply", exact=True).first.wait_for()
            assert pending() == [second["id"]]
            print("PASS hidden replay and reconnect leave the alert pending")
            page.evaluate("awake = true; document.dispatchEvent(new Event('visibilitychange'))")
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            assert pending() == [second["id"]]
            print("PASS a visible but unfocused tab does not acknowledge a reply")
            with page.expect_response(lambda r: r.url.startswith(read) and r.ok):
                page.evaluate("inFocus = true; dispatchEvent(new Event('focus'))")
            assert not pending()
            print("PASS focused rendering suppresses the matching phone alert")
            page.evaluate("awake = false; document.dispatchEvent(new Event('visibilitychange'))")
            hidden = reply("hidden reply")
            page.evaluate("ev => handleEvent(ev)", hidden)
            page.get_by_text("hidden reply", exact=True).first.wait_for()
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            assert pending() == [hidden["id"]]
            with page.expect_response(lambda r: r.url == read + "?through=" + str(hidden["seq"]) and r.ok):
                page.evaluate("awake = true; document.dispatchEvent(new Event('visibilitychange'))")
            assert not pending()
            print("PASS visibility alone acknowledges an already focused rendered reply")
            visible = reply("visible reply")
            status = s.events_append(chat, "status", {"text": "done"})
            with page.expect_response(lambda r: r.url == read + "?through=" + str(visible["seq"]) and r.ok):
                page.evaluate("""([reply, status]) => {
                    state.chats.find(c => c.id === state.chatId).unread = true;
                    handleEvent(reply);
                    handleEvent(status);
                    document.querySelector('[data-event-seq="' + status.seq + '"]').hidden = true;
                    document.querySelector('[data-event-seq="' + status.seq + '"]').style.display = 'none';
                }""", [visible, status])
            assert page.evaluate("maxSeq(state.chatId)") == status["seq"]
            assert not page.evaluate("state.chats.find(c => c.id === state.chatId).unread")
            assert not pending()
            print("PASS a later status in memory does not keep the visible reply badge lit")
            third = reply("third reply")
            fourth = reply("fourth reply")
            with page.expect_response(lambda r: r.url == read + "?through=" + str(fourth["seq"]) and r.ok):
                page.evaluate("events => events.forEach(handleEvent)", [third, fourth])
            assert not pending()
            print("PASS two immediate replies both advance the cursor")
            browser_session.post(read, params={"through": first["seq"]}).raise_for_status()
            assert not pending()
            print("PASS a stale read cannot rewind another device")
            page.evaluate("""() => {
                const pad = document.createElement('div');
                pad.style.height = '200vh';
                document.querySelector('.chat__inner').append(pad);
                document.querySelector('.content').scrollTop = 0;
            }""")
            offscreen = reply("below the fold")
            page.evaluate("""ev => {
                state.chats.find(c => c.id === state.chatId).unread = true;
                handleEvent(ev);
            }""", offscreen)
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            assert pending() == [offscreen["id"]]
            assert page.evaluate("state.chats.find(c => c.id === state.chatId).unread")
            print("PASS an off-screen reply remains unread")
            with page.expect_response(lambda r: r.url == read + "?through=" + str(offscreen["seq"]) and r.ok):
                page.evaluate("document.querySelector('.content').scrollTop = document.querySelector('.content').scrollHeight")
            assert not pending()
            assert not page.evaluate("state.chats.find(c => c.id === state.chatId).unread")
            print("PASS scrolling to the new reply acknowledges it")
            browser.close()
    finally:
        env.stop()


if __name__ == "__main__":
    main()
