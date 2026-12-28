"""GitHub #17: an opt-in, accessible ticker focuses its unread post, lives in
Proactive + Feed (not Appearance), and supports configurable headline length."""

from pathlib import Path
import time

from journey_kit import Env
from playwright.sync_api import sync_playwright

LONG_TITLE = "Unread headline 7 with a much longer descriptive title that exceeds forty characters"

# The empty day input says "Unlimited" through its placeholder; a control
# narrower than its own placeholder shows a clipped word ("Unlimi") and
# hides what leaving the field blank means (gh #17 follow-up).
PLACEHOLDER_FIT_JS = """el => {
  const cs = getComputedStyle(el);
  const canvas = document.createElement('canvas').getContext('2d');
  canvas.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
  const text = canvas.measureText(el.placeholder).width;
  // clientWidth, not the CSS box: a number input keeps room for its spin
  // buttons, and the placeholder clips there (seen at 16px in Chromium 159).
  const room = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  return { placeholder: el.placeholder, text: +text.toFixed(2), room: +room.toFixed(2), fits: text <= room };
}"""


def assert_placeholder_fits(locator, where):
    got = locator.evaluate(PLACEHOLDER_FIT_JS)
    assert got["fits"], (
        f"{where}: placeholder {got['placeholder']!r} is clipped "
        f"({got['text']}px > {got['room']}px)")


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


def check_window_and_motion(page, reduced):
    """Drive the real strip's geometry with a deterministic animation clock."""
    assert page.evaluate("""() => {
        const now = Date.parse('2026-12-10T12:00:00Z');
        const check = patch => tickerEligible({kind:'post', created_at: now / 1000, ...patch}, 7, now);
        const old = (now - 7 * 86400000 - 1) / 1000;
        const source = published => ({sources: [{published}]});
        return [check(source('2026-12-03T07:00:00-05:00')),
          check(source('2026-12-03T06:59:59-05:00')), check(source('2026-11-31')),
          check({created_at: old}), check({created_at: null}),
          check({created_at: old, actionable: true}), check({kind:'alert', created_at:old}),
          check({seen_at:1}), check({dismissed_at:1}), check(source('invalid'))];
    }""") == [True, False, True, False, False, True, True, False, False, True]
    if reduced:
        assert page.locator(".feed-ticker__copy").count() == 0
        return
    result = page.evaluate("""() => {
        const real = window.requestAnimationFrame;
        const strip = document.querySelector('.feed-ticker');
        strip.disposeTicker();
        const scroll = strip.querySelector('.feed-ticker__scroll');
        scroll.querySelector('[aria-hidden=true].feed-ticker__list')?.remove();
        const list = scroll.firstElementChild;
        let tick, motion;
        try {
          window.requestAnimationFrame = cb => { tick = cb; return 1; };
          scroll.scrollLeft = 0;
          motion = animateHeadlines(strip, scroll, false);
          const period = list.getBoundingClientRect().width;
          const copy = scroll.lastElementChild;
          if (copy === list || copy.querySelector('button') ||
              Math.abs(copy.getBoundingClientRect().width - period) > 1) return 'bad copy';
          let cycles = 0;
          for (let i = 0; cycles < 3; i++) {
            if (i > 4 * period / 2.8) return 'stopped';
            const before = scroll.scrollLeft;
            tick(100 + i * 100);
            if (!i) continue;
            const delta = scroll.scrollLeft - before;
            if (delta < 0) cycles++;
            if (Math.abs((delta < 0 ? delta + period : delta) - 2.8) > 1.1) return 'jump ' + delta;
          }
          motion.setPause(true);
          scroll.scrollLeft = 30;
          tick(1000000);
          if (scroll.scrollLeft !== 30) return 'pause';
          motion.setPause(false);
          tick(1000100);
          if (scroll.scrollLeft !== 33) return 'manual scroll';
          return 'ok';
        } finally {
          window.requestAnimationFrame = real;
          motion?.dispose();
          scroll.lastElementChild !== list && scroll.lastElementChild.remove();
          const next = animateHeadlines(strip, scroll, false);
          strip.disposeTicker = next.dispose;
        }
    }""")
    assert result == "ok", result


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
        count = proactive.get_by_role("checkbox", name="Show new Feed item count")
        track = count.locator("..").locator(".toggle")
        assert track.count() == 1 and track.is_visible()
        count.scroll_into_view_if_needed()
        page.keyboard.press("Tab")
        count.focus()
        assert track.evaluate("e => getComputedStyle(e).outlineStyle !== 'none'")
        thumb = track.evaluate("e => getComputedStyle(e, '::after').left")
        count.locator("..").screenshot(path=f"shots/feed-count-{width}-{theme}-on.png")
        badge = page.locator('[data-tab="feed"] .tab__badge')
        page.wait_for_function("() => document.querySelector('.tab__badge:not([hidden])') !== null")
        count.locator("..").click()
        page.wait_for_function("() => document.querySelector('[data-tab=feed] .tab__badge').hidden")
        count.locator("..").screenshot(path=f"shots/feed-count-{width}-{theme}-off.png", animations="disabled")
        assert thumb != track.evaluate("e => getComputedStyle(e, '::after').left")
        page.reload()
        count.wait_for()
        assert not count.is_checked()
        count.locator("..").click()
        page.wait_for_function("() => !document.querySelector('[data-tab=feed] .tab__badge').hidden")
        assert badge.text_content() == "8"
        checkbox.locator("..").click()
        strip.wait_for()
        assert page.locator(".header + .feed-ticker").count() == 1
        assert strip.get_by_role("list").get_by_role("listitem").count() == 8
        assert not strip.get_by_role("marquee").count()
        assert page.evaluate("document.documentElement.scrollWidth") == width

        page.mouse.move(0, 0)
        check_window_and_motion(page, reduced)
        motion = appearance.get_by_label("Reduce motion")
        pause = strip.locator(".feed-ticker__pause")
        copies = strip.locator(".feed-ticker__copy")
        motion.select_option("off" if reduced else "on")
        pause.wait_for(state="visible" if reduced else "hidden")
        copies.first.wait_for(state="attached" if reduced else "detached")
        motion.select_option("system")
        pause.wait_for(state="hidden" if reduced else "visible")
        copies.first.wait_for(state="detached" if reduced else "attached")
        if reduced:
            strip.locator(".feed-ticker__scroll").evaluate("el => { el.scrollLeft = 0; }")
        days_label = "Show headlines from the last (days)"
        days = proactive.get_by_label(days_label)
        assert days.input_value() == ""
        assert_placeholder_fits(days, "settings days input")
        assert_placeholder_fits(chars_in, "settings max-length input")
        assert page.evaluate("() => document.documentElement.scrollWidth") == width
        days.fill("1.5")
        days.dispatch_event("change")
        assert days.input_value() == ""
        with page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "PUT"):
            days.fill("7")
            days.dispatch_event("change")
        assert page.evaluate("""async () => {
            const put = scrolling_headlines_days => fetch('/api/settings', {
                method:'PUT', headers:{'Content-Type':'application/json'},
                body: JSON.stringify({scrolling_headlines_days})
            }).then(r => r.status);
            return Promise.all([0, -1, false, 1.5, 'week'].map(put));
        }""") == [400] * 5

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
        assert days.input_value() == "7"
        assert page.evaluate("state.user.scrolling_headlines_days") == 7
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
        compact_days = feed_prefs.get_by_label(days_label)
        assert_placeholder_fits(compact_days, "feed days input")
        assert_placeholder_fits(
            feed_prefs.get_by_label("Headline max length"), "feed max-length input")
        assert compact_days.input_value() == "7"
        with page.expect_response(lambda r: r.url.endswith("/api/settings") and r.request.method == "PUT"):
            compact_days.fill("")
            compact_days.dispatch_event("change")
        page.wait_for_function("() => state.user.scrolling_headlines_days === null")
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
        page.evaluate("setFeedTickerConfig({scrolling_headlines_days:7})")
        with page.expect_response(lambda r: "/api/feed?unread=1" in r.url):
            page.evaluate("""() => {
                const now = Date.now();
                Date.now = () => now + 8 * 86400000;
            }""")
        page.locator(".feed-ticker").wait_for(state="detached")
        assert page.evaluate("state.feedUnseen") == 8
        assert len(env.store.feed_list(env.uid, unread_only=True)) == 8
        page.evaluate("setFeedTickerConfig({scrolling_headlines_days:null})")
        page.locator(".feed-ticker").wait_for()
        page.evaluate("""async () => {
            const rows = (await api('/api/feed?unread=1')).items;
            paintFeedTicker([{...rows[0], title:'Short'}]);
        }""")
        assert page.locator(".feed-ticker__copy").count() == 0
        page.evaluate("""async () => {
            const rows = (await api('/api/feed?unread=1')).items;
            state.user.scrolling_headlines_chars = 0;
            paintFeedTicker([{...rows[0], title:'A single long headline '.repeat(4)}]);
        }""")
        copy = page.locator(".feed-ticker__copy")
        copy.wait_for()
        page.set_viewport_size({"width": 1600, "height": 812})
        copy.wait_for(state="detached")
        page.set_viewport_size({"width": 375, "height": 812})
        copy.wait_for()
        target = page.locator(".feed-ticker__item").get_attribute("data-feed-id")
        page.locator(".feed-ticker__pause").click()
        copy.click()
        page.locator(f".feed-list [data-id='{target}']:focus").wait_for()
        print("PASS expiration on shell refresh, count preserved, resize, wrapped pointer activation")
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
