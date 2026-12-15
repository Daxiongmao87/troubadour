"""Check the sidebar dot before and after a focused return to chat (#146)."""
from pathlib import Path
import os

from journey_kit import Env
from playwright.sync_api import sync_playwright


def main():
    out = Path(os.environ.get("TB_SHOT_DIR", Path(__file__).resolve().parents[1] / "shots" / "reply-cursor"))
    out.mkdir(parents=True, exist_ok=True)
    env = Env().start()
    try:
        store, uid = env.store, env.uid
        store.claim_greeting(uid)
        chat = store.assistant_chat(uid)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for width, height in [(1280, 800), (375, 812)]:
                msg = store.events_append(chat, "assistant_message", {"text": "The report is ready."})
                action = store.events_append(chat, "card_action", {"action": "dismiss"})
                page = browser.new_page(viewport=dict(width=width, height=height))
                page.context.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
                page.add_init_script("""window.awake = false;
                    Object.defineProperty(document, 'hidden', {get: () => !window.awake});
                    document.hasFocus = () => true;""")
                page.goto(env.base)
                page.locator(f'[data-event-seq="{msg["seq"]}"]').wait_for()
                page.wait_for_function("n => maxSeq(state.chatId) === n && !filling", arg=action["seq"])
                badge = page.locator(f'.thread[data-chat-id="{chat}"] .thread__unread')
                if width == 375:
                    page.locator(".hamburger").click()
                badge.wait_for()
                page.screenshot(path=out / f"{width}-unread.png", animations="disabled")
                if width == 375:
                    page.locator(".sidebar__scrim").click(position={"x": 365, "y": 200})
                read = f"{env.base}/api/chats/{chat}/read?through={msg['seq']}"
                with page.expect_response(lambda r: r.url == read and r.ok):
                    page.evaluate("awake = true; document.dispatchEvent(new Event('visibilitychange'))")
                if width == 375:
                    page.locator(".hamburger").click()
                page.screenshot(path=out / f"{width}-read.png", animations="disabled")
                assert not badge.count()
                print("PASS", width, "returning clears the badge despite a later card action")
                page.close()
            browser.close()
    finally:
        env.stop()


if __name__ == "__main__":
    main()
