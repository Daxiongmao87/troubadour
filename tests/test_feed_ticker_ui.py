"""GitHub #17: an opt-in, accessible ticker focuses its unread post."""

from pathlib import Path
import time

from journey_kit import Env
from playwright.sync_api import sync_playwright


def seed(store, uid, chat_id):
    """One page of unseen posts and controls that must stay out."""
    for i in range(8):
        store.feed_add(uid, "post",
                       f"Unread headline {i} with a longer descriptive title",
                       "A verified detail.", sources=[{"url": "https://example.test/news"}])
    store.feed_add(uid, "post", "Seen headline", "", seen=True)
    removed = store.feed_add(uid, "post", "Dismissed headline", "")
    store.feed_set_dismissed(uid, removed["id"], True)
    store.feed_add(uid, "post", "Held headline", "", deliver_at=time.time() + 900)
    store.claim_greeting(uid)


def check(browser, width, theme, reduced):
    """Drive Settings, keyboard selection, and collapse when read."""
    env = Env(seed=seed).start()
    ctx = browser.new_context(viewport={"width": width, "height": 812},
        reduced_motion="reduce" if reduced else "no-preference", service_workers="block")
    ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
    ctx.add_init_script(f"localStorage.setItem('tb-theme', '{theme}')")
    page = ctx.new_page()
    try:
        page.goto(env.base)
        page.locator(".header").wait_for()
        strip = page.locator(".feed-ticker")
        assert not strip.count()
        if width == 375:
            page.get_by_role("button", name="Open the chat list").click()
        page.get_by_role("button", name="Settings", exact=True).click()
        checkbox = page.get_by_role("checkbox", name="Scrolling headlines")
        checkbox.locator("..").click()
        strip.wait_for()
        assert page.locator(".header + .feed-ticker").count() == 1
        assert strip.get_by_role("list").get_by_role("listitem").count() == 8
        assert not strip.get_by_role("marquee").count()
        assert page.evaluate("document.documentElement.scrollWidth") == width
        page.reload()
        strip.wait_for()
        assert page.get_by_role("checkbox", name="Scrolling headlines").is_checked()
        scroller = strip.locator(".feed-ticker__scroll")
        page.mouse.move(0, 0)
        if reduced:
            page.wait_for_timeout(360)
            assert scroller.evaluate("el => el.scrollLeft") == 0
        else:
            page.wait_for_function("() => document.querySelector('.feed-ticker__scroll').scrollLeft > 5")
        headline = strip.get_by_role("button", name="Unread headline 7", exact=False)
        headline.focus()
        position = scroller.evaluate("el => el.scrollLeft")
        page.wait_for_timeout(300)
        assert scroller.evaluate("el => el.scrollLeft") == position
        page.screenshot(path=f"shots/feed-ticker-{width}-{theme}-enabled.png")
        item_id = headline.get_attribute("data-feed-id")
        with page.expect_response(lambda r: r.url.endswith(f"/api/feed/{item_id}/seen")):
            page.keyboard.press("Enter")
        row = page.locator(f".feed-list [data-id='{item_id}']")
        row.wait_for()
        assert row.evaluate("el => document.activeElement === el")
        assert page.locator('[data-tab="feed"]').get_attribute("aria-current") == "page"
        page.screenshot(path=f"shots/feed-ticker-{width}-{theme}-focused.png")
        for item in env.store.feed_list(env.uid, unread_only=True):
            env.store.feed_mark_seen(env.uid, item["id"])
        page.evaluate("refreshFeedBadge()")
        strip.wait_for(state="detached")
        print(f"PASS {width}px {theme}: persisted opt-in, motion policy, keyboard focus and collapse")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    Path("shots").mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        check(browser, 1280, "light", False)
        check(browser, 375, "dark", True)
        browser.close()
