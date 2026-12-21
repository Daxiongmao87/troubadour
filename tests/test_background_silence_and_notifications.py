"""Wave 2 verification suite:
- #38: Background & inter-agent communication invisible by default (internal
  channels excluded from GET /api/chats and unread counts, preserved for
  authorized inspection/recall, routine cron/heartbeat silent unless escalated,
  direct interactive chat unaffected).
- #40: Android granular notification preferences & native channels (master +
  7 independent categories, server-side pre-dispatch filtering, batch
  deduplication, owner isolation, in-app items & #39 Feed badge independence,
  and Settings -> Notifications UI + Android bridge).
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["TROUBADOUR_SEARCH_URL"] = "http://127.0.0.1:9"
os.environ["TROUBADOUR_SEARCH"] = "ddgs"
os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import requests  # noqa: E402
from journey_kit import Env  # noqa: E402
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from server.android import NOTIFICATION_CHANNELS, classify_notification  # noqa: E402
from server.db import Store  # noqa: E402
from server.storage.settings import NOTIFICATION_CATEGORIES  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


def test_store_and_classifier():
    tmp = Path(tempfile.mkdtemp(prefix="tbwave2-"))
    store = Store(str(tmp / "wave2.db"))
    uid_a = store.create_user("alice@example.test", "secret-12345")
    uid_b = store.create_user("bob@example.test", "secret-12345")

    # 1. #38 internal channels invisible in default chats_list & unread
    direct = store.chat_create(uid_a, "My direct chat")
    internal_id = store.internal_channel(uid_a, "Scheduled tasks")
    sub = store.chat_create(uid_a, "Subagent: research", "agent", internal=True)
    store.events_append(internal_id, "assistant_message", {"text": "Routine heartbeat ok."})
    store.events_append(sub["id"], "assistant_message", {"text": "Internal worker handoff."})

    visible_ids = [c["id"] for c in store.chats_list(uid_a)]
    all_ids = [c["id"] for c in store.chats_list(uid_a, include_internal=True)]
    check("#38 direct chat remains visible in chats_list",
          direct["id"] in visible_ids, str(visible_ids))
    check("#38 internal channels & subagent chats excluded from default chats_list",
          internal_id not in visible_ids and sub["id"] not in visible_ids,
          str(visible_ids))
    check("#38 internal channels preserved & retrievable with include_internal=True",
          internal_id in all_ids and sub["id"] in all_ids,
          str(all_ids))
    evs = store.events_after(internal_id, 0)
    check("#38 internal channel history persisted for authorized diagnostics",
          any("Routine heartbeat ok." in str(e.get("payload")) for e in evs),
          str(len(evs)))

    # 2. #40 classifier covers all 7 canonical categories
    samples = {
        "feed_items": {"kind": "post", "title": "New research note"},
        "approvals": {"kind": "needs_you", "title": "Approval needed: shell", "ref_id": 9},
        "failures": {"kind": "notice", "title": "Project failed: Build"},
        "project_complete": {"kind": "notice", "title": "Ready for your review: Build"},
        "project_updates": {"kind": "notice", "title": "Project stalled: Build"},
        "scheduled_updates": {"kind": "digest", "title": "Cron summary"},
        "chat_reply": {"kind": "notice", "title": "Reply ready"},
    }
    got = {k: classify_notification(v) for k, v in samples.items()}
    check("#40 classifier maps all 7 canonical categories accurately",
          all(got[k] == k for k in NOTIFICATION_CATEGORIES), str(got))
    check("#40 every category maps to a native Android channel_id",
          all(NOTIFICATION_CHANNELS[k]["channel_id"].startswith("tb_")
              for k in NOTIFICATION_CATEGORIES))

    # 3. #40 owner isolation in storage
    store.notification_prefs_put(uid_a, {"enabled": False, "categories": {"feed_items": False}})
    pa = store.notification_prefs_get(uid_a)
    pb = store.notification_prefs_get(uid_b)
    check("#40 notification preferences are strictly owner-scoped",
          pa["enabled"] is False and pa["categories"]["feed_items"] is False
          and pb["enabled"] is True and pb["categories"]["feed_items"] is True,
          f"a={pa} b={pb}")


def test_http_and_ui():
    def seed(store, uid, chat):
        ic_id = store.internal_channel(uid, "Scheduled tasks")
        store.events_append(ic_id, "assistant_message", {"text": "Silent background run."})
        sub = store.chat_create(uid, "Subagent worker", "agent", internal=True)
        store.events_append(sub["id"], "assistant_message", {"text": "Inter-agent sync."})

    env = Env(seed=seed).start()
    try:
        cookie = env.new_cookie()
        sess = requests.Session()
        sess.cookies.set("tb_session", cookie)

        # #38 HTTP chat visibility
        r_vis = sess.get(f"{env.base}/api/chats", timeout=10)
        r_all = sess.get(f"{env.base}/api/chats?include_internal=1", timeout=10)
        vis_titles = [c["title"] for c in r_vis.json()]
        all_titles = [c["title"] for c in r_all.json()]
        check("#38 GET /api/chats hides internal channels by default",
              "Scheduled tasks" not in vis_titles and "Subagent worker" not in vis_titles,
              str(vis_titles))
        check("#38 GET /api/chats?include_internal=1 exposes internal channels for inspection",
              "Scheduled tasks" in all_titles and "Subagent worker" in all_titles,
              str(all_titles))

        # #40 preferences API validation & persistence
        r_p0 = sess.get(f"{env.base}/api/notifications/preferences", timeout=10)
        p0 = r_p0.json()
        check("#40 GET /api/notifications/preferences returns defaults & 7 channels",
              r_p0.status_code == 200 and p0["enabled"] is True
              and len(p0["channels"]) == 7, str(p0.get("enabled")))
        r_bad = sess.put(f"{env.base}/api/notifications/preferences",
                         json={"categories": {"made_up": False}}, timeout=10)
        check("#40 PUT rejects unknown category with 400",
              r_bad.status_code == 400, str(r_bad.status_code))

        # Pre-dispatch category filtering + deduplication + Feed badge independence
        since0 = sess.get(f"{env.base}/api/notifications?since=0", timeout=10).json()["now"]
        time.sleep(0.05)
        # Turn off feed_items, keep approvals & failures enabled; also hide Feed count badge (#39)
        sess.put(f"{env.base}/api/notifications/preferences",
                 json={"enabled": True, "categories": {"feed_items": False}}, timeout=10)
        sess.put(f"{env.base}/api/settings", json={"show_feed_count": False}, timeout=10)

        env.store.feed_add(env.uid, "post", "Suppressed Feed post", "Still in-app")
        env.store.feed_add(env.uid, "needs_you", "Approval needed: shell", "Needs OK", ref_id=55)
        # Duplicate failure in same batch should collapse to one notification
        env.store.feed_add(env.uid, "digest", "Project failed: Demo", "Boom 1")
        env.store.feed_add(env.uid, "digest", "Project failed: Demo", "Boom 2")

        r_n1 = sess.get(f"{env.base}/api/notifications?since={since0}", timeout=10).json()
        cats = [it["category"] for it in r_n1["items"]]
        chans = [it["channel_id"] for it in r_n1["items"]]
        check("#40 muted category filtered BEFORE dispatch while enabled categories deliver",
              "feed_items" not in cats and "approvals" in cats and "failures" in cats,
              str(cats))
        check("#40 batch deduplication collapses duplicate failure notices",
              cats.count("failures") == 1, str(cats))
        check("#40 items carry native Android channel_ids",
              "tb_approvals" in chans and "tb_failures" in chans, str(chans))

        # In-app Feed still contains the muted post!
        feed_titles = [f["title"] for f in sess.get(f"{env.base}/api/feed", timeout=10).json().get("items", [])]
        check("#40 muting feed_items notifications never hides in-app Feed items",
              "Suppressed Feed post" in feed_titles, str(feed_titles))

        # Independence from #39 Feed badge toggle: re-enable feed_items while show_feed_count stays False
        since1 = r_n1["now"]
        time.sleep(0.05)
        sess.put(f"{env.base}/api/notifications/preferences",
                 json={"categories": {"feed_items": True}}, timeout=10)
        env.store.feed_add(env.uid, "post", "Feed post with hidden badge", "Body")
        r_n2 = sess.get(f"{env.base}/api/notifications?since={since1}", timeout=10).json()
        check("#40/#39 hiding Feed count badge does not suppress Feed notifications",
              any(it["title"] == "Feed post with hidden badge" and it["channel_id"] == "tb_feed_items"
                  for it in r_n2["items"]), str(r_n2["items"]))

        # Master toggle silences ALL notifications before dispatch
        since2 = r_n2["now"]
        time.sleep(0.05)
        sess.put(f"{env.base}/api/notifications/preferences",
                 json={"enabled": False}, timeout=10)
        env.store.feed_add(env.uid, "needs_you", "Approval needed: muted", "Should not dispatch", ref_id=99)
        r_n3 = sess.get(f"{env.base}/api/notifications?since={since2}", timeout=10).json()
        check("#40 master switch off suppresses every notification before dispatch",
              r_n3["items"] == [] and r_n3.get("muted") is True, str(r_n3))

        # Reset master switch on for Playwright UI verification
        sess.put(f"{env.base}/api/notifications/preferences",
                 json={"enabled": True, "categories": {"feed_items": True}}, timeout=10)

        # Playwright UI verification: Settings -> Notifications + mocked Android bridge
        out = Path(os.environ.get("TB_SHOT_DIR") or tempfile.mkdtemp(prefix="tbwave2-"))
        out.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            ctx.add_init_script("""
                window.__androidCalls = [];
                window.TroubadourNotify = {
                  isAndroid: () => true,
                  permissionState: () => 'granted',
                  openSystemSettings: (ch) => { window.__androidCalls.push(['open', ch]); },
                  syncPreferences: (j) => { window.__androidCalls.push(['sync', j]); }
                };
            """)
            pg = ctx.new_page()
            pg.goto(f"{env.base}/#settings", wait_until="domcontentloaded")
            pg.wait_for_selector(".settings-notifications input[data-notify-master]", timeout=15000)

            cat_count = pg.locator(".settings-notifications input[data-notify-category]").count()
            os_btn = pg.locator(".settings-notifications .notify-os-row button")
            check("#40 UI renders master toggle, all 7 category toggles, and Android OS settings button",
                  cat_count == 7 and os_btn.count() == 1, f"cats={cat_count}")

            # Toggle feed_items off via UI and verify persistence + Android bridge sync
            feed_cb = pg.locator(".settings-notifications input[data-notify-category='feed_items']")
            # The bridge receives the updated categories only after the PUT completes.
            pg.evaluate("window.__androidCalls.length = 0")
            feed_cb.uncheck()
            try:
                pg.wait_for_function("""keys => window.__androidCalls.some(([kind, raw]) => {
                    if (kind !== 'sync') return false;
                    const prefs = JSON.parse(raw);
                    return prefs.enabled === true && keys.every(key =>
                        prefs.categories?.[key] === (key !== 'feed_items'));
                })""", arg=list(NOTIFICATION_CATEGORIES), timeout=10000)
                synced = True
            except PlaywrightTimeoutError:
                synced = False
            os_btn.click()
            feed_cb.locator("xpath=..").get_by_role("button", name="Channel").click()
            calls = pg.evaluate("() => window.__androidCalls")
            targets = [value for kind, value in calls if kind == "open"]
            check("#40 UI calls Android bridge syncPreferences and openSystemSettings",
                  synced and targets == ["", "tb_feed_items"],
                  f"synced={synced}, settings={targets}")

            pg.locator(".settings-notifications").scroll_into_view_if_needed()
            pg.wait_for_timeout(120)
            pg.screenshot(path=str(out / "notifications-desktop.png"))

            # Reload and verify persisted state
            pg.reload(wait_until="domcontentloaded")
            pg.wait_for_selector(".settings-notifications input[data-notify-category='feed_items']", timeout=15000)
            reloaded_checked = pg.locator(".settings-notifications input[data-notify-category='feed_items']").is_checked()
            check("#40 UI category toggle persists across reload",
                  reloaded_checked is False, f"checked={reloaded_checked}")

            # Mobile portrait dark screenshot + zero overflow
            mctx = br.new_context(viewport={"width": 375, "height": 812}, service_workers="block")
            mctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            mctx.add_init_script("""
                window.TroubadourNotify = {
                  isAndroid: () => true,
                  permissionState: () => 'blocked',
                  openSystemSettings: () => {},
                  syncPreferences: () => {}
                };
            """)
            mpg = mctx.new_page()
            mpg.goto(f"{env.base}/#settings", wait_until="domcontentloaded")
            mpg.wait_for_selector(".settings-notifications input[data-notify-master]", timeout=15000)
            mpg.evaluate("() => setTheme(true)")
            mpg.locator(".settings-notifications").scroll_into_view_if_needed()
            mpg.wait_for_timeout(150)
            ov = mpg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
            blocked_text = mpg.locator(".settings-notifications .notify-os-row").inner_text()
            check("#40 mobile dark Settings -> Notifications has zero overflow & surfaces blocked OS permission",
                  ov and "blocked" in blocked_text.lower(), f"ov={ov}")
            mpg.screenshot(path=str(out / "notifications-mobile-dark.png"))

            br.close()
    finally:
        env.stop()


def main():
    test_store_and_classifier()
    test_http_and_ui()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
