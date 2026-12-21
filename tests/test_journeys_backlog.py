"""Playwright user-journey suite for the 2026-12-02 mapped backlog edges.

Covers all 17 newly mapped web journey edges across J01, J02, J03, J05, J07,
J08, J09, and J10 using the shared journey_kit harness so every transition
records a real Chromium verdict and screenshot into shots/journeys/.

Run standalone:
  python3 tests/test_journeys_backlog.py
Or as part of the full journey matrix:
  rm -f shots/journeys/coverage.jsonl
  python3 tests/test_journeys_core.py
  python3 tests/test_journeys_views.py
  python3 tests/test_journeys_backlog.py
  python3 tests/journey_report.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.journey_kit import Env, edge, run  # noqa: E402
from tests._png import PNG_1X1  # noqa: E402


def g(name):
    def deco(fn):
        fn.group = name
        return fn
    return deco


def go(ctx, pg, view: str) -> None:
    if view == "settings":
        if ctx.vp == "m":
            pg.click(".hamburger")
            pg.wait_for_selector(".sidebar.open", timeout=6000)
        pg.locator(".sidebar__foot button", has_text="Settings").click()
        pg.wait_for_selector(".settings-body", timeout=10000)
    else:
        pg.click(f".tab[data-tab='{view}']")
        pg.wait_for_timeout(250)


def _upload_root(store) -> Path:
    return Path(os.environ.get("TROUBADOUR_UPLOAD_ROOT") or (Path(store._db_path).parent / "uploads"))


# --- Group seeds -------------------------------------------------------------

def seed_access(store, uid, main_chat):
    store.claim_greeting(uid)
    store.set_user_role(uid, "owner")
    store.events_append(main_chat, "assistant_message", {"text": "Owner ready."})


def seed_main(store, uid, main_chat):
    store.claim_greeting(uid)
    store.set_user_role(uid, "owner")
    store.settings_put(uid, {
        "scrolling_headlines": True,
        "scrolling_headlines_chars": 22,
        "context_window": 128000,
    })
    now = time.time()
    up_root = _upload_root(store)
    (up_root / str(uid)).mkdir(parents=True, exist_ok=True)

    # Avatar PNG + HTML document attachment with active <script> for RAW_CSP / sandbox proof
    png_rel = f"{uid}/j-avatar.png"
    (up_root / png_rel).write_bytes(PNG_1X1)
    att_img = store.attachment_add(uid, main_chat, "j-avatar.png", "image/png", len(PNG_1X1), png_rel)

    html_bytes = (
        b"<!doctype html><html><body><h1>Journey Card Doc</h1>"
        b"<script>window.top.__J_CARD_XSS=true;</script>"
        b"<p>Static preview only.</p></body></html>"
    )
    html_rel = f"{uid}/j-report.html"
    (up_root / html_rel).write_bytes(html_bytes)
    att_html = store.attachment_add(uid, main_chat, "j-report.html", "text/html", len(html_bytes), html_rel)

    # Backlog in Main Chat so scrolling up > 1 viewport is real (J10-E11)
    for i in range(42):
        store.events_append(main_chat, "user_message", {"text": f"Backlog prompt {i}"})
        store.events_append(main_chat, "assistant_message", {"text": f"Backlog reply {i} " + ("note " * 8)})

    # Declarative card showcasing all 5 new component types (J03-E21)
    store.events_append(main_chat, "card", {
        "spec": {
            "version": 1,
            "title": "Journey Card Showcase",
            "size": "wide",
            "components": [
                {"type": "document", "source": "attachment", "id": att_html["id"], "title": "Embedded Report", "height": 150},
                {"type": "code", "language": "bash", "code": "echo 'journey-ok'", "caption": "Check command"},
                {"type": "checklist", "items": [
                    {"text": "RAW_CSP enforced", "done": True, "detail": "scripts inert"},
                    {"text": "Follow-up task", "done": False},
                ]},
                {"type": "timeline", "items": [
                    {"time": "10:00", "title": "Queued", "tone": "neutral"},
                    {"time": "10:02", "title": "Verified", "tone": "success"},
                ]},
                {"type": "link", "label": "Reference", "url": "https://example.com/journey"},
            ],
        },
        "source": "journey-j03-e21",
    })

    # Saved card template so Settings -> Agent lists it (J09-E15)
    store.card_template_save(uid, "journey-kpi", {
        "version": 1,
        "title": "{{title}}",
        "components": [{"type": "stat", "label": "Metric", "value": "{{value}}"}],
    }, description="Journey reusable KPI card")

    # Feed items: topic-matched ("goal") + hash-fallback (J05-E13)
    f_topic = store.feed_add(uid, "post", "New goal milestones tracker update", "Body A")
    f_hash = store.feed_add(uid, "post", "Zephyr scheduler benchmark notes", "Body B")

    # Project in stakeholder_review + workspace deliverable + briefing (J07-E09, J07-E10, J03-E23)
    proj = store.project_add(
        uid, "Orbital Audit", "Deliver verified audit report.", now + 3600, ask="Build and audit the release.",
        criteria=[
            {"text": "Audit report exists", "origin": "owner"},
            {"text": "Checks pass cleanly", "origin": "manager"},
        ],
    )
    proj_done = store.project_add(
        uid, "Archived Demo", "Finished demo project.", now + 3600, ask="Run finished demo.",
    )
    store.project_settle(proj_done["id"], {"status": "done", "last_report": "All done."})

    # Write workspace deliverable + project AGENTS.md briefing for proj
    cfg_root = Path(os.environ["TROUBADOUR_SANDBOX_ROOT"]) / str(uid) / "config"
    ws_root = cfg_root / "workspace"
    ws_root.mkdir(parents=True, exist_ok=True)
    deliv_path = ws_root / "audit-report.html"
    deliv_path.write_bytes(b"<!doctype html><html><body><h2>Deliverable</h2><script>window.top.__P_XSS=1</script></body></html>")
    brief_dir = cfg_root / "projects" / str(proj["id"])
    brief_dir.mkdir(parents=True, exist_ok=True)
    (brief_dir / "AGENTS.md").write_text(
        "# Orbital Audit Briefing\n\nGuide: https://example.com/audit\n\nArtifact: `workspace/audit-report.html`\n",
        encoding="utf-8",
    )
    store.project_submit(
        proj["id"],
        {
            "summary": "Delivered **audit-report.html** with checks verified: https://example.com/audit",
            "evidence": ["ls workspace/audit-report.html"],
            "not_done": "None",
            "verdicts": [
                {"n": 1, "text": "Audit report exists", "origin": "owner",
                 "verdict": "met", "how": "Verified workspace/audit-report.html"},
                {"n": 2, "text": "Checks pass cleanly", "origin": "manager",
                 "verdict": "met", "how": "Suite green"},
            ],
        },
        now,
    )

    # Second user + foreign project + foreign attachment for cross-account boundaries
    other_uid = store.create_user("neighbor@e.dev", "pass-123456")
    other_proj = store.project_add(other_uid, "Neighbor Secret", "Private", now + 3600)
    (up_root / str(other_uid)).mkdir(parents=True, exist_ok=True)
    o_rel = f"{other_uid}/secret.txt"
    (up_root / o_rel).write_text("top-secret-neighbor-data", encoding="utf-8")
    other_att = store.attachment_add(other_uid, None, "secret.txt", "text/plain", 24, o_rel)

    # Human side chat with typed refs + code fence (J03-E23)
    side = store.chat_create(uid, "Refs Side Chat", "side")
    store.events_append(side["id"], "user_message", {"text": "Link project and chat"})
    store.events_append(side["id"], "assistant_message", {
        "text": (
            f"See #Project_{proj['id']} and #Chat_{main_chat}. "
            f"Inert: #Project_{other_proj['id']}, #Project_999999.\n\n"
            f"```\n#Project_{proj['id']} stays literal\n```"
        )
    })

    # Seed managed work cycle (#79) on Orbital Audit so Projects card + Work cycle modal render live
    _vp = lambda j_na=False: [
        {"category": "local", "condition": "Unit tests pass", "method": "Run pytest",
         "required_evidence": "pytest log", "threshold": "0 failures"},
        {"category": "holistic", "condition": "Shell layout clean", "method": "Inspect 4 viewports",
         "required_evidence": "screenshots", "threshold": "0 overflow"},
        {"category": "scope", "condition": "Owner ask satisfied", "method": "Compare ask",
         "required_evidence": "checklist", "threshold": "100% met"},
        {"category": "security", "condition": "Owner scoping intact", "method": "Cross-user probe",
         "required_evidence": "404 response", "threshold": "0 leaks"},
        ({"category": "journey_map", "not_applicable": True,
          "na_reason": "Backend-only telemetry parser with no interactive UI flow"}
         if j_na else
         {"category": "journey_map", "condition": "J07 edge updated", "method": "Run Playwright",
          "required_evidence": "J07-E11 pass", "threshold": "0 fail", "journey_refs": ["J07-E11"]}),
    ]
    cyc = store.cycle_create(
        proj["id"],
        stakeholder_request="Audit telemetry and surface managed cycle progress",
        scope="Orbital telemetry + cycle UI",
        plan_summary="Two-stage DAG with dynamic validation",
        todos=[
            {"key": "T1", "title": "Parse telemetry stream", "assignment": "Validate schema",
             "acceptance_criteria": [{"origin": "owner", "text": "Zero schema regressions"}],
             "validation_plan": _vp(j_na=True)},
            {"key": "T2", "title": "Render review summary", "assignment": "Expose report in UI",
             "dependencies": ["T1"],
             "acceptance_criteria": [{"origin": "owner", "text": "Show deliverables cleanly"}],
             "validation_plan": _vp(j_na=False)},
        ],
    )
    cyc = store.cycle_replan(proj["id"], store.cycle_revision(cyc), [
        {"key": "T1", "specialist": {"role": "analyst", "brief": "Check the schema",
                                     "artifact": "telemetry.md"}}], [], "Separate schema review")
    for td in cyc["todos"]:
        if td["state"] == "pending":
            continue
        store.todo_transition(td["id"], "in_progress")
        for v in td["validations"]:
            if v["status"] != "not_applicable":
                store.todo_record_validation(
                    td["id"], v["category"], "passed",
                    evidence_refs=[f"{td['key']}:{v['category']}_ok"],
                    deliverable_state="git:audit-rev1", checked_by="worker",
                )
        store.todo_transition(td["id"], "manager_review", review_entry={
            "event": "worker_manager_review", "actor": "worker", "summary": "Verified locally",
        })
        store.todo_transition(td["id"], "accepted", review_entry={
            "event": "manager_accept", "actor": "manager", "feedback": "Evidence verified",
        })
    cyc_fresh = store.cycle_latest(proj["id"])
    t2 = cyc_fresh["todos"][1]
    store.todo_transition(t2["id"], "in_progress")
    for v in t2["validations"]:
        store.todo_record_validation(
            t2["id"], v["category"], "passed",
            evidence_refs=[f"T2:{v['category']}_ok"],
            deliverable_state="git:audit-rev2", checked_by="worker",
        )
    store.todo_transition(t2["id"], "manager_review", review_entry={
        "event": "worker_manager_review", "actor": "worker", "summary": "UI verified",
    })
    store.todo_transition(t2["id"], "accepted", review_entry={
        "event": "manager_accept", "actor": "manager", "feedback": "Accepted after review",
    })
    store.cycle_set_final_review(cyc["id"], {
        "status": "passed", "summary": "Integrated deliverables verified end-to-end",
        "deliverable_state": "git:audit-rev2", "objection": None, "objection_resolved": True,
    }, "submitted")

    live = store.project_add(uid, "Live graph", "Inspect active tasks", now + 3600)
    active = store.cycle_create(live["id"], stakeholder_request="Check graph", scope="Preview",
                                todos=[{"key": k, "title": k, "assignment": "Inspect " + k,
                                        "acceptance_criteria": [{"origin": "agent", "text": "Check output"}],
                                        "validation_plan": _vp()} for k in ("Build", "Publish", "Verify")])
    store.todo_transition(active["todos"][1]["id"], "blocked", blocked_reason="Awaiting approval")
    seed_main.live_id = live["id"]
    seed_main.build_id = active["todos"][0]["id"]
    seed_main.att_img_id = att_img["id"]
    seed_main.att_html_id = att_html["id"]
    seed_main.other_att_id = other_att["id"]
    seed_main.proj_id = proj["id"]
    seed_main.proj_done_id = proj_done["id"]
    seed_main.other_proj_id = other_proj["id"]
    seed_main.side_chat = side["id"]
    seed_main.main_chat = main_chat
    seed_main.f_topic = f_topic["id"]
    seed_main.f_hash = f_hash["id"]


def seed_stream(store, uid, main_chat):
    store.claim_greeting(uid)
    store.settings_put(uid, {"context_window": 128000})
    up_root = _upload_root(store)
    (up_root / str(uid)).mkdir(parents=True, exist_ok=True)
    png_rel = f"{uid}/lyra.png"
    (up_root / png_rel).write_bytes(PNG_1X1)
    att = store.attachment_add(uid, main_chat, "lyra.png", "image/png", len(PNG_1X1), png_rel)
    seed_stream.att_id = att["id"]


def env_factory(group: str) -> Env:
    if group == "access":
        return Env(seed=seed_access, steps=[{"content": "Shared endpoint reply works."}])
    if group == "stream_blocks":
        steps = [
            {
                "reasoning_content": "Inspecting workspace state carefully before calling fs.list. " * 6,
                "tool_calls": [{"name": "fs.list", "arguments": '{"path": "."}', "fragment_arguments": True}],
            },
            {"content": "Streamed turn complete."},
        ]
        return Env(seed=seed_stream, steps=steps, stream_delay=0.09, chunk=14)
    if group == "stop_queue":
        steps = [
            {"reasoning_content": "Thinking slowly while user queues. " * 6,
             "content": "Partial streamed answer survives stop cleanly. " * 18},
            {"content": "Follow-up reply."},
        ]
        return Env(seed=seed_stream, steps=steps, stream_delay=0.1, chunk=14)
    if group == "identity":
        steps = [
            {"tool_calls": [{"name": "identity.set", "arguments": json.dumps({"name": "Lyra", "avatar_attachment_id": 1})}]},
            {"content": "Renamed to Lyra with circular avatar."},
        ]
        return Env(seed=seed_stream, steps=steps)
    return Env(seed=seed_main, steps=[{"content": "OK"}])


# --- J01: Access, invites, and opaque model sharing --------------------------

@edge("J01-E13", vps=("d", "m"))
@g("access")
def j01_e13(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".sidebar", timeout=10000)
    go(ctx, pg, "settings")
    pg.wait_for_selector("#set-reg-mode", timeout=10000)
    pg.select_option("#set-reg-mode", "invite-owner")
    pg.wait_for_timeout(250)
    # Create invite via owner API & register a fresh invitee through /#invite=<token>
    with ctx.env.session() as sess:
        inv = sess.post(f"{ctx.env.base}/api/invites", json={"max_uses": 1, "expires_in_days": 7}, timeout=10).json()
        token = inv["token"]
    # Direct open registration without invite is refused
    r_open = requests.post(f"{ctx.env.base}/api/register", json={"email": f"blocked-{ctx.vp}@e.dev", "password": "pass-123456"}, timeout=10)
    bctx = ctx.browser.new_context(viewport=ctx.size, service_workers="block")
    ctx._ctxs.append(bctx)
    inv_pg = bctx.new_page()
    inv_pg.goto(f"{ctx.env.base}/#invite={token}", wait_until="domcontentloaded")
    inv_pg.wait_for_selector("#auth-email", timeout=10000)
    inv_pg.fill("#auth-email", f"invited-{ctx.vp}@e.dev")
    inv_pg.fill("#auth-pass", "pass-123456")
    inv_pg.click(".auth__card button[type='submit']")
    inv_pg.wait_for_selector(".tab[data-tab='chat']", timeout=12000)
    ctx.shot(inv_pg)
    return r_open.status_code == 403 and inv_pg.locator(".tab[data-tab='chat']").is_visible(), f"open={r_open.status_code}"


@edge("J01-E14", vps=("d",))
@g("access")
def j01_e14(ctx):
    with ctx.env.session() as sess:
        sess.put(f"{ctx.env.base}/api/access/config", json={"registration_mode": "invite-owner"}, timeout=10)
        inv = sess.post(f"{ctx.env.base}/api/invites", json={"max_uses": 1, "expires_in_days": 7}, timeout=10).json()
        sess.delete(f"{ctx.env.base}/api/invites/{inv['invite']['id']}", timeout=10)
    bctx = ctx.browser.new_context(viewport=ctx.size, service_workers="block")
    ctx._ctxs.append(bctx)
    pg = bctx.new_page()
    pg.goto(f"{ctx.env.base}/#invite={inv['token']}", wait_until="domcontentloaded")
    pg.wait_for_selector("#auth-email", timeout=10000)
    pg.fill("#auth-email", "revoked-user@e.dev")
    pg.fill("#auth-pass", "pass-123456")
    pg.click(".auth__card button[type='submit']")
    pg.wait_for_selector(".auth__error:not([hidden])", timeout=10000)
    err = pg.locator(".auth__error").inner_text()
    ctx.shot(pg)
    return ("invite" in err.lower() or "revoked" in err.lower()) and "Traceback" not in err and "HTTP" not in err, err[:90]


@edge("J01-E15", vps=("d",))
@g("access")
def j01_e15(ctx):
    with ctx.env.session() as sess:
        sess.put(f"{ctx.env.base}/api/access/config",
                 json={"registration_mode": "invite-owner", "share_owner_endpoint": True}, timeout=10)
        inv = sess.post(f"{ctx.env.base}/api/invites", json={"max_uses": 1, "expires_in_days": 7}, timeout=10).json()
    bctx = ctx.browser.new_context(viewport=ctx.size, service_workers="block")
    ctx._ctxs.append(bctx)
    m_pg = bctx.new_page()
    m_pg.goto(f"{ctx.env.base}/#invite={inv['token']}", wait_until="domcontentloaded")
    m_pg.wait_for_selector("#auth-email", timeout=10000)
    m_pg.fill("#auth-email", "shared-member@e.dev")
    m_pg.fill("#auth-pass", "pass-123456")
    m_pg.click(".auth__card button[type='submit']")
    m_pg.wait_for_selector(".tab[data-tab='chat']", timeout=12000)
    go(ctx, m_pg, "settings")
    m_pg.wait_for_selector(".shared-llm-banner", timeout=10000)
    body = m_pg.locator(".settings-body").inner_text()
    url_val = m_pg.input_value("#set-1")
    model_val = m_pg.input_value("#set-3")
    ctx.shot(m_pg)
    opaque = (
        url_val == "" and model_val == ""
        and str(ctx.env.fake_port) not in body
        and "fake" not in model_val
    )
    # Override with own public URL, save, then clear back to shared
    m_pg.fill("#set-1", "https://example.com/v1")
    m_pg.fill("#set-3", "custom-model")
    m_pg.click(".settings-group .btn--primary >> text=Save")
    m_pg.wait_for_selector(".toast:has-text('saved')", timeout=8000)
    m_pg.fill("#set-1", "")
    m_pg.fill("#set-3", "")
    m_pg.click(".settings-group .btn--primary >> text=Save")
    m_pg.wait_for_selector(".shared-llm-banner", timeout=8000)
    return opaque and m_pg.locator(".shared-llm-banner").is_visible(), f"opaque={opaque}"


# --- J02: Zero-overlap chrome & sign-out hygiene -----------------------------

@edge("J02-E12", vps=("d", "m"))
def j02_e12(ctx):
    pg = ctx.page(dark=(ctx.vp == "m"))
    pg.wait_for_selector(".feed-ticker__item", timeout=10000)
    pg.wait_for_selector(".composer", timeout=10000)
    ov = pg.evaluate("""() => {
      setConn('offline — showing saved copy');
      toast('Toast clearance check', { ms: 6000 });
      const ticker = document.querySelector('.feed-ticker')?.getBoundingClientRect();
      const conn = document.getElementById('conn-banner')?.getBoundingClientRect();
      const tEl = document.querySelector('.toast')?.getBoundingClientRect();
      const comp = document.querySelector('.composer')?.getBoundingClientRect();
      const hit = (a, b) => !!(a && b && a.right > b.left && a.left < b.right && a.bottom > b.top && a.top < b.bottom);
      return {
        inDock: !!document.querySelector('.shell-banners #conn-banner'),
        connHitTicker: hit(conn, ticker),
        toastHitComp: hit(tEl, comp),
        toastHitTicker: hit(tEl, ticker),
        sw: document.documentElement.scrollWidth,
      };
    }""")
    ctx.shot(pg)
    pg.evaluate("() => setConn('')")
    ok = (
        ov["inDock"] and not ov["connHitTicker"]
        and not ov["toastHitComp"] and not ov["toastHitTicker"]
        and ov["sw"] <= ctx.size["width"]
    )
    return ok, str(ov)


@edge("J02-E13", vps=("d",))
def j02_e13(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".bubble--agent", timeout=10000)
    pg.locator(".sidebar__foot button", has_text="Sign out").click()
    pg.wait_for_selector("#auth-email", timeout=10000)
    cleared = pg.evaluate("""() => ({
      events: state.events.length,
      chatLoaded: Object.keys(state.chatLoaded).length,
      refCache: Object.keys(state.refCache).length,
    })""")
    pg.fill("#auth-email", "neighbor@e.dev")
    pg.fill("#auth-pass", "pass-123456")
    pg.click(".auth__card button[type='submit']")
    pg.wait_for_selector(".tab[data-tab='chat']", timeout=10000)
    ctx.shot(pg)
    foreign_leak = "Backlog reply" in pg.locator(".content").inner_text()
    return cleared["events"] == 0 and cleared["chatLoaded"] == 0 and cleared["refCache"] == 0 and not foreign_leak, str(cleared)


# --- J03: Live blocks inside .actgroup, Stop/queue, cards, files, refs -------

@edge("J03-E19", vps=("d", "m"))
@g("stream_blocks")
def j03_e19(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".composer__ta", timeout=10000)
    pg.locator(".composer__ta").fill("Inspect workspace live.")
    pg.locator(".composer__ta").press("Enter")
    grp = pg.locator("details.actgroup").last
    grp.wait_for(timeout=6000)
    # Expand mid-stream and verify zero standalone leaks and open state survives stored handoff
    grp.locator("> summary").click()
    leaks = []
    stayed_open = True
    for i in range(30):
        snap = pg.evaluate("""() => {
          const inner = document.querySelector('.chat__inner');
          const topLeaks = [...inner.children].filter(n =>
            n.matches('details.think, .think--stream, .tool, .tool--stream')
          ).map(n => n.className);
          const g = inner.querySelector('details.actgroup:last-of-type');
          const done = [...inner.querySelectorAll('.bubble--agent:not(.bubble--stream)')]
            .some(b => b.textContent.includes('Streamed turn complete.'));
          return { topLeaks, isOpen: g ? g.open : null, done };
        }""")
        if snap["topLeaks"]:
            leaks.append((i, snap["topLeaks"]))
        if snap["isOpen"] is False:
            stayed_open = False
        if snap["done"]:
            break
        pg.wait_for_timeout(140)
    ctx.shot(pg)
    return not leaks and stayed_open, f"leaks={leaks} stayed_open={stayed_open}"


@edge("J03-E20", vps=("d",))
@g("stop_queue")
def j03_e20(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".composer__ta", timeout=10000)
    box = pg.locator(".composer__ta")
    box.fill("Start long answer.")
    box.press("Enter")
    pg.wait_for_selector(".bubble--stream", timeout=10000)
    pg.wait_for_function(
        "() => (document.querySelector('.bubble--stream')?.textContent || '').includes('Partial')",
        timeout=8000,
    )
    # Queue a follow-up while busy, cancel it, then Stop the active turn
    box.fill("Queued follow-up")
    box.press("Enter")
    qrow = pg.locator(".queued-row")
    qrow.get_by_role("button", name="Send now").wait_for(timeout=6000)
    has_send_now = qrow.get_by_role("button", name="Send now").count() == 1
    qrow.locator(".queued-row__btn", has_text="✕").click()
    pg.wait_for_function("() => document.querySelectorAll('.queued-row').length === 0", timeout=6000)
    pg.get_by_role("button", name="Stop the running turn").click()
    pg.get_by_text("Partial reply", exact=True).wait_for(timeout=10000)
    pg.wait_for_selector(".composer__send:not(.composer__stop)", timeout=10000)
    ctx.shot(pg)
    return has_send_now and pg.locator(".bubble--agent", has_text="Partial").count() >= 1, "queue cancelled + partial preserved"


@edge("J03-E21", vps=("d",))
def j03_e21(ctx):
    from agentcore import cards
    with ctx.env.session() as sess:
        raw = sess.get(f"{ctx.env.base}/api/attachments/{seed_main.att_html_id}/raw?inline=1", timeout=10)
        csp = raw.headers.get("content-security-policy", "")
    emitted = []
    ok_t, msg_t = cards.emit_card(
        ctx.env.uid, {"template": "journey-kpi", "values": {"title": "SLA", "value": "99.9%"}},
        ctx.env.store, lambda t, p: emitted.append((t, p)),
    )
    ok_bad, _ = cards.emit_card(
        ctx.env.uid, {"spec": {"version": 1, "components": [{"type": "link", "label": "x", "url": "javascript:alert(1)"}]}},
        ctx.env.store, lambda t, p: None,
    )
    pg = ctx.page()
    pg.wait_for_selector(".chat-card", timeout=10000)
    info = pg.evaluate("""() => ({
      sandbox: document.querySelector('.card__doc-frame')?.getAttribute('sandbox'),
      hasCode: !!document.querySelector('.card__code-body'),
      checks: document.querySelectorAll('.card__check-item').length,
      tl: document.querySelectorAll('.card__tl-item').length,
      href: document.querySelector('.card__link')?.getAttribute('href'),
      xss: !!window.__J_CARD_XSS,
    })""")
    ctx.shot(pg)
    ok = (
        raw.status_code == 200 and "sandbox" in csp and "default-src 'none'" in csp
        and ok_t and len(emitted) == 1 and not ok_bad
        and info["sandbox"] == "" and info["hasCode"] and info["checks"] == 2
        and info["tl"] == 2 and info["href"] == "https://example.com/journey" and not info["xss"]
    )
    return ok, f"csp={csp[:40]} info={info} tpl={msg_t}"


@edge("J03-E22", vps=("d",))
def j03_e22(ctx):
    with ctx.env.session() as sess:
        r_own = sess.get(f"{ctx.env.base}/api/attachments/{seed_main.att_img_id}/raw?inline=1", timeout=10)
        r_miss = sess.get(f"{ctx.env.base}/api/attachments/999999/raw?inline=1", timeout=10)
        r_for = sess.get(f"{ctx.env.base}/api/attachments/{seed_main.other_att_id}/raw?inline=1", timeout=10)
    pg = ctx.page()
    pg.wait_for_selector(".chat-card", timeout=10000)
    ctx.shot(pg)
    ok = (
        r_own.status_code == 200 and r_own.content == PNG_1X1
        and r_miss.status_code == 404 and r_for.status_code == 404
        and "top-secret-neighbor-data" not in r_for.text
    )
    return ok, f"own={r_own.status_code} miss={r_miss.status_code} foreign={r_for.status_code}"


@edge("J03-E23", vps=("d",))
def j03_e23(ctx):
    pg = ctx.page()
    pg.wait_for_selector(f'.thread[data-chat-id="{seed_main.side_chat}"] .thread__title', timeout=10000)
    pg.locator(f'.thread[data-chat-id="{seed_main.side_chat}"] .thread__title').click()
    pg.wait_for_selector("a.entity-ref--resolved", timeout=10000)
    st = pg.evaluate("""() => ({
      resolved: [...document.querySelectorAll('a.entity-ref--resolved')].map(a => a.textContent),
      missing: [...document.querySelectorAll('.entity-ref--missing')].map(s => s.textContent),
      codeLinks: document.querySelectorAll('pre.codeblock a').length,
    })""")
    pg.evaluate("window.__jNoReload = true")
    pg.locator(f'a.entity-ref--resolved:has-text("#Project_{seed_main.proj_id}")').click()
    pg.wait_for_selector(f'.list-item[data-id="{seed_main.proj_id}"]', timeout=10000)
    nav_ok = pg.evaluate("window.__jNoReload === true && location.hash === ''")
    ctx.shot(pg)
    ok = (
        f"#Project_{seed_main.proj_id}" in st["resolved"]
        and f"#Chat_{seed_main.main_chat}" in st["resolved"]
        and f"#Project_{seed_main.other_proj_id}" in st["missing"]
        and "#Project_999999" in st["missing"]
        and st["codeLinks"] == 0 and nav_ok
    )
    return ok, str(st)


# --- J05: Feed ticker glyph & tone parity ------------------------------------

@edge("J05-E13", vps=("d", "m"))
def j05_e13(ctx):
    pg = ctx.page(dark=(ctx.vp == "m"))
    pg.wait_for_selector(".feed-ticker__item", timeout=10000)
    tmap = pg.evaluate("""() => Object.fromEntries(
      [...document.querySelectorAll('.feed-ticker__item')].map(b => [
        b.dataset.feedId,
        { icon: b.dataset.icon, tone: b.dataset.tone,
          title: b.querySelector('.feed-ticker__title')?.textContent || '',
          svg: !!b.querySelector('.feed-ticker__glyph svg') }
      ]))""")
    go(ctx, pg, "feed")
    pg.wait_for_selector(".feed-row .feed-tile", timeout=10000)
    fmap = pg.evaluate("""() => Object.fromEntries(
      [...document.querySelectorAll('.feed-row')].map(r => {
        const t = r.querySelector('.feed-tile');
        return [r.dataset.id, { icon: t?.dataset.icon, tone: t?.dataset.tone }];
      }))""")
    ctx.shot(pg)
    ft, fh = str(seed_main.f_topic), str(seed_main.f_hash)
    ok = (
        tmap.get(ft, {}).get("icon") == fmap.get(ft, {}).get("icon")
        and tmap.get(ft, {}).get("tone") == fmap.get(ft, {}).get("tone")
        and tmap.get(fh, {}).get("icon") == fmap.get(fh, {}).get("icon")
        and tmap.get(fh, {}).get("tone") == fmap.get(fh, {}).get("tone")
        and tmap.get(ft, {}).get("svg") is True
        and len(tmap.get(ft, {}).get("title", "")) <= 22
    )
    return ok, f"tmap={tmap}"


@edge("J05-E14", vps=("d", "m"))
def j05_e14(ctx):
    # The theme belongs to the shell. Sandboxed frames cannot use storage.
    # No request interception here. Playwright's worker blocker reads
    # navigator.serviceWorker in opaque frames (microsoft/playwright#43113).
    pg = ctx.page(service_workers="allow", init=(
        "if (self === top) localStorage.setItem('tb-theme','dark')" if ctx.vp == "d" else ""))
    go(ctx, pg, "settings")
    count = pg.get_by_role("checkbox", name="Show new Feed item count")
    track = count.locator("..").locator(".toggle")
    track.scroll_into_view_if_needed()
    assert track.is_visible()
    initial = count.is_checked()
    try:
        count.locator("..").click()
        pg.wait_for_function("(v) => state.user.show_feed_count === v", arg=not initial)
        days = pg.locator("#set-ticker-days")
        days.fill("7")
        days.dispatch_event("change")
        pg.wait_for_function("() => state.user.scrolling_headlines_days === 7")
        ctx.shot(pg)
        ok = track.is_visible() and count.is_checked() != initial and days.input_value() == "7"
        return ok and not pg.errors, f"switch={count.is_checked()}, days={days.input_value()}, errors={pg.errors}"
    finally:
        pg.evaluate("setFeedTickerConfig({scrolling_headlines_days:null})")
        if count.is_checked() != initial:
            count.locator("..").click()
            pg.wait_for_function("(v) => state.user.show_feed_count === v", arg=initial)


# --- J07: Stakeholder review modal, briefing, archive & restore --------------

@edge("J07-E09", vps=("d", "m"))
def j07_e09(ctx):
    # Ensure project is in stakeholder_review for each viewport pass
    ctx.env.store.project_settle(seed_main.proj_id, {"status": "stakeholder_review"})
    pg = ctx.page()
    go(ctx, pg, "projects")
    row = pg.locator(f'.list-item[data-id="{seed_main.proj_id}"]')
    row.wait_for(timeout=10000)
    row.get_by_role("button", name="Inspect review").click()
    dlg = pg.get_by_role("dialog", name="Review: Orbital Audit")
    dlg.wait_for(timeout=8000)
    has_files = dlg.locator(".file-card").count() >= 1
    has_verdicts = dlg.locator(".project-verdict").count() >= 2 and "undefined" not in dlg.inner_text()
    ctx.shot(pg)
    if ctx.vp == "m":
        dlg.get_by_role("button", name="Accept").click()
        pg.wait_for_function(
            f"() => !document.querySelector('.list-item[data-id=\"{seed_main.proj_id}\"] .proj-review')",
            timeout=10000,
        )
        accepted = ctx.env.store.project_get(seed_main.proj_id)["status"] == "done"
    else:
        dlg.get_by_role("button", name="Close review").click()
        accepted = True
    return has_files and has_verdicts and accepted, f"files={has_files} verdicts={has_verdicts} accepted={accepted}"


@edge("J07-E10", vps=("d",))
def j07_e10(ctx):
    pg = ctx.page()
    go(ctx, pg, "projects")
    row = pg.locator(f'.list-item[data-id="{seed_main.proj_id}"]')
    row.wait_for(timeout=10000)
    row.get_by_role("button", name="Briefing").click()
    bdlg = pg.get_by_role("dialog", name="Briefing for Orbital Audit")
    bdlg.wait_for(timeout=8000)
    md_ok = bdlg.locator(".md__h", has_text="Orbital Audit Briefing").count() == 1
    bdlg.get_by_role("button", name="Raw").click()
    raw_ok = "# Orbital Audit Briefing" in bdlg.locator("pre").inner_text()
    ctx.shot(pg)
    bdlg.get_by_role("button", name="Close").click()

    # Archive & Restore finished project
    drow = pg.locator(f'.list-item[data-id="{seed_main.proj_done_id}"]')
    drow.wait_for(timeout=8000)
    drow.get_by_role("button", name="Archive").click()
    pg.wait_for_function(
        f"() => !document.querySelector('.list-item[data-id=\"{seed_main.proj_done_id}\"]')",
        timeout=8000,
    )
    pg.get_by_role("button", name="Show archived (1)").click()
    arow = pg.locator(f'.list-item[data-id="{seed_main.proj_done_id}"]')
    arow.wait_for(timeout=8000)
    arow.get_by_role("button", name="Restore").click()
    pg.get_by_role("button", name="Archive").first.wait_for(timeout=8000)
    return md_ok and raw_ok, f"md={md_ok} raw={raw_ok}"


@edge("J07-E11", vps=("d", "m"))
def j07_e11(ctx):
    # The app reconciles running tasks on boot, so start work after startup.
    if ctx.env.store.todo_get(seed_main.build_id)["state"] == "ready":
        ctx.env.store.todo_transition(seed_main.build_id, "in_progress")
    pg = ctx.page(dark=(ctx.vp == "m"))
    go(ctx, pg, "projects")
    row = pg.locator(f'.list-item[data-id="{seed_main.proj_id}"]')
    row.wait_for(timeout=10000)
    totals = row.locator(".list-item__meta").all_text_contents()
    strip_txt = row.locator(".cycle-strip").inner_text()
    row.locator(".proj-cycle-btn").click()
    dlg = pg.locator(".proj-cycle-ov .proj-modal")
    dlg.wait_for(timeout=8000)
    dlg.locator(".cycle-todo").first.wait_for(timeout=8000)
    dlg.locator(".cycle-history > summary").filter(has_text="Plan revisions").click()
    dlg_txt = dlg.inner_text()
    ov = pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
    ctx.shot(pg)
    dlg.get_by_role("button", name="Close work cycle").click()
    dlg_low = dlg_txt.lower()
    pg.locator(f'.list-item[data-id="{seed_main.live_id}"] .proj-cycle-btn').click()
    dlg.locator(".cycle-todo").first.wait_for()
    states = {card.locator(".cycle-todo__key").inner_text(): card.locator(".cycle-todo__state").inner_text()
              for card in dlg.locator(".cycle-todo").all()}
    ctx.shot(pg, "active")
    ok = (
        any(t.startswith("Worker totals") for t in totals)
        and any(t.startswith("Manager ·") for t in totals)
        and "Implemented 2/2" in strip_txt
        and "Manager accepted 2/2" in strip_txt
        and "Parse telemetry stream" in dlg_txt
        and "n/a reason:" in dlg_low
        and "integrated final review" in dlg_low
        and "T1:local_ok" in dlg_txt
        and "Assigned to analyst" in dlg_txt and "telemetry.md" in dlg_txt
        and "T1 · project worker → analyst" in dlg_txt and "Separate schema review" in dlg_txt
        and states == {"Build": "In progress", "Publish": "Blocked", "Verify": "Ready"}
        and "Awaiting approval" in dlg.inner_text()
        and pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        and ov
    )
    return ok, f"states={states} ov={ov}"


# --- J08: Sandbox resource limits & isolated project desktop sessions --------

@edge("J08-E08", vps=("d",))
def j08_e08(ctx):
    with ctx.env.session() as sess:
        sb = sess.get(f"{ctx.env.base}/api/sandbox", timeout=10).json()
    limits = sb.get("limits") or {}
    pg = ctx.page()
    pg.wait_for_selector(".header__toggle", timeout=10000)
    pg.click(".header__toggle")
    pg.wait_for_selector(".pane.open", timeout=8000)
    ctx.shot(pg)
    ok = (
        isinstance(limits, dict)
        and all(k in limits for k in ("memory", "cpus", "pids_limit", "shm_size", "cpu_shares", "ram_reserve_gb"))
        and pg.locator(".pane.open").is_visible()
    )
    return ok, str(limits)


@edge("J08-E09", vps=("d", "m"))
def j08_e09(ctx):
    import requests as _req
    sid = f"project-{seed_main.proj_id}"
    with ctx.env.session() as sess:
        tk = sess.post(f"{ctx.env.base}/api/desktop/sessions/{sid}/takeover", timeout=10)
        snap = sess.get(f"{ctx.env.base}/api/desktop/sessions", timeout=10).json()
        nsess = _req.Session()
        nsess.post(f"{ctx.env.base}/api/login",
                   json={"email": "neighbor@e.dev", "password": "pass-123456"}, timeout=10)
        foreign = nsess.post(
            f"{ctx.env.base}/api/desktop/sessions/{sid}/takeover",
            timeout=10,
        )
        try:
            pg = ctx.page(dark=(ctx.vp == "m"))
            pg.wait_for_selector(".header__toggle", timeout=10000)
            pg.click(".header__toggle")
            pg.wait_for_selector(".pane.open .pane__session-select", timeout=8000)
            pg.wait_for_function(
                f"() => [...document.querySelectorAll('.pane__session-select option')]"
                f".some(o => o.value === '{sid}')",
                timeout=8000,
            )
            pg.select_option(".pane__session-select", sid)
            # The selector changes before the refresh request updates the label.
            pg.wait_for_function(
                """sid => document.querySelector('.pane__session-select')?.value === sid
                  && document.querySelector('.pane__session-meta')?.textContent.includes(':2 (')""",
                arg=sid, timeout=8000,
            )
            meta = pg.locator(".pane__session-meta").inner_text()
            ov = pg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
            ctx.shot(pg)
            ok = (
                tk.status_code == 200
                and snap.get("active_project_desktops") == 1
                and foreign.status_code == 404
                and ":2" in meta and "1 project desktops" in meta and ov
            )
            return ok, f"tk={tk.status_code} foreign={foreign.status_code} meta={meta} ov={ov}"
        finally:
            sess.delete(f"{ctx.env.base}/api/desktop/sessions/{sid}", timeout=10)


# --- J09: Live agent identity + saved card templates & SSRF guard ------------

@edge("J09-E14", vps=("d", "m"))
@g("identity")
def j09_e14(ctx):
    pg = ctx.page()
    pg.wait_for_selector(".composer__ta", timeout=10000)
    if ctx.vp == "d":
        pg.evaluate("window.__jNoReload = true")
        pg.locator(".composer__ta").fill("Change your name to Lyra and set avatar.")
        pg.locator(".composer__ta").press("Enter")
        pg.get_by_text("Renamed to Lyra", exact=False).wait_for(timeout=12000)
        pg.wait_for_function("() => document.querySelector('.avatar__name')?.textContent === 'Lyra'", timeout=8000)
    else:
        pg.wait_for_selector(".avatar .avatar__circle img", timeout=10000)
    # The name can repaint before the new image has finished downloading.
    # A broken image also reaches complete, so keep the naturalWidth assertion.
    pg.wait_for_function("""() => {
      const img = document.querySelector('.avatar .avatar__circle img');
      return img?.getAttribute('src') && img.complete;
    }""")
    av = pg.evaluate("""() => {
      const img = document.querySelector('.avatar .avatar__circle img');
      const r = document.querySelector('.avatar .avatar__circle')?.getBoundingClientRect();
      return {
        src: img?.getAttribute('src') || '',
        complete: img ? img.complete && img.naturalWidth > 0 : false,
        circ: r ? Math.abs(r.width - r.height) <= 1 && r.width >= 28 : false,
        noReload: window.__jNoReload !== false,
      };
    }""")
    ctx.shot(pg)
    reset_ok = True
    if ctx.vp == "m":
        go(ctx, pg, "settings")
        pg.wait_for_selector(".settings-identity", timeout=10000)
        pg.locator(".settings-identity button", has_text="Reset avatar").click()
        pg.wait_for_function("() => !document.querySelector('.avatar .avatar__circle img')", timeout=8000)
        reset_ok = (pg.locator(".avatar .avatar__circle").text_content() or "").strip() == "L"
    return bool(av["complete"] and av["circ"] and av["noReload"] and reset_ok), str(av)


@edge("J09-E15", vps=("d",))
def j09_e15(ctx):
    pg = ctx.page()
    go(ctx, pg, "settings")
    pg.wait_for_selector(".settings-cards .invite-row", timeout=10000)
    pg.locator(".settings-cards").scroll_into_view_if_needed()
    ctx.shot(pg)
    pg.locator(".settings-cards button", has_text="Delete").click()
    pg.wait_for_function(
        "() => document.querySelector('.settings-cards')?.innerText.includes('No saved card templates yet')",
        timeout=8000,
    )
    # SSRF refusal on non-allowlisted private IP
    pg.fill("#set-1", "http://169.254.169.254/latest/meta-data")
    pg.click(".settings-group .btn--primary >> text=Save")
    pg.wait_for_selector(".toast--error", timeout=8000)
    err = pg.locator(".toast--error").last.inner_text()
    return ("private" in err.lower() or "public" in err.lower() or "blocked" in err.lower() or "address" in err.lower()), err[:90]


# --- J10: Cached sidebar switching & scroll-to-bottom semantics --------------

@edge("J10-E11", vps=("d", "m"))
def j10_e11(ctx):
    pg = ctx.page()
    after0: list[str] = []

    def _watch(route):
        if "/events?after=0" in route.request.url:
            after0.append(route.request.url)
        route.continue_()

    pg.route("**/api/chats/*/events*", _watch)
    pg.goto(ctx.env.base, wait_until="domcontentloaded")
    pg.wait_for_selector(".bubble--agent", timeout=10000)
    pg.evaluate("() => { document.querySelector('.content').scrollTop = 900; }")
    pg.wait_for_timeout(150)

    def tap_chat(cid: int):
        if ctx.vp == "m":
            pg.click(".hamburger")
            pg.wait_for_selector(".sidebar.open", timeout=6000)
        pg.locator(f'.thread[data-chat-id="{cid}"] .thread__title').click()

    after0.clear()
    tap_chat(seed_main.side_chat)
    pg.wait_for_selector("a.entity-ref--resolved", timeout=10000)
    after0.clear()
    tap_chat(seed_main.main_chat)
    pg.wait_for_timeout(400)
    kept = pg.evaluate("() => document.querySelector('.content').scrollTop")
    kept_ok = abs(kept - 900) < 140 and len(after0) == 0

    tap_chat(seed_main.side_chat)
    pg.wait_for_selector("a.entity-ref--resolved", timeout=8000)
    marker = f"Fresh tail reply {ctx.vp}!"
    ctx.env.store.events_append(seed_main.main_chat, "assistant_message", {"text": marker})
    after0.clear()
    tap_chat(seed_main.main_chat)
    pg.get_by_text(marker, exact=True).wait_for(timeout=8000)
    pg.wait_for_timeout(250)
    dist = pg.evaluate("() => { const s = document.querySelector('.content'); return s.scrollHeight - s.scrollTop - s.clientHeight; }")
    ctx.shot(pg)
    return kept_ok and dist < 60 and len(after0) == 0, f"kept={kept} dist={dist} after0={after0}"


if __name__ == "__main__":
    sys.exit(run(env_factory, ("J01-", "J02-", "J03-", "J05-", "J07-", "J08-", "J09-", "J10-"),
                 only_registered=True))
