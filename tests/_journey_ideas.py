"""Check that snoozing and dismissing an agent idea survive reloads."""
from playwright.sync_api import expect


def snooze_and_dismiss(ctx, go):
    pg = ctx.page()
    go(ctx, pg, "ideas")
    title = "Agent suggestion B"
    card = pg.locator(".card").filter(has_text=title)

    def act(action):
        with pg.expect_response(lambda r: r.request.method == "POST" and "/api/ideas/" in r.url,
                                timeout=10000) as response:
            card.locator(f"[data-action={action}]").click()
        assert response.value.ok, f"{action} HTTP {response.value.status}"
        expect(card).to_have_count(0)
        pg.reload()
        go(ctx, pg, "ideas")

    act("snooze")
    section = pg.locator(".section").filter(has=pg.locator(".section__title:text-is('Snoozed')"))
    expect(section.locator(".card").filter(has_text=title).locator("[data-action=unsnooze]")).to_be_visible(
        timeout=10000)
    act("dismiss")
    expect(pg.locator(".card:has-text('Agent suggestion A')")).to_be_visible(timeout=10000)
    expect(card).to_have_count(0)
    rows = ctx.env.store.idea_dismissals(ctx.env.uid)
    return any(row["title"] == title for row in rows), "checked Snoozed, then Never after reload"
