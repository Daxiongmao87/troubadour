"""J04, J06, J07, J12: empty views, goal edits, and recoverable load errors."""

from playwright.sync_api import sync_playwright

from journey_kit import Ctx, Env


def exercise(env, browser, vp, theme):
    """Use the real server except when forcing an approval list outage."""
    ctx = Ctx(env, browser, vp, f"views-{theme}")
    page = ctx.page(dark=theme == "dark", reduced=True)
    results = []

    def check(name, ok):
        print("PASS" if ok else "FAIL", vp, theme, name, flush=True)
        results.append(ok)

    def visit(view):
        page.locator(f'[data-tab="{view}"]').click()
        page.locator(".skeleton").wait_for(state="detached")

    try:
        visit("goals")
        page.locator(".page-head__actions button").click()
        dialog = page.locator(".modal__card")
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")
        ctx.shot(page, "after-escape")
        add = page.locator(".page-head__actions button")
        check("Esc returns to Add", add.evaluate("e => e === document.activeElement"))
        add.press("Enter")
        title = "Review" * 24
        dialog.locator("input").first.fill(title)
        dialog.locator('input[type="checkbox"]').check()
        ctx.shot(page, "new")
        check("fields have labels", dialog.locator("input, select").evaluate_all(
            "els => els.length === 4 && els.every(e => e.labels.length === 1)"))
        dialog.get_by_text("Save", exact=True).click()
        row = page.locator(".goal-row")
        row.wait_for()
        ctx.shot(page, "created")
        check("Done on creation", row.locator("input").is_checked())
        check("long title fits", row.evaluate("e => e.scrollWidth <= e.clientWidth"))
        dots = row.locator(".goal__del")
        if vp == "m":
            check("touch targets", row.locator("label, .goal__del").evaluate_all(
                "els => els.length === 2 && els.every(e => e.offsetHeight >= 44 && e.offsetWidth >= 44)"))
        dots.press("Enter")
        ctx.shot(page, "menu")
        check("menu fits", page.locator(".menu").evaluate(
            "e => e.getBoundingClientRect().bottom <= document.querySelector('.content').getBoundingClientRect().bottom"))
        with page.expect_response("**/api/goals"):
            page.get_by_text("Move to Tracking", exact=True).click()
        row.wait_for()
        check("moved", "Tracking" in row.locator("..").locator("h3").inner_text())
        dots.press("Enter")
        with page.expect_response("**/api/goals/*"):
            page.locator(".menu button").first.press("Enter")
        add.focus()
        page.keyboard.press("Escape")
        check("closed menu leaves focus alone", add.evaluate("e => e === document.activeElement"))
        ctx.shot(page, "reopened")
        with page.expect_response("**/api/goals/*"):
            row.locator("input").press("Space")
        date = row.locator(".g__sub").inner_text()
        for action, text in [("Rename", "Read a book"), ("Add detail", "Chapter one"),
                             ("Add detail", "")]:
            dots.press("Enter")
            page.locator(".menu button", has_text=action).click()
            field = dialog.locator("input")
            field.fill(text)
            with page.expect_response("**/api/goals/*"):
                field.press("Enter")
            ctx.shot(page, action.replace(" ", "-") if text else "cleared")
            if action == "Rename":
                check("renamed checkbox", row.get_by_role("checkbox", name="Done: " + text).count())
            else:
                check("detail" if text else "date restored", row.locator(".g__sub").inner_text() == (text or date))
        page.reload()
        row.wait_for()
        check("saved move and completion", "Tracking" in row.locator("..").locator("h3").inner_text()
              and row.locator("input").is_checked())
        dots.click()
        page.locator(".menu .danger").click()
        ctx.shot(page, "confirm")
        with page.expect_response("**/api/goals/*"):
            page.locator(".menu .danger").click()
        ctx.shot(page, "empty")
        hints = page.locator(".empty--section").all_inner_texts()
        check("both sections explain how to add", len(set(hints)) == 2 and all("Add" in h for h in hints))
        for view in ("projects", "library"):
            visit(view)
            page.locator(".empty__title").wait_for()
            ctx.shot(page, view)
            button = page.locator(".empty").get_by_role("button", name="Open chat")
            check(view + " offers chat", button.is_visible())
            if button.count():
                button.press("Enter")
                page.locator(".composer__ta").wait_for()
                ctx.shot(page, view + "-chat")
        page.route("**/api/approvals", lambda r: r.fulfill(status=503, json={"detail": "Unavailable"}))
        visit("approvals")
        page.locator(".empty__title").wait_for()
        ctx.shot(page, "unavailable")
        retry = page.get_by_role("button", name="Try again")
        check("failure offers retry", retry.is_visible() and "Nothing to approve" not in page.inner_text("body"))
        page.unroute("**/api/approvals")
        if retry.count():
            retry.click()
            page.get_by_text("Nothing to approve", exact=True).wait_for()
            ctx.shot(page, "approvals")
        check("no script errors", not page.errors)
        return all(results)
    finally:
        ctx.close()


if __name__ == "__main__":
    env = Env(seed=lambda store, uid, chat: store.claim_greeting(uid)).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            passed = [exercise(env, browser, vp, theme)
                      for vp in ("m", "d") for theme in ("light", "dark")]
            browser.close()
            raise SystemExit(0 if all(passed) else 1)
    finally:
        env.stop()
