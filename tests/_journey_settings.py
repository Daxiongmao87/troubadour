"""Browser steps for the settings and accessibility journeys."""
import json
import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import expect

from journey_kit import wait_sel


def _settings(ctx):
    page = ctx.page()
    wait_sel(page, ".composer__ta")
    page.evaluate("nav('settings')")
    wait_sel(page, ".settings-priority")
    return page


def _call(ctx, path, body=None):
    """The stored state, read and set through the account's own API."""
    with ctx.env.session() as session:
        url = f"{ctx.env.base}/api/{path}"
        reply = session.get(url, timeout=10) if body is None else session.put(url, json=body, timeout=10)
        reply.raise_for_status()
        return reply.json()


class _Viewer(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.viewers += "autoconnect=true" in self.path
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        # A connected noVNC frame. The sign-in contract is exercised separately.
        self.wfile.write(b"""<!doctype html><html class="noVNC_connected"><title>Viewer</title>
            <div id="noVNC_status"></div><div id="noVNC_credentials_dlg" hidden>
            <input id="noVNC_password_input"><button id="noVNC_credentials_button"></button></div>""")

    def log_message(self, *args):
        pass


@contextmanager
def _viewer():
    """A desktop viewer that answers, so the pane is live as it is in use."""
    http = ThreadingHTTPServer(("127.0.0.1", 0), _Viewer)
    http.viewers = 0   # times the pane opened the viewer
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield http
    finally:
        http.shutdown()
        http.server_close()


def sandbox_stops(ctx):
    with _viewer() as viewer:
        return _sandbox_stops(ctx, viewer)


def _sandbox_stops(ctx, viewer):
    """Stop through the real route while the pane is open, in both modes."""
    folder = ctx.env.tmp / f"stop-{ctx.vp}"
    folder.mkdir()
    stopped, calls = folder / "stopped", folder / "calls"
    docker = ctx.env.tmp / "bin" / "docker"
    original = docker.read_text()

    def install(text):
        new = folder / "docker"
        new.write_text(text)
        new.chmod(0o755)
        new.replace(docker)

    install(f"""#!/usr/bin/env bash
case "$1" in
  inspect) if [ -e '{stopped}' ]; then echo exited; else echo running; fi;;
  stop) echo stop >> '{calls}'; touch '{stopped}';;
  start) echo start >> '{calls}'; rm '{stopped}';;
  port) echo "6080/tcp -> 127.0.0.1:{viewer.server_port}";;
esac
""")
    try:
        page = ctx.page()
        page.locator(".header__toggle").click()
        control, reason = page.locator(".pane__takeover"), page.locator(".pane__hint")
        start = page.locator(".pane__status").get_by_role("button", name="Start", exact=True)

        def live(viewers):
            expect(control).to_be_enabled(timeout=20000)
            expect(reason).to_be_hidden()
            expect(page.locator(".pane__frame")).to_be_visible()
            expect(page.locator(".pane__chip")).to_have_text("live")
            # A restarted desktop needs a new viewer connection, not the dead one.
            for _ in range(50):
                if viewer.viewers == viewers:
                    break
                page.wait_for_timeout(200)
            assert viewer.viewers == viewers, f"viewer opened {viewer.viewers} times, expected {viewers}"

        def stop():
            with ctx.env.session() as session:
                session.post(ctx.env.base + "/api/sandbox/stop", timeout=10).raise_for_status()

        live(1)
        expect(page.locator(".pane__frame")).to_have_attribute("src", re.compile("vnc.html"))
        stop()
        expect(control).to_be_disabled(timeout=20000)
        expect(reason).to_have_text("The desktop stopped. Press Start to open it again.")
        expect(reason).to_be_in_viewport()
        expect(control).to_have_attribute("title", reason.inner_text())
        expect(page.locator(".pane__chip")).to_have_text("stopped")
        message = reason.inner_text()
        ctx.shot(page)
        # An elastic desktop stops to save resources: watching must not restart it.
        page.wait_for_timeout(9000)
        assert calls.read_text().split() == ["stop"], calls.read_text()
        start.click()
        live(2)

        def always_on(route):
            reply = route.fetch()
            route.fulfill(response=reply, json={**reply.json(), "mode": "always-on"})

        page.route("**/api/sandbox", always_on)
        stop()
        # Always-on starts it again by itself.
        for _ in range(100):
            if calls.read_text().split() == ["stop", "start"] * 2:
                break
            page.wait_for_timeout(200)
        live(3)
        seen = calls.read_text().split()
        return seen == ["stop", "start"] * 2 and not page.errors, message
    finally:
        install(original)


def memory_save(ctx):
    _call(ctx, "memory/MEMORY", {"text": "Before\n"})
    _call(ctx, "memory/SOUL", {"text": "Other file\n"})
    page = _settings(ctx)
    text = page.locator(".memory__ta")
    marker, stamp = page.locator(".memory-dirty"), page.locator(".mem-stamp")
    expect(text).to_have_value("Before\n")
    saved = f"Saved on {ctx.vp}\n"
    text.fill(saved)
    expect(marker).to_have_text("Unsaved changes")
    # An old stamp makes the update visible: the seeded file is seconds old.
    stamp.evaluate("e => { e.textContent = 'edited 3d ago'; }")
    page.get_by_role("button", name="Save MEMORY", exact=True).click()
    expect(marker).to_have_text("")
    expect(stamp).to_have_text("edited just now")
    if _call(ctx, "memory/MEMORY")["text"] != saved:
        return False, "first MEMORY save did not match"

    page.route("**/api/memory/SOUL", lambda route: route.fulfill(
        status=500, json={"detail": "disk unavailable"}))
    tabs = page.locator(".memory-tabs")
    tabs.get_by_role("button", name="SOUL", exact=True).click()
    alert = page.locator(".toast").filter(has_text="Could not open SOUL")
    expect(alert).to_be_visible()
    expect(alert).to_contain_text("disk unavailable")
    expect(tabs.locator("[aria-pressed=true]")).to_have_text("MEMORY")
    expect(text).to_have_value(saved)
    expect(text).to_be_editable()
    ctx.shot(page)
    # The kept selection is also the save destination.
    text.fill(saved + "again\n")
    page.get_by_role("button", name="Save MEMORY", exact=True).click()
    expect(marker).to_have_text("")
    memory_saved = _call(ctx, "memory/MEMORY")["text"] == saved + "again\n"
    soul_unchanged = _call(ctx, "memory/SOUL")["text"] == "Other file\n"
    detail = (f"memory_saved={memory_saved} soul_unchanged={soul_unchanged} "
              f"page_errors={len(page.errors)}")
    return memory_saved and soul_unchanged and not page.errors, detail


def quiet_hours(ctx):
    before = {"on": True, "start": "22:15", "end": "06:45"}
    _call(ctx, "settings", {"quiet_hours": before})
    page = _settings(ctx)
    section = page.locator(".settings-proactive")
    messages = []
    for field, kept in (("#set-qh-start", "22:15"), ("#set-qh-end", "06:45")):
        box = page.locator(field)
        expect(box).to_have_value(kept)
        with page.expect_response(lambda r: r.url.endswith("/api/settings")
                                  and r.request.method == "PUT") as sent:
            box.fill("")   # fires change, which saves
        error = section.get_by_text("quiet_hours.start/end must be HH:MM", exact=False)
        expect(error).to_be_visible()
        expect(box).to_have_value(kept)
        assert sent.value.status == 400, sent.value.status
        messages.append(error.inner_text())
        error.scroll_into_view_if_needed()
        ctx.shot(page, field[1:])
        page.reload()
    return _call(ctx, "settings")["quiet_hours"] == before and not page.errors, messages[0]


def project_route(ctx):
    defaults = {"project_routing": "", "user_first": "pause",
                "llm_concurrency": 0, "subagent_concurrency": 0,
                "project_worker_default": "", "project_promotion": False}
    _call(ctx, "settings", defaults)
    page = _settings(ctx)

    def section():
        return page.locator(".settings-priority")

    def save():
        with page.expect_response(lambda r: r.url.endswith("/api/settings")
                                  and r.request.method == "PUT") as sent:
            section().get_by_role("button", name="Save", exact=True).click()
        assert sent.value.ok, sent.value.status

    def reopen():
        page.reload()
        wait_sel(page, ".settings-priority")

    modes = section().locator(".project-routing option").evaluate_all("rows => rows.map(r => r.value)")
    assert modes == ["", "main", "subagent", "overflow", "fallback"], modes
    for mode in modes[1:]:
        section().locator(".project-routing").select_option(mode)
        save()
        reopen()
        expect(section().locator(".project-routing")).to_have_value(mode)
    # The neighbouring controls still work and keep the route.
    limits = section().get_by_role("spinbutton")
    limits.nth(0).fill("3")
    limits.nth(1).fill("2")
    section().get_by_text("Your chat comes first", exact=True).click()
    save()
    reopen()
    limits = section().get_by_role("spinbutton")
    expect(limits.nth(0)).to_have_value("3")
    expect(limits.nth(1)).to_have_value("2")
    expect(section().get_by_role("checkbox", name="Your chat comes first")).not_to_be_checked()
    expect(section().locator(".project-routing")).to_have_value("fallback")
    model = section().get_by_label("Default project worker model")
    promotion = section().get_by_label("Allow project worker promotion")
    expect(model).to_have_value("")
    expect(promotion).not_to_be_checked()
    expect(promotion).to_be_disabled()
    for mode in ("main", "subagent"):
        model.select_option(mode)
        expect(section().locator(".project-routing")).to_be_disabled()
        promotion.check()
        save()
        reopen()
        expect(model).to_have_value(mode)
        expect(promotion).to_be_checked()
    section().scroll_into_view_if_needed()
    ctx.shot(page)
    stored = _call(ctx, "settings")
    got = [stored[key] for key in defaults]
    model.select_option("")
    expect(promotion).not_to_be_checked()
    expect(section().locator(".project-routing")).to_be_enabled()
    save()
    reopen()
    assert _call(ctx, "settings")["project_promotion"] is False
    _call(ctx, "settings", defaults)
    return got == ["fallback", "off", 3, 2, "subagent", True] and not page.errors, json.dumps(got)


def node_release(ctx):
    pg = ctx.page()
    node = dict(id=42, name='Test laptop', os='linux', arch='x86_64', version='1.0.0',
                status='online', online=True, permissions={}, capabilities={},
                release=dict(state='available', version='1.1.0', notes='Improve reconnects.',
                             target='a' * 64))
    pg.context.route('**/api/nodes', lambda route: route.fulfill(json={'nodes': [node]}))
    pg.context.route('**/api/nodes/42/release', lambda route: route.fulfill(json={
        **node, 'update': dict(phase='installing', version='1.1.0')}))
    wait_sel(pg, ".sidebar", state="attached", timeout=10000)
    pg.evaluate("nav('settings')")
    pg.wait_for_timeout(700)
    panel = pg.locator(".node-release")
    panel.locator("summary").click()
    offered = panel.inner_text()
    assert "automatically when idle" in pg.locator(".settings-nodes").inner_text()
    assert panel.get_by_role("checkbox").is_enabled()
    panel.locator("button").click()
    panel.locator("progress").wait_for()
    ctx.shot(pg)
    ok = all(word in offered for word in ("1.0.0", "1.1.0", "Improve reconnects."))
    for fields, label, retry in (
        (dict(online=False, update_policy=dict(automatic=True, queued=True)), "queued", False),
        (dict(online=False, status="offline"), "Offline", False),
        (dict(release=dict(state="incompatible")), "incompatible", False),
        (dict(update=dict(phase="failed", version="1.1.0")), "failed", True),
        (dict(version="1.1.0", release=dict(state="current"),
              update=dict(phase="installed", version="1.1.0")), "Verified", False),
    ):
        panel.evaluate("(p,n) => p.paint(n)", {**node, **fields})
        ok = ok and label in panel.inner_text() and panel.locator("button").is_visible() == retry
    return ok, "offer, progress, offline, incompatible, failed, verified"


def reduce_motion(ctx):
    for dark in (False, True):
        pg = ctx.page(reduced=True, dark=dark)
        def appearance():
            if ctx.vp == "m":
                pg.get_by_role("button", name="Open the chat list").click()
            pg.get_by_role("button", name="Settings", exact=True).click()
            select = pg.get_by_label("Reduce motion", exact=True)
            select.wait_for(state="attached", timeout=3000)
            return select
        def assert_motion(reduced):
            pg.wait_for_function(
                "reduced => document.documentElement.classList.contains('reduce-motion') === reduced",
                arg=reduced)
            duration, caret, shimmer, content = pg.evaluate("""() => {
              const bubble = el('div', 'bubble--stream');
              const body = el('div', 'b__body', 'Generating');
              const skeleton = el('div', 'skeleton__row');
              bubble.append(body);
              document.body.append(bubble, skeleton);
              const after = getComputedStyle(body, '::after');
              const out = [parseFloat(getComputedStyle(document.querySelector('.toggle')).transitionDuration),
                after.animationName, getComputedStyle(skeleton).animationName, after.content];
              bubble.remove();
              skeleton.remove();
              return out;
            }""")
            assert (duration == 0 and caret == shimmer == "none") if reduced else (
                duration > 0 and caret == "stream-caret" and shimmer == "sk-shimmer")
            assert content not in ("none", "normal", '""')

        select = appearance()
        assert select.input_value() == "system"
        assert_motion(True)
        select.select_option("off")
        assert_motion(False)
        pg.reload()
        select = appearance()
        assert select.input_value() == "off"
        assert_motion(False)
        select.select_option("system")
        assert_motion(True)
        pg.emulate_media(reduced_motion="no-preference")
        assert_motion(False)
        select.select_option("on")
        assert_motion(True)
        select.scroll_into_view_if_needed()
        ctx.shot(pg, "dark" if dark else "light")
        pg.reload()
        assert appearance().input_value() == "on"
        assert_motion(True)
        assert not pg.errors, pg.errors
    return True, "system changes live; On/Off override and persist; caret stays visible without blinking"


def screen_standing_policy(ctx, pg):
    standing = pg.get_by_role("checkbox", name="Offer Allow always for screen sharing and control")
    expect(standing).to_be_enabled()
    expect(standing).not_to_be_checked()
    assert "configured model provider" in pg.locator(".settings-nodes").inner_text()
    standing.check()
    expect(standing).to_be_enabled()
    assert ctx.env.store.screen_standing_enabled(ctx.env.uid)
    standing.uncheck()
    expect(standing).to_be_enabled()
    assert not ctx.env.store.screen_standing_enabled(ctx.env.uid)
