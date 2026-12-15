"""Recheck stale Settings actions and the native install button when device metadata changes."""
from pathlib import Path
from playwright.sync_api import sync_playwright
from journey_kit import Env

info = dict(available=True, version_code=2, version="1.1.0", min_sdk=30,
            abis=["arm64-v8a"], url="/android/troubadour.apk", app_build="bbbb")
shots = Path(__file__).resolve().parents[1] / "shots" / "native-compat"
shots.mkdir(parents=True, exist_ok=True)
env = Env(seed=lambda store, uid, chat: store.claim_greeting(uid)).start()
try:
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            for theme in ("light", "dark"):
                ctx = browser.new_context(viewport={"width": width, "height": 812},
                                          user_agent="Android 14 TroubadourAndroid/aaaa TroubadourAppCode/1",
                                          service_workers="block")
                ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
                ctx.route("**/api/android", lambda r: r.fulfill(json=info))
                p = ctx.new_page()
                p.add_init_script(f"localStorage.setItem('tb-theme','{theme}')")
                p.add_init_script("""window.installs=0; window.TroubadourApp={
                  installedVersionCode:()=>1,installUpdate:()=>{window.installs++;return true;},
                  requestDeviceProfile:()=>window.__troubadourDeviceProfile({sdk:34,abis:['arm64-v8a']})
                };""")
                p.goto(env.base + "/#settings", wait_until="networkidle")
                button = p.get_by_role("button", name="Update the app", exact=True)
                button.wait_for()
                p.evaluate("_apkDevice = {sdk:28,abis:['arm64-v8a']}")
                button.click()
                p.screenshot(path=shots / f"{width}-{theme}.png")
                assert not p.locator(".update-modal").count(), "stale Settings action opened an install modal"
                p.evaluate("info => openNativeUpdateModal(info)", info)
                assert not p.locator(".update-modal").count(), "direct modal bypass"
                p.evaluate("_apkDevice = {sdk:34,abis:['arm64-v8a']}")
                p.evaluate("info => openNativeUpdateModal(info)", info)
                install = p.locator(".update-modal .btn--primary")
                install.wait_for()
                p.evaluate("_apkDevice = {sdk:34,abis:['x86']}")
                install.click()
                assert p.evaluate("window.installs") == 0, "stale install invoked bridge"
                assert not p.locator(".update-modal").count()
                print("PASS", width, theme, "Settings, direct entry and stale install")
                ctx.close()
        browser.close()
finally:
    env.stop()
