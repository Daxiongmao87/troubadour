#!/usr/bin/env python3
"""J06-E09, J07-E12, J07-E13 and J07-E14: goal edits, worker routes and event tasks."""
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import expect

from journey_kit import Env, edge, run
from agentcore import loop_subagent   # journey_kit puts the app on the path

TESTS = Path(__file__).resolve().parent
PROJECTS = {}


def seed(store, uid, chat):
    store.claim_greeting(uid)
    for vp in ("d", "m"):
        project = store.project_add(uid, f"Watch prices {vp}", "spec", time.time())
        store.project_set(project["id"], {"status": "running", "next_check_at": time.time() + 3600})
        PROJECTS[vp] = project["id"]


def view(ctx, name):
    page = ctx.page()
    page.wait_for_selector(".composer__ta")
    page.evaluate("name => nav(name)", name)
    return page


@edge("J06-E09")
def goal_edits(ctx):
    old, new, note = f"Old goal {ctx.vp}", f"New goal {ctx.vp}", "before Friday"
    store, uid = ctx.env.store, ctx.env.uid
    store.goal_add(uid, old, note)
    page = view(ctx, "goals")

    def row(title):
        return page.locator(".goal-row").filter(has=page.get_by_role("checkbox", name=f"Done: {title}", exact=True))

    def edit(title, item, dialog, value):
        page.get_by_role("button", name=f"Goal actions: {title}", exact=True).click()
        page.get_by_text(item, exact=True).click()
        box = page.get_by_role("textbox", name=dialog, exact=True)
        before = box.input_value()
        box.fill(value)
        with page.expect_response(lambda r: "/api/goals/" in r.url and r.request.method != "GET") as saved:
            page.locator(".modal__card").get_by_role("button", name="Save", exact=True).click()
        assert saved.value.ok, saved.value.status
        return before

    assert edit(old, "Rename…", "Rename goal", new) == old
    expect(row(new).locator(".g__title")).to_have_text(new)
    expect(row(old)).to_have_count(0)
    assert edit(new, "Add detail…", "Add detail", "after lunch") == note
    expect(row(new).locator(".g__sub")).to_have_text("after lunch")

    page.reload()
    page.wait_for_selector(".goal-row")
    expect(row(new).locator(".g__title")).to_have_text(new)
    expect(row(new).locator(".g__sub")).to_have_text("after lunch")

    assert edit(new, "Add detail…", "Add detail", "") == "after lunch"
    goal, = [g for g in store.goal_list(uid) if g["title"] == new]
    date = page.evaluate("at => new Date(at * 1000).toLocaleDateString()", goal["created_at"])
    assert str(datetime.now().year) in date, date
    expect(row(new).locator(".g__sub")).to_have_text(date)
    page.reload()
    page.wait_for_selector(".goal-row")
    expect(row(new).locator(".g__sub")).to_have_text(date)
    ctx.shot(page)
    return not page.errors and not goal["subtitle"], f"renamed, detail cleared to {date}"


@edge("J07-E12")
def worker_route(ctx):
    """The account sends workers to the subagent; one project overrides that."""
    store, uid, pid = ctx.env.store, ctx.env.uid, PROJECTS[ctx.vp]
    with ctx.env.session() as session:
        session.put(ctx.env.base + "/api/settings", timeout=10, json={
            "project_routing": "subagent", "subagent_base_url": "http://127.0.0.1:9/v1",
            "subagent_model": "helper"}).raise_for_status()

    def worker():
        mode = store.project_get(pid)["model_routing"]
        return mode, loop_subagent.project_cfg(dict(store.settings_get(uid)), mode)["model"]

    assert worker() == ("", "helper"), worker()
    page = view(ctx, "projects")
    route = page.locator(f".project-card[data-id='{pid}'] .project-routing")
    expect(route).to_have_value("")
    expect(route.locator("option:checked")).to_have_text("Account default")

    def choose(label):
        with page.expect_response(lambda r: r.url.endswith(f"/api/projects/{pid}/routing")) as saved:
            route.select_option(label=label)
        assert saved.value.ok, saved.value.status

    choose("Main only")
    override = worker()
    page.reload()
    page.wait_for_selector(".project-card")
    expect(route).to_have_value("main")
    route.scroll_into_view_if_needed()
    ctx.shot(page)
    choose("Account default")
    inherited = worker()
    page.reload()
    page.wait_for_selector(".project-card")
    expect(route).to_have_value("")
    # A persisted manager decision uses the same real Projects listing and
    # review history; the scheduler test verifies the actual model switch.
    store.settings_put(uid, {"project_worker_default": "subagent", "project_promotion": True})
    project = store.project_get(pid)
    chat, stint = project["chat_id"], project["stint"]
    assert store.project_model_begin(uid, pid, chat, stint, "subagent", "helper")
    store.events_append(chat, "assistant_message", {"text": "Observed repeated failed checks"})
    for _ in range(3):
        store.project_supervision_finish_round(uid, pid, chat)
    entry = next(r for r in store.project_supervision_due(time.time()) if r["project_id"] == pid)
    assert store.project_supervision_settle(entry, store.internal_channel(uid, "Fixture review"),
        "Observed struggle", "", None, promotion=(stint, "fake", "Repeated failed checks", store.events_last_seq(chat)))
    page.reload()
    row = page.locator(f".project-card[data-id='{pid}']")
    expect(row.get_by_text("Promoted from helper to fake · Repeated failed checks", exact=True)).to_be_visible()
    row.get_by_text("Manager reviews and questions", exact=True).click()
    expect(row.get_by_text(f"Stint {stint} · Promoted from helper to fake · Repeated failed checks", exact=True)).to_be_visible()
    ctx.shot(page)
    store.settings_put(uid, {"project_worker_default": "", "project_promotion": False})
    ok = override == ("main", "fake") and inherited == ("", "helper") and not page.errors
    return ok, f"override={override} inherited={inherited}; promotion record visible"


def command_line(*steps):
    """The real CLI, stream and engine suite, with its verdict for these steps."""
    done = subprocess.run([sys.executable, str(TESTS / "test_trigger_cli.py")], text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines = done.stdout.splitlines()
    missing = [step for step in steps if f"PASS {step}" not in lines]
    if done.returncode or missing:
        print(done.stdout, flush=True)
    return done.returncode == 0 and not missing, f"exit {done.returncode}, missing steps: {missing}"


@edge("J07-E13", vps=("d",))
def event_delivery(ctx):
    return command_line("one-time approval, scoped provisioning and list",
                        "CLI delivery, one escalation, stable receipt and no duplicate turn",
                        "silent verdict and refused tool call from event evaluation")


@edge("J07-E14")
def event_settings(ctx):
    import test_trigger_settings as suite
    limits = {"TROUBADOUR_EVENT_PAYLOAD_BYTES": "512", "TROUBADOUR_EVENT_PENDING": "2",
              "TROUBADOUR_EVENT_PER_MINUTE": "2"}
    before = {key: os.environ.get(key) for key in limits}
    os.environ.update(limits)
    try:
        for theme in ("light", "dark"):
            suite.check(ctx.browser, ctx.size["width"], theme)
    finally:
        for key, value in before.items():
            os.environ.pop(key) if value is None else os.environ.update({key: value})
    return command_line("muted delivery and quiet-window release")


if __name__ == "__main__":
    raise SystemExit(run(lambda _: Env(seed=seed), ("J06-E09", "J07-E12", "J07-E13", "J07-E14"),
                         only_registered=True))
