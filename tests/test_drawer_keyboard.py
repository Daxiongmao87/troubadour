"""J10-E05: open and dismiss Chats by keyboard, touch and rotation."""
from journey_kit import Ctx, Env, VIEWPORTS
from playwright.sync_api import sync_playwright


def exercise(ctx, dark):
    """Closed drawers leave the keyboard path. Docked sidebars remain available."""
    page = ctx.page(dark=dark, reduced=True)
    page.locator(".composer__ta").wait_for()
    burger = page.locator(".hamburger")
    new = page.locator(".sidebar__new")
    close = page.locator(".sidebar__close")
    results = []

    def check(name, ok):
        print("PASS" if ok else "FAIL", ctx.edge_id, name, flush=True)
        results.append(ok)

    def focused(locator):
        return locator.evaluate("e => e === document.activeElement")

    def closed():
        return new.evaluate("e => e.getBoundingClientRect().right <= 0") and not focused(new)

    burger.focus()
    ctx.shot(page, "closed")
    check("no shadow from closed drawer", page.locator(".sidebar").evaluate(
        "e => getComputedStyle(e).boxShadow === 'none'"))
    new.evaluate("e => e.focus()")
    check("hidden controls cannot receive focus", focused(burger))
    burger.press("Enter")
    ctx.shot(page, "opened")
    check("keyboard moves inside", focused(new) and burger.get_attribute("aria-expanded") == "true")
    check("footer touch targets", page.locator(".sidebar__foot button").evaluate_all(
        "buttons => buttons.every(b => b.offsetHeight >= 40 && b.offsetWidth >= 40)"))
    page.keyboard.press("Shift+Tab")
    check("close control reached", close.is_visible() and focused(close))
    page.keyboard.press("Shift+Tab")
    check("focus wraps inside", focused(page.locator(".sidebar__foot button").last))
    page.keyboard.press("Escape")
    ctx.shot(page, "escape")
    check("Escape restores opener", focused(burger) and closed()
          and burger.get_attribute("aria-expanded") == "false")
    burger.tap()
    close.tap()
    check("touch dismissal", focused(burger) and closed())
    burger.tap()
    page.set_viewport_size(VIEWPORTS["d"])
    page.locator(".sidebar__scrim").wait_for(state="detached")
    ctx.shot(page, "docked")
    check("docked sidebar", new.is_visible() and not close.is_visible()
          and not page.locator(".sidebar__scrim").count())
    page.set_viewport_size(VIEWPORTS["m"])
    ctx.shot(page, "mobile")
    check("closed after resize", closed() and not page.errors)
    burger.tap()
    side = page.locator(".thread", has_text="Trip notes")
    actions = side.locator(".thread__del")
    check("chat action targets", actions.evaluate_all(
        "bs => bs.length === 2 && bs.every(b => b.offsetWidth >= 40 && b.offsetHeight >= 40)"))
    side.locator(".thread__title").tap()
    page.locator(".composer__ta").wait_for()
    burger.tap()
    ctx.shot(page, "side")
    # Refresh before Undo, as a socket reconnect does, without racing the timer.
    result = page.evaluate("""async () => {
        const row = [...document.querySelectorAll('.thread')].find(
            r => r.textContent.includes('Trip notes'));
        row.querySelector('[aria-label="Delete chat"]').click();
        try {
            const connected = new URL(state.ws.url).pathname === '/ws/chat/' + state.chatId;
            await loadChats();
            return {connected, hidden: !document.querySelector('.thread[data-chat-id="'
                + row.dataset.chatId + '"]')};
        } finally {
            document.querySelector('.toast__action').click();
        }
    }""")
    check("fallback socket follows active chat", result["connected"])
    check("refresh respects pending removal", result["hidden"])
    burger.tap()
    side.wait_for()
    ctx.shot(page, "undo")
    check("undo restores chat", side.count() == 1)
    return all(results)


if __name__ == "__main__":
    def seed(store, uid, chat):
        store.claim_greeting(uid)
        store.chat_create(uid, "Trip notes", "side")

    env = Env(seed=seed).start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            passed = []
            for theme in ("light", "dark"):
                ctx = Ctx(env, browser, "m", "drawer-" + theme)
                try:
                    passed.append(exercise(ctx, theme == "dark"))
                finally:
                    ctx.close()
            browser.close()
            raise SystemExit(0 if all(passed) else 1)
    finally:
        env.stop()
