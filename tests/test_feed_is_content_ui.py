"""What the owner sees: a Feed of researched posts, and notifications in chat.

Expected values, written before running:

1. the Feed tab shows the researched post and NOT the project-status, digest or "I can ..." rows
2. under the prompt it says what it researches ("Researching every few hours: ...") with a Change link
3. a project notice shows in the main chat as a notice card with its title and text
4. at 375 px nothing scrolls sideways on either

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

os.environ["TROUBADOUR_SEARCH_URL"] = "http://127.0.0.1:9"     # configured; nothing is fetched here
os.environ["TROUBADOUR_SEARCH"] = "ddgs"                       # on (the runner turns it off)

from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def seed(store, uid, chat):
    store.feed_add(uid, "post", "Qwen4 ships with open weights", "[Qwen4](https://n.example/q) is out.",
                   sources=[{"title": "Qwen4", "url": "https://n.example/q"}])
    store.feed_add(uid, "needs_you", "Project stalled: zeal.city", "same words", important=True)
    store.feed_add(uid, "digest", "Nightly digest", "a digest", important=True)
    store.feed_add(uid, "post", "I can file the two issues", "offer", actionable=True)
    store.interest_state(uid, "open-weight language models", int(time.time()))
    store.feed_topics_mark_seen(uid, ["open-weight language models"])
    store.interest_world(uid, "local inference benchmarks", int(time.time()))
    store.events_append(chat, "notice", {"title": "Project stalled: zeal.city",
                                         "text": "3 stints ended with the same words.", "kind": "needs_you",
                                         "important": True})


env = Env(seed=seed, steps=[{"role": "assistant", "content": "ok"}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, label in ((1280, "desktop"), (375, "phone")):
            ctx = browser.new_context(viewport={"width": width, "height": 900}, bypass_csp=True,
                                      service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
            page = ctx.new_page()
            page.goto(env.base, wait_until="domcontentloaded")
            page.wait_for_selector(".bubble--notice", timeout=30000)
            notice = page.locator(".bubble--notice").first.text_content()
            if width == 1280:
                check("3. the project notice is a notice card in the main chat",
                      "Project stalled: zeal.city" in notice and "same words" in notice, notice[:80])
            sw_chat = page.evaluate("document.documentElement.scrollWidth")
            page.screenshot(path=str(Path(env.tmp) / f"notice_{width}.png"))
            if width == 1280:
                # #34: background badge poll via GET /api/feed must NOT consume topic novelty
                page.evaluate("() => refreshFeedBadge()")
                page.wait_for_timeout(300)
            page.click(".tab[data-tab='feed']")
            page.wait_for_selector(".feed-row", timeout=15000)
            page.wait_for_timeout(600)
            titles = page.locator(".feed-title").all_text_contents()
            about = page.locator(".feed-about").text_content()
            if width == 1280:
                check("1. the Feed shows the researched post and none of the notifications or offers",
                      "Qwen4 ships with open weights" in titles
                      and not any(t in titles for t in ("Project stalled: zeal.city", "Nightly digest",
                                                         "I can file the two issues")), str(titles))
                new_nodes = page.locator(".feed-about__topic--new").all_text_contents()
                old_nodes = page.locator(".feed-about__topic:not(.feed-about__topic--new)").all_text_contents()
                check("2. it says what it researches, with a Change link, and flags only the unseen topic",
                      "Researching every few hours: open-weight language models · local inference benchmarks" in about
                      and page.locator(".feed-about .linkbtn").count() == 1
                      and new_nodes == ["local inference benchmarks"]
                      and old_nodes == ["open-weight language models"],
                      f"about={about!r} new={new_nodes} old={old_nodes}")
                # Reloading Feed after it was drawn clears the new-topic highlight
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector(".feed-about", timeout=15000)
                page.wait_for_timeout(300)
                after_new = page.locator(".feed-about__topic--new").count()
                check("2b. after visiting Feed, reloading shows zero newly-highlighted topics",
                      after_new == 0, f"after_new={after_new}")
            sw_feed = page.evaluate("document.documentElement.scrollWidth")
            check(f"4. [{label}] nothing scrolls sideways", max(sw_chat, sw_feed) <= width, f"{sw_chat}/{sw_feed}")
            page.screenshot(path=str(Path(env.tmp) / f"feed_{width}.png"))
            ctx.close()
        print("shots in", env.tmp)
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
