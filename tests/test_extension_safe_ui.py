"""Exercise session-only suspension through the core chat and settings surfaces."""
from pathlib import Path

import requests
from journey_kit import Env, edge, run
from playwright.sync_api import expect, sync_playwright

def open_extensions(page, width):
    if width <= 600:
        page.get_by_role("button", name="Open the chat list").press("Enter")
    page.get_by_role("button", name="Settings", exact=True).press("Enter")
    page.get_by_role("navigation", name="Settings sections").get_by_role(
        "button", name="Extensions", exact=True).press("Enter")
    return page.locator("#settings-extensions")


def return_to_chat(page):
    page.locator('.header__tabs [data-tab="chat"]').press("Enter")
    page.locator(".composer__ta").wait_for()


def chat_status(page):
    return page.locator(".composer .extension-status")


shots = Path(__file__).resolve().parents[1] / "shots" / "extension-safe"
shots.mkdir(exist_ok=True, parents=True)
env = Env(seed=lambda store, uid, chat: store.claim_greeting(uid),
          steps=[{"role": "assistant", "content": "Still working on the reply. " * 60}],
          stream_delay=0.1, chunk=8).start()
try:
    url = env.base + "/api/extensions/safe"
    assert requests.post(url, json={"safe": True}).status_code == 401
    with env.session() as session:
        assert session.get(url).json()["safe"] is False
        assert session.post(url, json={"safe": "false"}).status_code == 400
        assert session.post(url, json={"safe": True}, headers={"Origin": "https://invalid.test"}).status_code == 403
        other = env.store.create_user("other@example.test", "fixture")
        saved = session.post(url, json={"safe": True, "user_id": other})
        assert saved.status_code == 400 and not env.store.extension_state(other)[0]
        assert session.post(url, json={"safe": True}).json()["safe"]
        assert not env.store.extension_state(other)[0]
        assert session.post(url, json={"safe": False, "generation": 0}).status_code == 409
        previous = session.get(url).json()["generation"]
        assert session.post(url, json={"safe": True}).json()["safe"]
        assert session.post(url, json={"safe": False, "generation": previous}).status_code == 409
        current = session.get(url).json()
        assert session.post(url, json={"safe": False, "generation": current["generation"]}).json()["safe"] is False
        print("PASS session, origin, stale requests and account isolation")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width in (375, 1280):
            for theme in ("dark", "light"):
                ctx = browser.new_context(viewport={"width": width, "height": 812}, service_workers="block")
                ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
                page = ctx.new_page()
                page.add_init_script(f"localStorage.setItem('tb-theme','{theme}')")
                page.goto(env.base, wait_until="networkidle")
                key = f"{width}-{theme}"
                assert not page.locator(".composer .extension-actions").count()
                expect(chat_status(page)).to_have_text("")
                page.screenshot(path=shots / f"{key}-chat.png")
                if key == "375-dark":
                    draft = page.locator(".composer__ta")
                    draft.fill("Keep the current turn going.")
                    draft.press("Enter")
                    expect(page.get_by_role("button", name="Stop the running turn")).to_be_visible()
                    page.locator(".composer__file").set_input_files({
                        "name": "draft-note.txt", "mimeType": "text/plain", "buffer": b"Draft attachment",
                    })
                    expect(page.get_by_text("draft-note.txt", exact=True)).to_be_visible()
                page.locator(".composer__ta").fill("Keep this draft")
                settings = open_extensions(page, width)
                pause = settings.get_by_role("button", name="Pause extensions", exact=True)
                pause.press("Enter")
                settings.get_by_text("Extensions paused", exact=True).wait_for()
                return_to_chat(page)
                expect(chat_status(page)).to_have_text("Extensions paused")
                assert not page.locator(".composer .extension-actions").count()
                assert page.locator(".composer__ta").input_value() == "Keep this draft"
                if key == "375-dark":
                    expect(page.get_by_text("draft-note.txt", exact=True)).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                page.screenshot(path=shots / f"{key}-paused.png")
                page.reload()
                expect(chat_status(page)).to_have_text("Extensions paused")
                settings = open_extensions(page, width)
                resume = settings.get_by_role("button", name="Resume extensions", exact=True)
                resume.wait_for()
                expect(resume).to_be_in_viewport()
                page.screenshot(path=shots / f"{key}-settings.png")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                resume.click()
                expect(settings.get_by_role("button", name="Pause extensions")).to_be_enabled()
                assert not env.store.extension_state(env.uid)[0]

                # A persisted pause with unconfirmed worker cancellation must
                # offer Retry and Check progress, not Resume.
                def stopping(route):
                    if route.request.method == "POST":
                        route.fulfill(status=409, json={"detail": "Worker cancellation unconfirmed"})
                    else:
                        route.fulfill(json={"safe": True, "active": 1, "admin": False, "packages": []})

                page.route("**/api/extensions/*", stopping)
                pause.click()
                settings.get_by_role("button", name="Retry").click()
                progress = settings.get_by_role("button", name="Check progress", exact=True)
                progress.wait_for()
                assert not resume.count()
                progress.click()
                settings.get_by_text("Stopping extensions…", exact=True).wait_for()
                return_to_chat(page)
                expect(chat_status(page)).to_have_text("Stopping extensions…")
                assert not page.locator(".composer .extension-actions").count()
                page.unroute("**/api/extensions/*", stopping)
                page.route("**/api/extensions/safe", lambda route: route.fulfill(status=503))
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(chat_status(page)).to_have_text("Extension status unavailable")
                assert not page.locator(".composer .extension-actions").count()
                page.unroute("**/api/extensions/safe")
                page.route("**/api/extensions/*", lambda route: route.fulfill(
                    json={"safe": True, "active": 0, "admin": True, "packages": []}))
                page.evaluate("window.dispatchEvent(new Event('focus'))")
                expect(chat_status(page)).to_have_text("Paused by administrator")
                settings = open_extensions(page, width)
                settings.get_by_text("Paused by administrator", exact=True).wait_for()
                assert not settings.get_by_role("button", name="Resume extensions").count()
                print("PASS", key, "keyboard, draft, reload, reflow, progress, error and administrator")
                ctx.close()
        browser.close()
finally:
    env.stop()


# The journey runner also records these two flows independently for coverage.


def seed_history(store, uid, chat):
    store.claim_greeting(uid)
    store.events_append(chat, "user_message", {"text": "Show the harvest."})
    store.events_append(chat, "card", {
        "extension": {"id": "example.echo", "version": "1.0.0", "digest": "a" * 64},
        "spec": {"version": 1, "title": "Harvest", "components": [
            {"type": "chart", "kind": "bar", "label": "Crates", "values": [12, 18, 16]}]},
    })
    store.events_append(chat, "assistant_message", {"text": "Here are the totals."})


@edge("J03-E28", vps=("d", "m"))
def pause_chat(ctx):
    with ctx.env.session() as session:
        url = ctx.env.base + "/api/extensions/safe"
        generation = session.get(url).json()["generation"]
        session.post(url, json={"safe": False, "generation": generation}).raise_for_status()
    page = ctx.page()
    saved = page.locator(".chat-card").get_by_text("Saved extension output · example.echo 1.0.0", exact=True)
    saved.wait_for()
    draft = page.locator(".composer__ta")
    draft.fill("A draft")
    settings = open_extensions(page, ctx.size["width"])
    settings.get_by_role("button", name="Pause extensions", exact=True).press("Enter")
    settings.get_by_text("Extensions paused", exact=True).wait_for()
    return_to_chat(page)
    paused = chat_status(page)
    expect(paused).to_have_text("Extensions paused")
    expect(saved).to_be_visible()
    expect(saved).to_be_in_viewport(ratio=1)
    ctx.shot(page)
    kept = draft.input_value() == "A draft"
    page.reload()
    expect(paused).to_have_text("Extensions paused")
    expect(saved).to_be_visible()
    expect(saved).to_be_in_viewport(ratio=1)
    ctx.shot(page, "history")
    return kept and not page.errors, f"draft retained={kept}, paused after reload, saved source visible"


@edge("J09-E17", vps=("d", "m"))
def resume_settings(ctx):
    with ctx.env.session() as session:
        session.post(ctx.env.base + "/api/extensions/safe", json={"safe": True}).raise_for_status()
    page = ctx.page()
    expect(chat_status(page)).to_have_text("Extensions paused")
    settings = open_extensions(page, ctx.size["width"])
    resume = settings.get_by_role("button", name="Resume extensions", exact=True)
    resume.wait_for()
    visible = resume.evaluate("e => e.getBoundingClientRect().top < innerHeight")
    ctx.shot(page)
    resume.click()
    settings.get_by_role("button", name="Pause extensions", exact=True).wait_for()
    return_to_chat(page)
    expect(chat_status(page)).to_have_text("")
    return visible and not page.errors and not ctx.env.store.extension_state(ctx.env.uid)[0], "resumed in Settings"


if __name__ == "__main__":
    raise SystemExit(run(lambda group: Env(seed=seed_history),
                         ("J03-E28", "J09-E17"), only_registered=True))
