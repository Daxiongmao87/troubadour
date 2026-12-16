"""Account tool selection and display-only contribution journeys (#173)."""
import os
import sys
from unittest.mock import patch

from journey_kit import Env, edge, run
from test_extension_runtime import install

from server.extension_broker import Broker

CHART = {"version": 1, "title": "Harvest", "components": [
    {"type": "chart", "kind": "bar", "label": "Crates", "values": [12, 18, 16]}]}


class Chart:
    def run(self, files, meta, value):
        return {"extension_card": CHART if value == "chart" else {"components": [{"type": "script"}]}}


def seed(store, uid, chat):
    store.claim_greeting(uid)
    digest = install(store, uid)
    broker = Broker(store, Chart)
    broker.grant(uid, digest, True, 0)
    lease = broker.lease(uid, digest)
    cards = []

    def emit(kind, payload):
        cards.append(store.events_append(chat, kind, payload))

    assert not broker.dispatch(uid, lease, {"value": "invalid"}, emit)[0]
    assert not cards
    assert broker.dispatch(uid, lease, {"value": "chart"}, emit)[0]
    assert len(cards) == 1
    broker.grant(uid, digest, False, 1)


@edge("J03-E29", vps=("d", "m"))
def chart(ctx):
    for dark in (False, True):
        page = ctx.page(dark=dark)
        card = page.locator(".chat-card")
        card.get_by_text("Saved extension output · example.echo 1.0.0", exact=True).wait_for()
        card.get_by_text("Chart data", exact=True).press("Enter")
        card.get_by_role("cell", name="18", exact=True).wait_for()
        assert not card.locator("a, input, iframe").count()
        ctx.shot(page, "dark" if dark else "light")
        assert not page.errors
        page.close()
    return True, "approved chart, source, keyboard data, rejected component"


@edge("J09-E19", vps=("d", "m"))
def manage(ctx):
    for dark in (False, True):
        page = ctx.page(dark=dark)
        page.evaluate("state.pendingSettingsSection='extensions'; nav('settings')")
        root = page.locator("#settings-extensions")
        enable = root.get_by_role("button", name="Enable example.echo 1.0.0", exact=True)
        disable = root.get_by_role("button", name="Disable example.echo 1.0.0", exact=True)
        enable.press("Enter")
        page.get_by_role("button", name="Enable tool", exact=True).press("Enter")
        disable.wait_for()
        page.reload(wait_until="networkidle")
        page.evaluate("state.pendingSettingsSection='extensions'; nav('settings')")
        disable.wait_for()
        root.evaluate("e => e.scrollIntoView()")
        theme = "dark" if dark else "light"
        ctx.shot(page, theme + "-enabled")
        root.locator("summary").press("Enter")
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        root.get_by_role("button", name="Pause extensions", exact=True).click()
        root.get_by_text("Suspended", exact=True).wait_for()
        assert not disable.count()
        assert root.locator("details[open] code").inner_text().startswith("SHA-256 ")
        root.locator("summary").press("Enter")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        ctx.shot(page, theme + "-paused")
        root.get_by_role("button", name="Resume extensions", exact=True).click()
        disable.click()
        enable.wait_for()
        assert not ctx.env.store.extension_grants(ctx.env.uid)
        assert not page.errors
        page.close()
    return True, "enable, reload, suspend, explicit resume and revoke"


if __name__ == "__main__":
    with patch.dict(os.environ, TROUBADOUR_EXTENSION_IMAGE="sha256:" + "1" * 64,
                    TROUBADOUR_EXTENSION_OUTPUT_BYTES="1024",
                    TROUBADOUR_EXTENSION_MAX_CPU_MILLIS="1000",
                    TROUBADOUR_EXTENSION_MAX_MEMORY_BYTES="268435456",
                    TROUBADOUR_EXTENSION_MAX_PROCESSES="8",
                    TROUBADOUR_EXTENSION_MAX_SECONDS="10"):
        sys.exit(run(lambda _: Env(seed=seed), ("J03-E29", "J09-E19"), only_registered=True))
