"""J03-E01: distinguish empty history from a failed read and protect drafts."""
from journey_kit import Ctx, Env, VIEWPORTS
from playwright.sync_api import sync_playwright


def exercise(ctx, dark):
    """Replay a failed read, a retry and composition on a configured empty chat."""
    page = ctx.page(dark=dark, reduced=True)
    box = page.locator(".composer__ta")
    box.wait_for()
    history = "**/api/chats/*/events?after=0"
    page.route(history, lambda route: route.fulfill(status=503, json={"detail": "Unavailable"}))
    with page.expect_response(history):
        page.reload()
    box.fill("A draft")
    ctx.shot(page, "failed")
    retry = page.get_by_role("button", name="Try again")
    failed = retry.is_visible()
    page.unroute(history)
    if failed:
        with page.expect_response(history):
            retry.click()
        page.locator(".chat__scroll .empty__title").wait_for()
    ctx.shot(page, "empty")
    empty = page.locator(".chat__scroll .empty__title").is_visible()
    kept = box.input_value() == "A draft"
    box.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    composing = box.input_value() == "A draft"
    if composing:
        box.press("Enter")
    page.locator(".bubble--user").first.wait_for()
    ctx.shot(page, "sent")
    sent = not page.locator(".chat__scroll .empty__title").is_visible() and not box.input_value()
    checks = dict(retry=failed, guidance=empty, draft=kept, composition=composing,
                  sent=sent, clean=not page.errors)
    print("PASS" if all(checks.values()) else "FAIL", ctx.edge_id, ctx.vp, checks, flush=True)
    return all(checks.values())


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        results = []
        for viewport in VIEWPORTS:
            for theme in ("light", "dark"):
                env = Env(seed=lambda store, uid, chat: store.claim_greeting(uid)).start()
                ctx = Ctx(env, browser, viewport, "chat-start-" + theme)
                try:
                    results.append(exercise(ctx, theme == "dark"))
                finally:
                    ctx.close()
                    env.stop()
        browser.close()
        raise SystemExit(0 if all(results) else 1)
