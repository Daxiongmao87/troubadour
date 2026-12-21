"""J09-E03/E04/E09/E12: Settings keyboard navigation and memory editor feedback."""

from journey_kit import Ctx, Env, VIEWPORTS
from playwright.sync_api import sync_playwright


def check(ctx, theme):
    """Follow section links and edit a file via the Proactive shortcut."""
    pg = ctx.page(dark=theme == "dark")
    pg.wait_for_selector(".sidebar", state="attached")
    pg.evaluate("nav('settings')")
    pg.wait_for_selector(".mem-stamp")
    rail = pg.locator(".settings-nav")
    controls = pg.locator(".settings-nav button, .memory-tabs button, .settings-save")
    targets = controls.evaluate_all("bs => bs.every(b => b.offsetHeight >= 40)")
    ctx.shot(pg, theme + "-start")
    dest = rail.get_by_role("button", name="Appearance")
    dest.press("Enter")
    ctx.shot(pg, theme + "-appearance")
    heading = pg.locator("#settings-appearance h3")
    focused = heading.evaluate("h => document.activeElement === h")
    current = dest.get_attribute("aria-current") == "location"
    pg.keyboard.press("Tab")
    switch = pg.locator("#settings-appearance input").evaluate("i => i === document.activeElement")
    pg.locator(".settings-heartbeat button").click()
    pg.wait_for_selector(".memory-tabs .is-active:text-is('HEARTBEAT')")
    editor = pg.locator("#memory-ta")
    ctx.shot(pg, theme + "-shortcut")
    jumped = editor.evaluate("""t => t === document.activeElement &&
        t.getBoundingClientRect().top >= document.querySelector('.content').getBoundingClientRect().top &&
        t.getBoundingClientRect().bottom <= document.querySelector('.content').getBoundingClientRect().bottom""")
    highlighted = rail.locator('[aria-current="location"]').inner_text() == "Memory files"
    aligned = pg.locator(".settings-actions").evaluate("""a =>
        a.firstElementChild.offsetTop === a.lastElementChild.offsetTop""")
    editor.fill("Review calendar " + theme + ctx.vp)
    ctx.shot(pg, theme + "-edited")
    marked = "Unsaved changes" in pg.locator("#settings-memory-files").inner_text()
    pg.get_by_role("button", name="Save HEARTBEAT", exact=True).click()
    pg.wait_for_selector(".toast:has-text('memory saved')")
    saved = "Unsaved changes" not in pg.locator("#settings-memory-files").inner_text()
    ctx.shot(pg, theme + "-saved")
    pg.route("**/api/memory/SOUL", lambda r: r.fulfill(status=500, json={}))
    with pg.expect_response("**/api/memory/SOUL"):
        pg.get_by_role("button", name="SOUL", exact=True).click()
    pg.wait_for_selector(".toast--error")
    ctx.shot(pg, theme + "-error")
    kept = pg.locator(".memory-tabs .is-active").inner_text() == "HEARTBEAT"
    feedback = pg.locator(".toast--error").is_visible()
    results = dict(focused=focused, current=current, switch=switch, jumped=jumped,
                   marked=marked, saved=saved, kept=kept, feedback=feedback, clean=not pg.errors,
                   highlighted=highlighted, aligned=aligned)
    if ctx.vp == "m":
        results["targets"] = targets
    ok = all(results.values())
    print("PASS" if ok else "FAIL", ctx.vp, theme, results)
    return ok


if __name__ == "__main__":
    env = Env().start()
    try:
        results = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            for vp in VIEWPORTS:
                for theme in ("light", "dark"):
                    ctx = Ctx(env, browser, vp, "settings-polish")
                    try:
                        results.append(check(ctx, theme))
                    finally:
                        ctx.close()
            browser.close()
        raise SystemExit(0 if all(results) else 1)
    finally:
        env.stop()
