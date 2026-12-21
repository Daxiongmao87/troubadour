"""The web UI on a bad connection, and the Android app offered from it.

Expected values, written before running:

The outage is real: the server process is stopped, so every request is
refused. (Chromium lets a service worker reach the network even in a tab
emulated as offline, so set_offline would test nothing here.)

1. offline load - after one online visit the service worker controls the
   page; with the server unreachable, a reload still draws the app (composer, tab
   bar) instead of a blank page or the sign-in card, the Feed tab still
   shows the card seen online, and the connection line says
   "offline — showing what was saved".
2. outbox - with the server unreachable, a sent message becomes a pending row
   reading "waiting for a connection", survives a reload, and once the
   server returns it is delivered by itself, exactly once, and the outbox
   is empty.
3. deep link - /#feed opens the Feed tab and the hash is cleared.
4. offer - an Android phone in the browser sees "Get the app" linking
   /android/troubadour.apk only once the server has built one; "not now"
   sticks across reloads; a desktop browser never sees it.
5. in the app - the app's user agent with the current build sees no offer;
   with an older build signed by the same key it sees "A newer version of the
   app is ready"; with an older build signed by ANOTHER server's key it sees
   no offer, and Settings explains why (an update that cannot install is
   never offered); the sign-in card and Settings offer "Change server"
   (troubadour://setup).
6. settings - in a phone browser, Settings has an "Android app" group with
   the version, the download, "Open the app" handing this address to the app
   (troubadour://connect?server=<this origin>), and the build command, which
   takes no address.
7. sign-out - leaves no outbox and no tb-data cache on the device.
8. upgrade - with older cached HTML the rest of Settings stays usable if
   the scheduling script is unavailable. Reopening retries the load.
9. J13-E13 - without a saved identity, the app names the unreachable
   server and offers Retry and Change server instead of credentials.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ANDROID_DIR = Path(tempfile.mkdtemp(prefix="tbapk-"))
os.environ["TROUBADOUR_ANDROID_DIR"] = str(ANDROID_DIR)

from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

RESULTS: list[tuple[str, bool]] = []
ANDROID_UA = ("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


def seed(store, uid, chat):
    store.feed_add(uid, "post", "A card seen while online", "body text")


env = Env(seed=seed, steps=[{"role": "assistant", "content": "ok"}]).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()

        # ---------------------------------------------------- 1. offline load
        ctx = browser.new_context(viewport={"width": 1280, "height": 800},
                                  bypass_csp=True)
        ctx.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                          "url": env.base}])
        page = ctx.new_page()
        page.goto(env.base, wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=20000)
        page.evaluate("navigator.serviceWorker.ready")
        page.reload(wait_until="domcontentloaded")      # now under the worker
        page.wait_for_selector(".composer__ta", timeout=20000)
        controlled = page.evaluate("!!navigator.serviceWorker.controller")
        page.click(".tab[data-tab='feed']")
        page.wait_for_selector(".feed-title:has-text('A card seen while online')",
                               timeout=10000)
        page.click(".tab[data-tab='chat']")
        page.wait_for_timeout(800)                       # let the copies land

        env.outage()
        page.reload(wait_until="domcontentloaded")
        try:
            page.wait_for_selector(".composer__ta", timeout=15000)
            drew = True
        except Exception:  # noqa: BLE001
            drew = False
        check("the service worker controls the page after one visit", controlled)
        check("offline, a reload still draws the app, not sign-in",
              drew and page.locator(".auth-card, .auth").count() == 0)
        page.wait_for_timeout(500)
        conn = page.evaluate("(document.getElementById('conn-banner')||{}).textContent||''")
        check("the connection line says it is showing saved data",
              "offline" in conn, conn)
        page.click(".tab[data-tab='feed']")
        try:
            page.wait_for_selector(".feed-title:has-text('A card seen while online')",
                                   timeout=10000)
            feed_ok = True
        except Exception:  # noqa: BLE001
            feed_ok = False
        check("offline, the Feed still shows what was seen online", feed_ok)

        # ---------------------------------------------------- 2. outbox
        page.click(".tab[data-tab='chat']")
        page.wait_for_selector(".composer__ta", timeout=10000)
        page.fill(".composer__ta", "sent with no connection")
        page.keyboard.press("Enter")
        try:
            page.wait_for_selector(".queued-row--offline:has-text('waiting for a connection')",
                                   timeout=8000)
            waiting = True
        except Exception:  # noqa: BLE001
            waiting = False
        check("an offline send waits as a pending row", waiting)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector(".composer__ta", timeout=15000)
        page.wait_for_timeout(500)
        kept = page.locator(".queued-row--offline:has-text('sent with no connection')").count()
        check("the waiting message survives a reload", kept == 1, f"rows={kept}")

        env.recover()
        # A fresh account's onboarding greeting also gets an agent reply, so
        # "a reply appeared" proves nothing: wait for THIS message's own
        # delivery, then for the outbox to empty, then count copies.
        try:
            page.wait_for_selector(".bubble--user:has-text('sent with no connection')",
                                   timeout=60000)
            page.wait_for_function(
                "(localStorage.getItem('tb-outbox') || '[]') === '[]'", timeout=15000)
            delivered = True
        except Exception:  # noqa: BLE001
            delivered = False
        page.wait_for_timeout(3000)
        copies = page.locator(".bubble--user:has-text('sent with no connection')").count()
        box = page.evaluate("localStorage.getItem('tb-outbox')")
        check("back online, it is delivered by itself and the outbox empties",
              delivered and box in (None, "[]"), str(box))
        check("delivered exactly once (no duplicate from the flush)", copies == 1,
              f"copies={copies}")

        # ---------------------------------------------------- 3. deep link
        page.goto(env.base + "/#feed", wait_until="domcontentloaded")
        page.wait_for_selector(".feed-row", timeout=15000)
        active = page.evaluate("document.querySelector('.tab.active, .tab.is-active, "
                               ".tab[aria-current]')?.dataset.tab || state.view")
        check("/#feed opens the Feed and clears the hash",
              active == "feed" and page.evaluate("location.hash") == "",
              f"view={active} hash={page.evaluate('location.hash')}")

        # ---------------------------------------------------- 7. sign-out
        page.evaluate("localStorage.setItem('tb-outbox', JSON.stringify([{oid:1}]))")
        page.evaluate("forgetLocal()")
        left = page.evaluate("""async () => ({ box: localStorage.getItem('tb-outbox'),
                                   data: await caches.has('tb-data-v1') })""")
        check("signing out leaves no outbox and no saved data",
              left["box"] is None and left["data"] is False, json.dumps(left))
        ctx.close()

        # ---------------------------------------------------- 4. offer
        def phone(ua=ANDROID_UA, width=375):
            c = browser.new_context(viewport={"width": width, "height": 800},
                                    user_agent=ua, bypass_csp=True)
            c.add_cookies([{"name": "tb_session", "value": env.new_cookie(),
                            "url": env.base}])
            p = c.new_page()
            p.goto(env.base, wait_until="domcontentloaded")
            p.wait_for_selector(".composer__ta", timeout=20000)
            p.wait_for_timeout(1200)
            return c, p

        app_btn_sel = '.header__update-btn[data-update-kind="app"]'

        c, p = phone()
        check("no offer before the server has built an app",
              p.locator(".app-offer").count() == 0
              and not p.locator(app_btn_sel).is_visible())
        c.close()

        info = json.loads(__import__("requests").get(env.base + "/api/android",
                                                     timeout=10).text)
        (ANDROID_DIR / "troubadour.apk").write_bytes(b"PK-test")
        (ANDROID_DIR / "build.json").write_text(json.dumps({
            "version": "0.1.0", "version_code": 10, "web_build": info["web_build"], "size": 7,
            "signer": "aaaaaaaaaaaaaaaa", "sha256": "00" * 32, "built_at": time.time()}))

        c, p = phone()
        btn = p.locator(app_btn_sel)
        check("an Android phone in the browser is offered the app via navbar indicator (#43)",
              p.locator(".app-offer").count() == 0 and btn.is_visible())
        p.screenshot(path=str(Path(env.tmp) / "offer_375.png"))
        if btn.is_visible():
            btn.click()
            p.wait_for_selector(".update-modal", timeout=4000)
            p.locator(".update-modal button:has-text('Never show again')").click()
        p.reload(wait_until="domcontentloaded")
        p.wait_for_selector(".composer__ta", timeout=20000)
        p.wait_for_timeout(1200)
        check("'Never show again' sticks across a reload (#43)",
              not p.locator(app_btn_sel).is_visible())
        c.close()

        c, p = phone(ua="Mozilla/5.0 (X11; Linux x86_64) Chrome/131.0", width=1280)
        check("a desktop browser is never offered the app",
              p.locator(".app-offer").count() == 0
              and not p.locator(app_btn_sel).is_visible())
        c.close()

        # ---------------------------------------------------- 5. in the app
        same = " TroubadourSigner/aaaaaaaaaaaaaaaa"
        c, p = phone(ua=ANDROID_UA + f" TroubadourAndroid/{info['web_build']}" + same
                     + " TroubadourAppCode/10")
        check("inside an up-to-date app there is no offer",
              p.locator(".app-offer").count() == 0
              and not p.locator(app_btn_sel).is_visible())
        c.close()
        c, p = phone(ua=ANDROID_UA + " TroubadourAndroid/0000000000000000" + same
                     + " TroubadourAppCode/5")
        has_upd = p.locator(app_btn_sel).is_visible()
        modal_ok = False
        if has_upd:
            p.locator(app_btn_sel).click()
            p.wait_for_selector(".update-modal", timeout=4000)
            modal_ok = "newer version" in p.locator(".update-modal").inner_text()
            p.locator(".update-modal button:has-text('Close')").click()
        check("inside an older app signed with the same key it offers the update (#43)",
              has_upd and modal_ok and p.locator(app_btn_sel).is_visible())
        p.evaluate("nav('settings')")
        p.wait_for_selector(".settings-android .android-app__cmd", timeout=10000)
        change = p.locator(".settings-android a[href='troubadour://setup']").count()
        check("inside the app, Settings offers Change server", change == 1)
        c.close()
        c, p = phone(ua=ANDROID_UA + " TroubadourAndroid/0000000000000000"
                     " TroubadourSigner/bbbbbbbbbbbbbbbb TroubadourAppCode/5")
        no_offer = (p.locator(".app-offer").count() == 0
                    and not p.locator(app_btn_sel).is_visible())
        p.evaluate("nav('settings')")
        p.wait_for_selector(".settings-android .android-app__cmd", timeout=10000)
        txt = p.locator(".settings-android").text_content()
        check("an app signed by another server is never offered an update",
              no_offer and "installed from a different server" in txt
              and p.locator(".settings-android a:has-text('Update the app')").count() == 0,
              txt[:200])
        c.close()

        # ---------------------------------------------------- 6. settings
        c, p = phone()
        p.evaluate("nav('settings')")
        p.wait_for_selector(".settings-android .android-app__cmd", timeout=10000)
        txt = p.locator(".settings-android").text_content()
        open_href = p.locator(".settings-android a:has-text('Open the app')").get_attribute("href")
        check("Settings: version, download, and the build command with no address",
              "version 0.1.0" in txt and "Download the app" in txt
              and txt.rstrip().endswith("scripts/build_android.sh"), txt[-160:])
        check("'Open the app' hands this server's address to the app",
              open_href == "troubadour://connect?server="
              + __import__("urllib.parse").parse.quote(env.base, safe=""), str(open_href))
        p.locator(".settings-android").scroll_into_view_if_needed()
        p.screenshot(path=str(Path(env.tmp) / "settings_android_375.png"))
        c.close()

        # in the app, signed out: the sign-in card offers Change server
        c = browser.new_context(viewport={"width": 375, "height": 800}, bypass_csp=True,
                                user_agent=ANDROID_UA
                                + f" TroubadourAndroid/{info['web_build']}" + same)
        p = c.new_page()
        p.goto(env.base, wait_until="domcontentloaded")
        p.wait_for_selector(".auth__card", timeout=20000)
        check("in the app, the sign-in card offers Change server",
              p.locator(".auth__card a[href='troubadour://setup']").count() == 1)
        c.close()
        # A fresh WebView has the UI bundle but no saved /api/me response.
        c = browser.new_context(viewport={"width": 375, "height": 812}, service_workers="block",
                                user_agent=ANDROID_UA + f" TroubadourAndroid/{info['web_build']}" + same)
        p = c.new_page()
        p.route("**/api/me", lambda route: route.abort("connectionrefused"))
        p.goto(env.base)
        p.wait_for_selector(".auth__card")
        p.screenshot(path=str(Path(env.tmp) / "android_unreachable.png"))
        retry = p.get_by_role("button", name="Retry", exact=True)
        card = p.locator(".auth__card")
        check("J13-E13 names server, offers recovery without sign-in or saved data",
              env.base in card.inner_text() and retry.is_visible()
              and card.locator("a[href='troubadour://setup']").is_visible()
              and not card.locator("form, input").count()
              and not p.locator("#conn-banner").is_visible(), card.inner_text())
        p.unroute("**/api/me")
        if retry.is_visible():
            retry.press("Enter")
            p.wait_for_selector(".auth__card input")
        check("Retry reaches sign-in when the server returns",
              not retry.count() and card.locator("input[type=password]").is_visible()
              and "reach your Troubadour server" not in card.inner_text())
        c.close()
        print("shots in", env.tmp)
        # 8. An older shell predates the split of settings-scheduled.js.
        c = browser.new_context(viewport={"width": 375, "height": 800})
        c.add_cookies([{"name": "tb_session", "value": env.new_cookie(), "url": env.base}])
        p = c.new_page()
        p.goto(env.base)
        p.wait_for_selector(".composer__ta")
        p.evaluate("navigator.serviceWorker.ready")
        p.reload()
        p.wait_for_selector(".composer__ta")
        p.evaluate("""async () => {
          const cache = await caches.open('tb-static-v1');
          const response = await cache.match('/');
          const html = await response.text();
          const old = html.replace('<script src="settings-scheduled.js"></script>', '');
          if (old === html) throw Error('scheduled script missing from current HTML');
          await cache.put('/', new Response(old, {headers: response.headers}));
          await cache.delete('/settings-scheduled.js');
        }""")

        def unavailable(route):
            if route.request.service_worker:
                route.abort("connectionfailed")
            else:
                route.continue_()

        c.route(env.base + "/", unavailable)
        c.route(env.base + "/settings-scheduled.js", unavailable)
        p.reload()
        p.wait_for_selector(".composer__ta")
        p.evaluate("nav('settings')")
        p.wait_for_function("""() => document.querySelector('.settings-cards') ||
                             document.body.innerText.includes('load this page')""")
        check("older shell still shows Settings with a scheduling warning",
              p.locator(".settings-android").is_visible()
              and "Scheduled tasks unavailable" in p.locator("body").inner_text()
              and not p.locator("#cron-add").count())
        c.unroute(env.base + "/settings-scheduled.js", unavailable)
        p.evaluate("nav('chat')")
        p.wait_for_selector(".composer__ta")
        p.evaluate("nav('settings')")
        p.wait_for_function("""() => document.querySelector('#cron-add') ||
                             document.body.innerText.includes('load this page')""")
        check("reopening Settings recovers scheduling without reloading the shell",
              p.locator("#cron-add").count() == 1
              and "Scheduled tasks unavailable" not in p.locator("body").inner_text())
        c.close()
        browser.close()
finally:
    env.stop()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
