"""GitHub #17: an opt-in, accessible ticker focuses its unread post, lives in
Proactive + Feed (not Appearance), and supports configurable headline length."""

from pathlib import Path
import time

from journey_kit import Env
from playwright.sync_api import sync_playwright

LONG_TITLE = "Unread headline 7 with a much longer descriptive title that exceeds forty characters"


def seed(store, uid, chat_id):
    """One page of unseen posts and controls that must stay out."""
    for i in range(7):
        store.feed_add(uid, "post",
                       f"Unread headline {i} with a longer descriptive title",
                       "A verified detail.", sources=[{"url": "https://example.test/news"}])
    store.feed_add(uid, "post", LONG_TITLE,
                   "A verified detail.", sources=[{"url": "https://example.test/news"}])
    store.feed_add(uid, "post", "Seen headline", "", seen=True)
    removed = store.feed_add(uid, "post", "Dismissed headline", "")
    store.feed_set_dismissed(uid, removed["id"], True)
    store.feed_add(uid, "post", "Held headline", "", deliver_at=time.time() + 900)
    store.claim_greeting(uid)


def check(browser, width, theme, reduced):
    """Drive Settings (Proactive), Feed tab controls, length config, and focus."""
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
        page.locator(".settings-proactive").wait_for()
        # Opt-in & length controls belong in Proactive, not Appearance.
        proactive = page.locator(".settings-proactive")
        appearance = page.locator("#settings-appearance")
        assert appearance.get_by_role("checkbox", name="Scrolling headlines").count() == 0
        checkbox = proactive.get_by_role("checkbox", name="Scrolling headlines")
        chars_in = proactive.get_by_label("Headline max length")
        assert checkbox.count() == 1 and chars_in.count() == 1
        checkbox.locator("..").click()
        strip.wait_for()
        assert page.locator(".header + .feed-ticker").count() == 1
        assert strip.get_by_role("list").get_by_role("listitem").count() == 8
        assert not strip.get_by_role("marquee").count()
        assert page.evaluate("document.documentElement.scrollWidth") == width

        # Default (0 / blank) renders the full headline without CSS or text truncation.
        full_btn = strip.locator(f'button[title="{LONG_TITLE}"]')
        assert full_btn.inner_text() == LONG_TITLE, full_btn.inner_text()
        assert full_btn.evaluate("el => getComputedStyle(el).maxWidth") == "none"

        # Configure truncation length to 24 chars and verify persistence across reload.
        chars_in.fill("24")
        chars_in.dispatch_event("change")
        page.wait_for_function(
            """(title) => {
                const b = document.querySelector(`.feed-ticker__item[title="${title}"]`);
                return b && b.textContent.length <= 24 && b.textContent.endsWith('…');
            }""",
            arg=LONG_TITLE,
        )
        page.reload()
        strip.wait_for()
        assert page.locator(".settings-proactive").get_by_role("checkbox", name="Scrolling headlines").is_checked()
        assert page.locator(".settings-proactive").get_by_label("Headline max length").input_value() == "24"
        short_btn = strip.locator(f'button[title="{LONG_TITLE}"]')
        assert len(short_btn.inner_text()) <= 24 and short_btn.inner_text().endswith("…")

        # Validate invalid bounds rejected with 400.
        bad = page.evaluate("""async () => {
            const r1 = await fetch('/api/settings', {
                method: 'PUT', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({scrolling_headlines_chars: -5})
            });
            const r2 = await fetch('/api/settings', {
                method: 'PUT', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({scrolling_headlines_chars: 999})
            });
            return [r1.status, r2.status];
        }""")
        assert bad == [400, 400], bad

        # Clear length back to 0 (full headline) and test scroll + keyboard focus.
        page.locator(".settings-proactive").get_by_label("Headline max length").fill("0")
        page.locator(".settings-proactive").get_by_label("Headline max length").dispatch_event("change")
        page.wait_for_function(
            """(title) => {
                const b = document.querySelector(`.feed-ticker__item[title="${title}"]`);
                return b && b.textContent === title;
            }""",
            arg=LONG_TITLE,
        )

        scroller = strip.locator(".feed-ticker__scroll")
        page.mouse.move(0, 0)
        if reduced:
            page.wait_for_timeout(360)
            assert scroller.evaluate("el => el.scrollLeft") == 0
        else:
            page.wait_for_function("() => document.querySelector('.feed-ticker__scroll').scrollLeft > 5")
        headline = strip.locator(f'button[title="{LONG_TITLE}"]')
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

        # Feed tab itself also exposes the ticker toggle and length input.
        feed_prefs = page.locator(".feed-ticker-prefs")
        assert feed_prefs.get_by_role("checkbox", name="Scrolling headlines").is_checked()
        feed_chars = feed_prefs.get_by_label("Headline max length")
        feed_chars.fill("30")
        feed_chars.dispatch_event("change")
        page.wait_for_function(
            "() => [...document.querySelectorAll('.feed-ticker__item')].every(b => b.textContent.length <= 30)"
        )
        page.screenshot(path=f"shots/feed-ticker-{width}-{theme}-focused.png")

        for item in env.store.feed_list(env.uid, unread_only=True):
            env.store.feed_mark_seen(env.uid, item["id"])
        page.evaluate("refreshFeedBadge()")
        strip.wait_for(state="detached")
        print(f"PASS {width}px {theme}: proactive+feed controls, configurable length, motion, focus and collapse")
    finally:
        ctx.close()
        env.stop()


def check_login_ticker(browser):
    """Signing in via the login form immediately paints the ticker without a reload."""
    def seed_enabled(store, uid, chat_id):
        seed(store, uid, chat_id)
        store.settings_put(uid, {"scrolling_headlines": True, "scrolling_headlines_chars": 28})

    env = Env(seed=seed_enabled).start()
    ctx = browser.new_context(viewport={"width": 375, "height": 812},
                              service_workers="block")
    page = ctx.new_page()
    try:
        page.goto(env.base, wait_until="networkidle")
        page.fill('input[type="email"]', env.email)
        page.fill('input[type="password"]', env.password)
        page.click('button[type="submit"]')
        page.locator(".feed-ticker").wait_for(timeout=6000)
        assert page.locator(".feed-ticker__item").count() == 8
        short = page.locator(f'.feed-ticker__item[title="{LONG_TITLE}"]').inner_text()
        assert len(short) <= 28 and short.endswith("…"), short
        print("PASS 375px sign-in: ticker paints immediately with configured length after login")
    finally:
        ctx.close()
        env.stop()


if __name__ == "__main__":
    Path("shots").mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        check(browser, 1280, "light", False)
        check(browser, 375, "dark", True)
        check_login_ticker(browser)
        browser.close()
