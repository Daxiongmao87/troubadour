"""Wave 1 UX verification suite: #36 (mobile New chat >=48px & agent chats
collapsed by default), #37 (single-line glyph activity status bar), #34
(Feed new topic color-only light+dark contrast), and #39 (Show new Feed item
count toggle across mobile and desktop).
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["TROUBADOUR_SEARCH_URL"] = "http://127.0.0.1:9"
os.environ["TROUBADOUR_SEARCH"] = "ddgs"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def _lum(rgb):
    r, g, b = [c / 255.0 for c in rgb]
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast(rgb1, rgb2):
    l1, l2 = sorted((_lum(rgb1), _lum(rgb2)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def seed(store, uid, chat):
    store.settings_put(uid, {"context_window": 32768})
    now = int(time.time())
    # Seed agent chat so sidebar renders collapsible Agent chats group
    ag = store.chat_create(uid, "Subagent worker", "agent")
    store.events_append(ag["id"], "assistant_message", {"text": "Agent background note"})
    # Seed feed posts + 1 seen topic + 1 unseen topic
    store.feed_add(uid, "post", "Post A", "Body A", sources=[{"title": "A", "url": "https://a.example"}])
    store.feed_add(uid, "post", "Post B", "Body B", sources=[{"title": "B", "url": "https://b.example"}])
    store.interest_state(uid, "seen baseline topic", now)
    store.feed_topics_mark_seen(uid, ["seen baseline topic"])
    store.interest_world(uid, "brand new topic", now)
    # Seed an exchange with tools + error + thinking + final reply
    store.events_append(chat, "user_message", {"text": "Run diagnostics"})
    store.events_append(chat, "thinking", {"text": "one two three four five six", "words": 6, "ms": 3000})
    store.events_append(chat, "tool_call", {"call_id": "t1", "name": "fs.list", "args": {"path": "."}})
    store.events_append(chat, "tool_result", {"call_id": "t1", "name": "fs.list", "ok": True, "output": "ok"})
    store.events_append(chat, "tool_call", {"call_id": "t2", "name": "shell", "args": {"cmd": "false"}})
    store.events_append(chat, "tool_result", {"call_id": "t2", "name": "shell", "ok": False, "output": "boom"})
    store.events_append(chat, "assistant_message", {"text": "Diagnostics done."})
    # Seed a cancelled exchange
    store.events_append(chat, "user_message", {"text": "Cancel me"})
    store.events_append(chat, "tool_call", {"call_id": "t3", "name": "fs.read", "args": {"path": "x"}})
    store.events_append(chat, "tool_result", {"call_id": "t3", "name": "fs.read", "ok": True, "output": "x"})
    store.events_append(chat, "interrupted", {"text": "Stopped."})


def main():
    out = Path(os.environ.get("TB_SHOT_DIR") or tempfile.mkdtemp(prefix="tbwave1-"))
    out.mkdir(parents=True, exist_ok=True)
    steps = [
        {
            "reasoning_content": "Live thinking words accumulating here cleanly. " * 4,
            "tool_calls": [{"name": "fs.list", "arguments": '{"path": "."}', "fragment_arguments": True}],
        },
        {"content": "Live turn finished."},
    ]
    env = Env(seed=seed, steps=steps, stream_delay=0.08, chunk=16).start()
    try:
        cookie = env.new_cookie()
        with sync_playwright() as pw:
            br = pw.chromium.launch()

            # 1. Mobile (375x812 dark): #36 New chat >= 48px, agent chats collapsed by default, #37 single line
            mctx = br.new_context(viewport={"width": 375, "height": 812}, service_workers="block")
            mctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            mpg = mctx.new_page()
            mpg.goto(env.base, wait_until="domcontentloaded")
            mpg.wait_for_selector(".actgroup", timeout=15000)
            mpg.evaluate("() => setTheme(true)")
            mpg.wait_for_timeout(120)

            # #36 checks on mobile sidebar
            mpg.click(".hamburger")
            mpg.wait_for_selector(".sidebar.open .sidebar__new", timeout=8000)
            m_side = mpg.evaluate("""() => {
              const btn = document.querySelector('.sidebar__new');
              const r = btn.getBoundingClientRect();
              const agHead = [...document.querySelectorAll('.thread-group')].find(n => n.textContent.includes('Agent chats'));
              const agVisible = [...document.querySelectorAll('.thread__title')].some(n => n.textContent.includes('Subagent worker'));
              return { h: Math.round(r.height), w: Math.round(r.width), expanded: agHead?.getAttribute('aria-expanded'), agVisible };
            }""")
            check("#36 mobile New chat >= 48px and agent chats collapsed by default",
                  m_side["h"] >= 48 and m_side["expanded"] == "false" and not m_side["agVisible"],
                  str(m_side))
            mpg.screenshot(path=str(out / "mobile_sidebar_375_dark.png"))

            # Expand agent chats -> persists across reload -> collapse back
            mpg.locator(".thread-group", has_text="Agent chats").click()
            mpg.wait_for_selector(".thread__title:has-text('Subagent worker')", timeout=5000)
            mpg.reload(wait_until="domcontentloaded")
            mpg.wait_for_selector(".hamburger", timeout=10000)
            mpg.click(".hamburger")
            mpg.wait_for_selector(".sidebar.open", timeout=6000)
            persisted = mpg.locator(".thread__title:has-text('Subagent worker')").count() == 1
            mpg.locator(".thread-group", has_text="Agent chats").click()
            mpg.wait_for_timeout(150)
            collapsed_back = mpg.locator(".thread__title:has-text('Subagent worker')").count() == 0
            check("#36 agent chats toggle persists across reload and collapses cleanly",
                  persisted and collapsed_back, f"persisted={persisted} collapsed={collapsed_back}")
            mpg.mouse.click(350, 200)
            mpg.wait_for_function("() => !document.querySelector('.sidebar.open')", timeout=5000)

            # #37 checks on mobile (375px): single-line height, no overflow, terminal states (done & cancelled)
            m_act = mpg.evaluate("""() => {
              const gs = [...document.querySelectorAll('.actgroup')];
              return {
                n: gs.length,
                hs: gs.map(g => Math.round(g.querySelector(':scope > summary').getBoundingClientRect().height)),
                states: gs.map(g => g.dataset.actState),
                sw: document.documentElement.scrollWidth,
                iw: window.innerWidth,
              };
            }""")
            check("#37 mobile single-line glyph bar (h<=36, states done+cancelled, zero overflow)",
                  m_act["n"] == 2 and all(h <= 36 for h in m_act["hs"])
                  and m_act["states"] == ["done", "cancelled"] and m_act["sw"] <= m_act["iw"],
                  str(m_act))
            mpg.screenshot(path=str(out / "mobile_chat_actgroup_375_dark.png"))

            # #34 dark-mode contrast check on Feed before marking seen
            mpg.click(".tab[data-tab='feed']")
            mpg.wait_for_selector(".feed-about__topic--new", timeout=10000)
            dark_c = mpg.evaluate("""() => {
              const sp = document.querySelector('.feed-about__topic--new');
              const fg = getComputedStyle(sp).color.match(/\\d+/g).map(Number);
              const bg = getComputedStyle(document.body).backgroundColor.match(/\\d+/g).map(Number);
              return { fg, bg, fw: getComputedStyle(sp).fontWeight, bgNode: getComputedStyle(sp).backgroundColor };
            }""")
            dc = _contrast(dark_c["fg"][:3], dark_c["bg"][:3])
            check("#34 dark-mode new topic color contrast >= 4.5:1 with color-only styling",
                  dc >= 4.5 and dark_c["bgNode"] in ("rgba(0, 0, 0, 0)", "transparent"),
                  f"contrast={dc:.2f} style={dark_c}")
            mpg.screenshot(path=str(out / "mobile_feed_375_dark.png"))
            mctx.close()

            # 2. Desktop (1280x800 light): #37 live spinner -> terminal done, #39 Feed count badge toggle, #34 light contrast
            dctx = br.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
            dctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            dpg = dctx.new_page()
            # Re-add a fresh unseen topic for light-mode contrast inspection
            env.store.interest_world(env.uid, "light mode fresh topic", int(time.time()))
            dpg.goto(env.base, wait_until="domcontentloaded")
            dpg.wait_for_selector(".tab[data-tab='feed'] .tab__badge:not([hidden])", timeout=10000)
            badge_before = dpg.locator(".tab[data-tab='feed'] .tab__badge").text_content()

            # #37 live streaming spinner transitions cleanly to done
            dpg.locator(".composer__ta").fill("Check live status bar")
            dpg.locator(".composer__ta").press("Enter")
            dpg.wait_for_selector(".actgroup[data-act-state='running']", timeout=8000)
            saw_running = dpg.locator(".actgroup[data-act-state='running']").count() >= 1
            dpg.get_by_text("Live turn finished.", exact=True).wait_for(timeout=15000)
            from playwright.sync_api import expect
            expect(dpg.locator(".actgroup").last).to_have_attribute("data-act-state", "done", timeout=10000)
            last_state = dpg.locator(".actgroup").last.get_attribute("data-act-state")
            check("#37 live turn shows animated running state then freezes to done",
                  saw_running and last_state == "done", f"saw_running={saw_running} last_state={last_state}")
            dpg.screenshot(path=str(out / "desktop_chat_actgroup_1280_light.png"))

            # #34 light-mode contrast check
            dpg.click(".tab[data-tab='feed']")
            dpg.wait_for_selector(".feed-about__topic--new", timeout=10000)
            light_c = dpg.evaluate("""() => {
              const sp = document.querySelector('.feed-about__topic--new');
              const fg = getComputedStyle(sp).color.match(/\\d+/g).map(Number);
              const bg = getComputedStyle(document.body).backgroundColor.match(/\\d+/g).map(Number);
              return { fg, bg };
            }""")
            lc = _contrast(light_c["fg"][:3], light_c["bg"][:3])
            check("#34 light-mode new topic color contrast >= 4.5:1", lc >= 4.5, f"contrast={lc:.2f}")
            dpg.screenshot(path=str(out / "desktop_feed_1280_light.png"))

            # #39 Settings -> Show new Feed item count toggle hides badge, persists across reload, re-enables accurately
            dpg.locator(".sidebar__foot button", has_text="Settings").click()
            dpg.wait_for_selector("#set-show-feed-count", timeout=10000)
            dpg.locator("#set-show-feed-count").uncheck()
            dpg.wait_for_selector(".toast:has-text('Feed count badge hidden')", timeout=8000)
            hidden_now = dpg.locator(".tab[data-tab='feed'] .tab__badge").is_hidden()
            dpg.reload(wait_until="domcontentloaded")
            dpg.wait_for_selector(".tab[data-tab='feed']", timeout=10000)
            dpg.wait_for_timeout(400)
            hidden_after_reload = dpg.locator(".tab[data-tab='feed'] .tab__badge").is_hidden()
            # Feed content itself still works while badge is hidden
            dpg.click(".tab[data-tab='feed']")
            dpg.wait_for_selector(".feed-row", timeout=10000)
            feed_ok_while_hidden = dpg.locator(".feed-row").count() >= 2
            # Re-enable toggle -> exact count reappears
            dpg.locator(".sidebar__foot button", has_text="Settings").click()
            dpg.wait_for_selector("#set-show-feed-count", timeout=10000)
            dpg.locator("#set-show-feed-count").check()
            dpg.wait_for_selector(".toast:has-text('Feed count badge shown')", timeout=8000)
            badge_after = dpg.locator(".tab[data-tab='feed'] .tab__badge").text_content()
            shown_again = not dpg.locator(".tab[data-tab='feed'] .tab__badge").is_hidden()
            check("#39 Show new Feed item count toggle hides/persists/restores badge without affecting Feed",
                  badge_before == "2" and hidden_now and hidden_after_reload and feed_ok_while_hidden
                  and shown_again and badge_after == "2",
                  f"before={badge_before} hidden={hidden_now}/{hidden_after_reload} feed_ok={feed_ok_while_hidden} after={badge_after}")
            dctx.close()
            br.close()
    finally:
        env.stop()

    failed = [n for n, ok in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
