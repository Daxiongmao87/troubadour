"""Feed #66: let time advance without data, animation or a badge refresh."""
from journey_kit import Env
from playwright.sync_api import sync_playwright

env = Env(seed=lambda store, uid, chat: store.claim_greeting(uid)).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(service_workers="block", reduced_motion="reduce")
        ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
        page = ctx.new_page()
        page.clock.install(time="2026-12-10T11:59:00Z")
        page.clock.pause_at("2026-12-10T12:00:00Z")
        page.goto(env.base, wait_until="networkidle")
        page.evaluate("""() => {
          state.user.scrolling_headlines = true;
          state.user.scrolling_headlines_days = 7;
          window.refreshFeedBadge = () => {};
          window.article = {id: 1, title: 'One', kind:'post', created_at: Date.now()/1000 - 8*86400};
          window.renderAt = ms => paintFeedTicker([{...article,
            sources: [{published:'2026-12-01'}, {published:new Date(Date.now()-7*86400000+ms).toISOString()},
                      {published:'2027-01-01'}]}]);
          renderAt(100);
        }""")
        strip = page.locator(".feed-ticker")
        assert strip.count() == 1, "newer source publication should win"
        print("PASS later publication wins over creation and future dates")
        page.evaluate("renderAt(200)")
        page.clock.fast_forward(200)
        assert strip.count() == 1, "unchanged title must take the new deadline, inclusive"
        page.clock.fast_forward(1)
        assert strip.count() == 0, "headline must age out without a fetch"
        print("PASS exact boundary, rearming and expiry without new data")
        page.evaluate("""() => {
          renderAt(100);
          paintFeedTicker([{...article, id:2, title:'Pending', actionable:true}]);
        }""")
        page.clock.fast_forward(101)
        assert strip.get_by_text("Pending", exact=True).count() == 1
        page.evaluate("""() => {
          renderAt(100);
          document.querySelector('.feed-ticker').disposeTicker();
        }""")
        page.clock.fast_forward(101)
        assert strip.count() == 1
        print("PASS replacement and disposal cancel old deadlines")
        browser.close()
finally:
    env.stop()
