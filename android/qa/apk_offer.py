"""J13-E18. Verify the shell profile, navbar indicator and install offer."""
import time


def check(page, dot, has, shot, edge):
    offered = has(page, dot, 30000)
    app_btn = ".header__update-btn[data-update-kind=app]"
    named = page.evaluate(
        "document.querySelector('" + app_btn + "')?.getAttribute('aria-label') || ''")
    offer = ".update-modal:has-text('newer version')"
    opened = has(page, offer, 1000)
    if not opened:
        page.evaluate("document.querySelector('" + app_btn + "')?.click()")
        opened = has(page, offer, 15000)
        if opened:
            # Leave it the way a reader would: Dismiss/Esc, not Install
            # (there is no real APK to install in this harness).
            page.evaluate("document.querySelectorAll('.update-modal__actions button,"
                          " .update-modal__link').forEach(b => { if (!/Install/i"
                          ".test(b.textContent)) b.click() })")
            time.sleep(1)
    shot("E18_update_offered")
    profile = page.evaluate("!!(_apkDevice?.sdk && _apkDevice.abis.length && "
                            "_apkDevice.sdk >= _updState.androidInfo.min_sdk && _updState.androidInfo.min_sdk > 0)")
    edge("E18", bool(offered) and bool(opened) and profile, "profile=" + repr(profile)
         + " dot=" + str(bool(offered)) + " name=" + repr(named)
         + " offer=" + str(bool(opened)))
