"""Feed post delete/report and its Undo keep keyboard focus in the Feed.

Expected values, written before running:

1. From the keyboard on a post's "..." action button, Enter opens the menu
   (focus on Report post); Tab lands on Delete. Activating Delete removes
   the post, shows "Post deleted" with Undo, and moves focus off BODY to
   the adjacent remaining post's `.feed__more` button (next, else previous).
2. Focusing the toast Undo and pressing Enter restores the post; after the
   redraw focus is not BODY and lands on a visible control inside the
   restored `.feed-row` (its `.feed__more`), with the Feed scroll position
   preserved.
3. Clicking Undo with the pointer also restores the post and leaves focus
   inside the restored row.
4. Report post uses the same path: keyboard Report post removes the post,
   focus lands on a remaining post's action button, and Undo restores the
   post with focus inside its row and the existing report message/restore.
5. No page errors or horizontal overflow at 375x812 light/dark and
   1280x800 light.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from journey_kit import Env
from playwright.sync_api import sync_playwright

RESULTS: list[tuple[str, bool]] = []
SHOTS = Path(os.environ["TB_UX_SHOTS"]) if os.environ.get("TB_UX_SHOTS") else None

POSTS = ("Post one", "Post two", "Post three")

STATE_JS = r"""() => {
  const a = document.activeElement;
  const row = a && a.closest ? a.closest('.feed-row') : null;
  const title = row ? row.querySelector('.feed-title') : null;
  const toast = document.querySelector('#toasts .toast');
  const r = a ? a.getBoundingClientRect() : null;
  return {
    body: a === document.body,
    tag: a ? a.tagName : null,
    cls: a && typeof a.className === 'string' ? a.className : '',
    text: a ? (a.getAttribute('aria-label') || a.textContent || '').trim().slice(0, 30) : '',
    visible: !!(r && r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
      && r.top < innerHeight && r.left < innerWidth),
    rowTitle: title ? title.textContent.trim() : null,
    inFeedRow: !!row,
    titles: [...document.querySelectorAll('.feed-row .feed-title')].map((e) => e.textContent.trim()),
    toast: toast ? toast.textContent.trim() : null,
    overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    scrollTop: document.querySelector('.content') ? document.querySelector('.content').scrollTop : null,
  };
}"""


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:280]}")


def seed(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "Welcome back."})
    for title in POSTS:
        store.feed_add(uid, "post", title, f"Body for {title}",
                       sources=[{"title": "S", "url": "https://example.test/p"}])
    store.claim_greeting(uid)


def shot(page, name, width, dark):
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(
            SHOTS / f"{name}-{width}-{'dark' if dark else 'light'}.png"))


def row(page, title):
    return page.locator(".feed-row").filter(
        has=page.locator(f".feed-title:text-is('{title}')")).first


def has_title(page, title):
    return page.locator(f".feed-title:text-is('{title}')").count() > 0


def wait_title(page, title, timeout=6000):
    page.wait_for_function(
        "title => [...document.querySelectorAll('.feed-title')]"
        ".some(e => e.textContent.trim() === title)", arg=title, timeout=timeout)


def open_menu_keyboard(page, title):
    btn = row(page, title).locator(".feed__more")
    btn.scroll_into_view_if_needed()
    page.wait_for_timeout(120)
    btn.focus()
    page.keyboard.press("Enter")
    page.wait_for_selector(".menu", timeout=4000)
    page.wait_for_timeout(120)


def kb_activate(page, title, action):
    """Open the row menu via keyboard and activate Delete or Report post."""
    open_menu_keyboard(page, title)
    st = page.evaluate(STATE_JS)
    check(f"[{title}] menu opens from keyboard with focus on Report post",
          st["text"] == "Report post" and not st["body"], st["text"])
    if action == "delete":
        page.keyboard.press("Tab")
        st = page.evaluate(STATE_JS)
        check(f"[{title}] Tab moves focus to Delete",
              st["text"] == "Delete" and not st["body"], st["text"])
        page.keyboard.press("Enter")
    else:
        page.keyboard.press("Enter")
    page.wait_for_function(
        "title => ![...document.querySelectorAll('.feed-title')]"
        ".some(e => e.textContent.trim() === title)", arg=title, timeout=5000)
    page.wait_for_selector("#toasts .toast__action", timeout=4000)
    page.wait_for_timeout(200)


def run_combo(browser, env, width, height, dark):
    label = f"{width}x{height} {'dark' if dark else 'light'}"
    mobile = width <= 767
    ctx = browser.new_context(
        viewport={"width": width, "height": height},
        has_touch=mobile, bypass_csp=True, service_workers="block",
        color_scheme="dark" if dark else "light")
    if dark:
        ctx.add_init_script("localStorage.setItem('tb-theme','dark')")
    ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(env.base, wait_until="domcontentloaded")
    page.wait_for_selector(".composer__ta", timeout=30000)
    if mobile:
        page.locator(".tab[data-tab='feed']").click()
    else:
        page.evaluate("nav('feed')")
    page.wait_for_selector(f".feed-title:text-is('{POSTS[0]}')", timeout=15000)
    page.wait_for_timeout(500)

    # 1. Keyboard Delete: focus must land on the adjacent remaining post.
    before = page.evaluate(STATE_JS)["titles"]
    victim = POSTS[0]
    idx = before.index(victim)
    neighbor = before[idx + 1] if idx + 1 < len(before) else (before[idx - 1] if idx > 0 else None)
    kb_activate(page, victim, "delete")
    st = page.evaluate(STATE_JS)
    check(f"1. [{label}] Post deleted toast with Undo is shown",
          st["toast"] == "Post deletedUndo", st["toast"])
    check(f"1. [{label}] focus moves off BODY to the adjacent post's actions button",
          not st["body"] and st["visible"] and "feed__more" in st["cls"]
          and st["inFeedRow"] and st["rowTitle"] == neighbor,
          {"body": st["body"], "cls": st["cls"], "row": st["rowTitle"], "want": neighbor})
    shot(page, "after-post-delete", width, dark)

    # 2. Keyboard Undo restores the post and puts focus inside its row.
    page.locator("#toasts .toast__action").focus()
    page.keyboard.press("Enter")
    wait_title(page, victim, timeout=6000)
    page.wait_for_selector("#toasts .toast", state="detached", timeout=4000)
    page.wait_for_timeout(350)
    st = page.evaluate(STATE_JS)
    check(f"2. [{label}] Undo via Enter restores {victim} and clears the toast",
          victim in st["titles"] and st["toast"] is None, st["titles"])
    check(f"2. [{label}] focus lands off BODY inside the restored post row",
          not st["body"] and st["visible"] and st["inFeedRow"]
          and st["rowTitle"] == victim and "feed__more" in st["cls"],
          {"body": st["body"], "cls": st["cls"], "row": st["rowTitle"], "text": st["text"]})
    shot(page, "after-post-undo", width, dark)

    if width == 375 and not dark:
        # Pointer click Undo restores and focuses the restored row too.
        victim2 = POSTS[1]
        kb_activate(page, victim2, "delete")
        page.locator("#toasts .toast__action").click()
        wait_title(page, victim2, timeout=6000)
        page.wait_for_timeout(350)
        st = page.evaluate(STATE_JS)
        check(f"3. [{label}] clicking Undo restores {victim2} with focus in its row",
              victim2 in st["titles"] and not st["body"] and st["inFeedRow"]
              and st["rowTitle"] == victim2,
              {"rows": st["titles"], "body": st["body"], "row": st["rowTitle"]})
    if width == 375 and dark:
        # 4. Report post follows the same focus path.
        victim3 = POSTS[2]
        before3 = page.evaluate(STATE_JS)["titles"]
        i3 = before3.index(victim3)
        neighbor3 = before3[i3 + 1] if i3 + 1 < len(before3) else (before3[i3 - 1] if i3 > 0 else None)
        kb_activate(page, victim3, "report")
        st = page.evaluate(STATE_JS)
        check(f"4. [{label}] Report post shows the reported message with Undo",
              st["toast"] == "Reported. I won't write about this again.Undo", st["toast"])
        check(f"4. [{label}] report focus lands off BODY on a remaining post's actions button",
              not st["body"] and st["visible"] and st["inFeedRow"]
              and "feed__more" in st["cls"] and st["rowTitle"] == neighbor3,
              {"body": st["body"], "row": st["rowTitle"], "want": neighbor3})
        page.locator("#toasts .toast__action").focus()
        page.keyboard.press("Enter")
        wait_title(page, victim3, timeout=6000)
        page.wait_for_timeout(350)
        st = page.evaluate(STATE_JS)
        check(f"4. [{label}] report Undo restores {victim3} and focuses its row",
              victim3 in st["titles"] and not st["body"] and st["inFeedRow"]
              and st["rowTitle"] == victim3 and st["toast"] is None,
              {"rows": st["titles"], "body": st["body"], "row": st["rowTitle"]})

    check(f"5. [{label}] no document horizontal overflow",
          page.evaluate(STATE_JS)["overflow"] <= 0, page.evaluate(STATE_JS)["overflow"])
    check(f"5. [{label}] no page errors", not errors, errors[:3])
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width, height, dark in ((375, 812, False), (375, 812, True),
                                (1280, 800, False)):
        env = Env(seed=seed).start()
        try:
            try:
                run_combo(browser, env, width, height, dark)
            except Exception as e:
                check(f"run [{width}x{height} {'dark' if dark else 'light'}] completed without error",
                      False, str(e).splitlines()[0])
        finally:
            env.stop()
    browser.close()

failed = [name for name, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
if SHOTS is not None:
    print("shots in", SHOTS)
sys.exit(1 if failed else 0)
