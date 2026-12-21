"""Regression + visual verification for sidebar unread chat indicators and
notification deep-link navigation (project completion & specific chat).
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import requests
from journey_kit import Env
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SHOT_DIR = Path(os.environ.get("TB_SHOT_DIR", str(ROOT / "shots" / "unread-deeplinks")))
RESULTS: list[tuple[str, bool, str]] = []
IDS: dict = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{detail[:160]}]" if detail else ""))


def hold_in(held: list):
    """A route handler that keeps the first request waiting until the test continues it."""
    return lambda route: route.continue_() if held else held.append(route)


def seed(store, uid, chat_id):
    store.claim_greeting(uid)
    IDS["main"] = chat_id
    side_unread = store.chat_create(uid, "Side Unread", "side")["id"]
    side_read = store.chat_create(uid, "Side Read", "side")["id"]
    IDS["side_unread"] = side_unread
    IDS["side_read"] = side_read

    # Side Unread receives a real agent response after creation (never focused).
    store.events_append(side_unread, "user_message", {"text": "Check status"})
    IDS["reply"] = store.events_append(side_unread, "assistant_message", {"text": "All systems green."})

    # Side Read only has a user message (no unread agent output).
    store.events_append(side_read, "user_message", {"text": "Just a note"})

    # Two projects: one archived/done (completed) and one waiting for stakeholder review.
    now = time.time()
    p_done = store.project_add(uid, "Build Widgets", "Ship widgets", now + 3600, manager_chat_id=chat_id)
    store.project_set(p_done["id"], {"status": "done", "last_report": "Widgets built and verified."})
    store.project_archive(uid, p_done["id"])
    p_rev = store.project_add(uid, "Active Job", "Review ready", now + 3600, manager_chat_id=side_unread)
    store.project_set(p_rev["id"], {"status": "stakeholder_review",
                                    "last_report": "Ready for stakeholder approval."})
    IDS["p_done"] = p_done["id"]
    IDS["p_rev"] = p_rev["id"]
    IDS["cursor"] = now - 1

    store.feed_add(uid, "digest", "Project accepted: Build Widgets",
                   "Widgets built and verified.", chat_id=chat_id, important=True)
    store.feed_add(uid, "needs_you", "Ready for your review: Active Job",
                   "Ready for stakeholder approval.", chat_id=side_unread, important=True)
    store.feed_add(uid, "digest", "Scheduled summary",
                   "Morning brief ready.", chat_id=side_unread, important=True)


def verify_api(env: Env) -> None:
    s = requests.Session()
    s.cookies.set("tb_session", env.cookie)

    chats = s.get(f"{env.base}/api/chats", timeout=10).json()
    by_id = {c["id"]: c for c in chats}
    check("api: Side Unread reports unread=True and last_agent_at > 0",
          by_id[IDS["side_unread"]]["unread"] is True
          and by_id[IDS["side_unread"]]["last_agent_at"] > 0,
          str(by_id[IDS["side_unread"]]))
    check("api: Side Read (user_message only) reports unread=False",
          by_id[IDS["side_read"]]["unread"] is False,
          str(by_id[IDS["side_read"]]))

    notif = s.get(f"{env.base}/api/notifications?since={IDS['cursor']}", timeout=10).json()
    items = {it["title"]: it for it in notif.get("items", [])}
    done_it = items.get("Project accepted: Build Widgets") or {}
    rev_it = items.get("Ready for your review: Active Job") or {}
    chat_it = items.get("Scheduled summary") or {}
    check("api: project-complete notification routes to projects/<id>",
          done_it.get("view") == "projects"
          and done_it.get("target") == f"projects/{IDS['p_done']}"
          and done_it.get("project_id") == IDS["p_done"],
          str(done_it))
    check("api: stakeholder-review notification routes to projects/<id>",
          rev_it.get("view") == "projects"
          and rev_it.get("target") == f"projects/{IDS['p_rev']}"
          and rev_it.get("project_id") == IDS["p_rev"],
          str(rev_it))
    check("api: chat notice routes to chat/<chat_id>",
          chat_it.get("view") == "chat"
          and chat_it.get("target") == f"chat/{IDS['side_unread']}",
          str(chat_it))


def verify_ui(env: Env) -> None:
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        # 1. Desktop: sidebar unread dot + clearing on click + reload persistence
        ctx = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        ctx.add_init_script("localStorage.setItem('tb-theme', 'light');")
        page = ctx.new_page()
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".thread--unread .thread__unread", timeout=15000)

        state_info = page.evaluate("""() => [...document.querySelectorAll('.thread')].map((r) => ({
          id: Number(r.dataset.chatId),
          title: r.querySelector('.thread__title')?.textContent,
          unread: r.classList.contains('thread--unread'),
          dot: !!r.querySelector('.thread__unread'),
        }))""")
        su = next(x for x in state_info if x["id"] == IDS["side_unread"])
        sr = next(x for x in state_info if x["id"] == IDS["side_read"])
        check("ui: Side Unread shows unread dot and keeps clean title text",
              su["unread"] and su["dot"] and su["title"] == "Side Unread", str(su))
        check("ui: Side Read has no unread dot", not sr["unread"] and not sr["dot"], str(sr))
        page.screenshot(path=str(SHOT_DIR / "desktop-sidebar-unread.png"))

        # Click Side Unread -> clears indicator immediately and persists across reload
        page.locator(f".thread[data-chat-id='{IDS['side_unread']}'] .thread__title").click()
        page.wait_for_timeout(400)
        cleared = page.locator(f".thread[data-chat-id='{IDS['side_unread']}'] .thread__unread").count() == 0
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".thread__title", timeout=15000)
        page.wait_for_timeout(300)
        still_cleared = page.locator(f".thread[data-chat-id='{IDS['side_unread']}'] .thread__unread").count() == 0
        check("ui: focusing unread chat clears dot and persists across reload",
              cleared and still_cleared, f"cleared={cleared} still={still_cleared}")

        # Switch back to Main Chat; a new card in Side Unread re-lights unread indicator
        page.locator(".thread__title:text-is('Main Chat')").click()
        page.wait_for_timeout(300)
        env.store.events_append(IDS["side_unread"], "card", {
            "spec": {"version": 1, "title": "Update", "components": [{"type": "text", "text": "Fresh card"}]}
        })
        page.evaluate("loadChats()")
        page.wait_for_selector(f".thread[data-chat-id='{IDS['side_unread']}'].thread--unread .thread__unread",
                               timeout=8000)
        check("ui: new agent card in unfocused chat lights unread indicator again", True)

        # 2. Warm deep-link navigation (same path as Android MainActivity.onNewIntent)
        page.evaluate(f"applyDeepLink('projects/{IDS['p_done']}')")
        page.wait_for_selector(f".list-item[data-id='{IDS['p_done']}']", timeout=10000)
        has_hl = page.locator(f".list-item[data-id='{IDS['p_done']}'].project-target").count() == 1
        check("deeplink: warm tap on completed archived project opens Projects, expands archived, highlights row",
              has_hl, f"highlighted={has_hl}")
        page.screenshot(path=str(SHOT_DIR / "desktop-deeplink-project.png"))

        # Warm tap on a specific chat deep link switches directly to that chat
        page.evaluate(f"applyDeepLink('chat/{IDS['side_unread']}')")
        page.wait_for_selector(f".thread.is-active[data-chat-id='{IDS['side_unread']}']", timeout=10000)
        check("deeplink: warm tap on chat/<id> opens that exact chat and clears unread",
              page.locator(f".thread.is-active[data-chat-id='{IDS['side_unread']}']").count() == 1
              and page.locator(f".thread[data-chat-id='{IDS['side_unread']}'] .thread__unread").count() == 0)
        page.evaluate(f"applyDeepLink('chat/{IDS['side_unread']}/{IDS['reply']['id']}')")
        page.wait_for_selector(f"[data-event-seq='{IDS['reply']['seq']}']:focus", timeout=5000)
        check("reply tap focuses the addressed message", "All systems green" in
              page.evaluate("document.activeElement.innerText"))
        ctx.close()

        # 3. Cold-boot deep-link on mobile dark (375x812) directly to /#projects/<done_id>
        env.store.events_append(IDS["side_read"], "assistant_message", {"text": "New mobile reply"})
        mctx = browser.new_context(viewport={"width": 375, "height": 812}, service_workers="block")
        mctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        mctx.add_init_script("localStorage.setItem('tb-theme', 'dark');")
        mpg = mctx.new_page()
        mpg.goto(f"{env.base}/#projects/{IDS['p_done']}", wait_until="domcontentloaded")
        mpg.wait_for_selector(f".list-item[data-id='{IDS['p_done']}']", timeout=15000)
        mpg.wait_for_timeout(400)
        burger_unread = mpg.locator(".hamburger.has-unread").count() == 1
        tab_unread = mpg.locator(".tab[data-tab='chat'].has-unread").count() == 1
        sw = mpg.evaluate("() => document.documentElement.scrollWidth")
        check("deeplink [mobile cold]: /#projects/<id> lands directly on highlighted project with unread chrome badges",
              burger_unread and tab_unread and sw <= 375,
              f"burger={burger_unread} tab={tab_unread} sw={sw}")
        mpg.screenshot(path=str(SHOT_DIR / "mobile-cold-deeplink-project.png"))
        for width in (375, 1280):
            for dark in (True, False):
                cold = mctx.new_page()
                cold.set_viewport_size({"width": width, "height": 812})
                cold.add_init_script(f"localStorage.setItem('tb-theme', '{'dark' if dark else 'light'}');")
                cold.goto(f"{env.base}/#chat/{IDS['side_unread']}/{IDS['reply']['id']}")
                cold.wait_for_selector(f"[data-event-seq='{IDS['reply']['seq']}']:focus", timeout=5000)
                check(f"cold link focuses the original reply at {width} dark={dark}",
                      "All systems green" in cold.evaluate("document.activeElement.innerText"))
                cold.screenshot(path=str(SHOT_DIR / f"reply-{width}-{dark}.png"))
                cold.close()

        # 4. Android restores a killed app without the link in the address, then
        # hands it over (MainActivity.onNewIntent) while the page is still starting.
        targets = {
            "feed": "state.view === 'feed'",
            "approvals": "state.view === 'approvals'",
            f"projects/{IDS['p_rev']}":
                f"!!document.querySelector(\".list-item.project-target[data-id='{IDS['p_rev']}']\")",
            f"chat/{IDS['side_unread']}":
                f"!!document.querySelector(\".thread.is-active[data-chat-id='{IDS['side_unread']}']\")",
        }
        for link, opened in targets.items():
            late = mctx.new_page()
            held = []
            late.route("**/api/me", hold_in(held))
            late.goto(env.base, wait_until="load")
            for _ in range(100):
                if held:
                    break
                late.wait_for_timeout(50)
            late.evaluate(f"applyDeepLink('{link}')")
            for route in held[:1]:
                route.continue_()
            late.wait_for_selector(".app-shell .tab, .app-shell .thread", timeout=15000, state="attached")
            for _ in range(50):
                ok = late.evaluate(opened)
                if ok:
                    break
                late.wait_for_timeout(100)
            check(f"a link that arrives while the page starts opens {link.split('/')[0]}", ok and bool(held),
                  late.evaluate("state.view + '/' + state.chatId"))
            late.close()
        mctx.close()
        browser.close()


def main() -> int:
    env = Env(seed=seed).start()
    try:
        verify_api(env)
        verify_ui(env)
    finally:
        env.stop()
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
