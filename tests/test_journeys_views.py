"""Journeys J05-J12: Feed, ideas and goals, projects, sandbox, settings,
shell navigation, hostile environments, data extremes.

Same contract as test_journeys_core.py: one ``@edge`` per transition in
docs/journeys/*.json, the expectation written there first, measured in
real Chromium at 1280x800 (d) and 375x812 (m), a screenshot under
shots/journeys/, NOTRUN with a reason for what is pinned elsewhere.

Script-style: PASS/FAIL per edge, TOTAL n FAIL m, non-zero on any FAIL.
"""
from __future__ import annotations

import json
import time

from journey_kit import Env, edge, not_run, run

TAB_VIEWS = ["chat", "feed", "ideas", "goals", "library", "approvals", "projects"]
LONG200 = "L" * 200
SHAPED = "<img src=x onerror=window.__xss=1>"
NAMES_JS = """() => { const out = [];
  const vis = (e) => e.offsetParent !== null || e.getClientRects().length;
  for (const e of document.querySelectorAll('button, a[href], input, select, textarea, summary')) {
    if (!vis(e) || e.type === 'hidden') continue;
    const name = (e.getAttribute('aria-label') || (e.labels && e.labels[0] && e.labels[0].textContent)
      || e.textContent || e.title || e.placeholder || '').trim();
    if (!name) out.push(e.tagName.toLowerCase() + '.' + e.className);
  } return out; }"""


def seed_rich(store, uid, anchor):
    store.events_append(anchor, "assistant_message", {"text": "hello"})
    # the Feed tab holds researched posts: more than one page of them
    for i in range(130):
        store.feed_add(uid, "post", f"Post {i}", f"body {i}", chat_id=None,
                       sources=[{"title": f"src {i}", "url": f"https://news.example/{i}"}])
    side = store.chat_create(uid, "Deep target", "side")["id"]
    store.events_append(side, "user_message", {"text": "q"})
    store.feed_add(uid, "work_done", "Linked post", "see chat", chat_id=side)
    store.idea_add(uid, "Agent suggestion A", "do a thing", source="agent")
    store.idea_add(uid, "Agent suggestion B", "do another", source="agent")
    store.idea_add(uid, "My own idea", "", source="user")
    store.goal_add(uid, "Ship it", "this week")
    store.goal_add(uid, "Watch price", "", section="tracking")
    for title, status in (("Run job", "running"), ("Wait job", "waiting"), ("Done job", "done"),
                          ("Failed job", "failed")):
        p = store.project_add(uid, title, "spec", time.time())
        store.project_set(p["id"], {"status": status, "checks": 2, "last_report": f"{title} report"})
    store.memory_write(uid, "MEMORY", "# MEMORY\n- fact\n")
    now = int(time.time())
    for k in range(9):   # the d and m runs each Remove one, so >= 7 must remain
        store.interest_record(uid, f"Interest topic {k}", ("interest", "open_question")[k % 2],
                              "active" if k % 3 else "dormant",
                              [{"chat_id": side, "seq": 1, "created_at": now - 86400 * (k + 1)}], now)


def seed_extremes(store, uid, anchor):
    for i in range(500):
        store.feed_add(uid, "post", f"Feed {i}", "b")
    for i in range(200):
        c = store.chat_create(uid, f"chat {i}", "side")["id"]
        store.events_append(c, "user_message", {"text": f"hello {i}"})
    c = store.chat_create(uid, LONG200, "side")["id"]
    store.events_append(c, "user_message", {"text": "long title"})
    store.events_append(c, "assistant_message", {"text": "T" * 300})
    store.goal_add(uid, LONG200, LONG200)
    store.idea_add(uid, LONG200, LONG200)
    store.feed_add(uid, "post", LONG200, LONG200)
    sh = store.chat_create(uid, SHAPED, "side")["id"]
    store.events_append(sh, "user_message", {"text": SHAPED})
    store.goal_add(uid, SHAPED, SHAPED)
    store.idea_add(uid, SHAPED, SHAPED)
    store.feed_add(uid, "post", SHAPED, SHAPED)


def env_factory(group):
    if group == "empty":
        return Env(seed=None)
    if group == "extremes":
        return Env(seed=seed_extremes)
    return Env(seed=seed_rich, steps=[{"role": "assistant", "content": "ok"}] * 4)


def g(group):
    def deco(fn):
        fn.group = group
        return fn
    return deco


def go(ctx, pg, view):
    pg.wait_for_selector(".sidebar", state="attached", timeout=10000)
    if view == "settings":
        pg.evaluate("nav('settings')")
    else:
        pg.click(f".tab[data-tab='{view}']")
    pg.wait_for_timeout(700)


def overflow(pg):
    return pg.evaluate("document.documentElement.scrollWidth - innerWidth")


def drawer(ctx, pg):
    if ctx.vp == "m":
        pg.click(".hamburger")
        pg.wait_for_timeout(300)


# --------------------------------------------------------------------- J05
@edge("J05-E01")
@g("empty")
def j05_e01(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    ok = pg.locator(".empty").count() == 1 and pg.locator(".feed-prompt textarea").count() == 1
    ctx.shot(pg)
    return ok, "empty copy + prompt editor"


@edge("J05-E02")
def j05_e02(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    m = pg.evaluate("""() => { const u = document.querySelector('.feed-row--unseen');
      const mk = u.querySelector('.unread-marker'); const r = mk.getBoundingClientRect();
      return { dot: r.width <= 12 && r.height <= 12, fs: getComputedStyle(mk).fontSize,
               unseen: document.querySelectorAll('.feed-row--unseen').length }; }""")
    ctx.shot(pg)
    return m["dot"] and m["fs"] == "0px" and m["unseen"] > 0, json.dumps(m)


@edge("J05-E03", vps=("d",))
def j05_e03(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    b0 = int(pg.text_content("[data-tab=feed] .tab__badge") or 0)
    pg.locator(".feed-row--unseen").first.click(); pg.wait_for_timeout(900)
    b1 = int(pg.text_content("[data-tab=feed] .tab__badge") or 0)
    return b1 == b0 - 1, f"badge {b0} -> {b1}"


@edge("J05-E04", vps=("d",))
def j05_e04(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    h = pg.locator(".feed-react").first
    h.click(); pg.wait_for_timeout(500)
    now = h.text_content()
    pg.reload(); go(ctx, pg, "feed")
    return now == "♥" and pg.locator(".feed-react").first.text_content() == "♥", f"{now!r}"


@edge("J05-E05", vps=("d",))
def j05_e05(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    title = pg.locator(".feed-title").nth(2).text_content()
    pg.locator(".feed__more").nth(2).click()
    items = [t.strip() for t in pg.locator(".menu button").all_text_contents()]
    pg.click(".menu .danger"); pg.wait_for_selector(".toast__action", timeout=4000)
    gone = pg.locator(f".feed-title:text-is('{title}')").count() == 0
    pg.click(".toast__action"); pg.wait_for_timeout(1200)
    back = pg.locator(f".feed-title:text-is('{title}')").count() == 1
    return items == ["Report post", "Delete"] and gone and back, \
        f"menu={items} removed={gone} restored={back}"


@edge("J05-E06", vps=("d",))
def j05_e06(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    row = pg.locator(".feed-row[data-kind='post']").first
    title = row.locator(".feed-title").text_content()
    row.locator(".btn:has-text('Discuss')").click(); pg.wait_for_timeout(900)
    val = pg.input_value(".composer__ta")
    return title in val, f"composer holds {val[:40]!r}"


@edge("J05-E07", vps=("d",))
def j05_e07(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    n0 = pg.locator(".feed-row").count()
    pg.click(".feed-older__btn"); pg.wait_for_timeout(1200)
    n1 = pg.locator(".feed-row").count()
    btn = pg.locator(".feed-older__btn").count()
    sentence = "whole feed" in pg.locator(".feed-list").inner_text().lower()
    return n1 > n0 and btn == 0 and not sentence, \
        f"{n0} -> {n1} button left={btn} sentence={sentence}"


@edge("J05-E08", vps=("d",))
def j05_e08(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    idle_hidden = pg.locator(".feed-prompt .btn--primary").is_hidden()
    pg.fill(".feed-prompt textarea", "only news about rockets")
    pg.click(".feed-prompt .btn--primary"); pg.wait_for_timeout(800)
    ok = "Prompt saved" in pg.text_content(".feed-prompt__status")
    pg.route("**/api/feed/prompt", lambda r: r.fulfill(status=500, body='{"detail":"internal error"}',
                                                      headers={"content-type": "application/json"}))
    pg.fill(".feed-prompt textarea", "draft kept")
    pg.click(".feed-prompt .btn--primary"); pg.wait_for_timeout(800)
    kept = pg.input_value(".feed-prompt textarea")
    return idle_hidden and ok and kept == "draft kept", \
        f"idle save hidden={idle_hidden} saved={ok} kept={kept!r}"


@edge("J05-E09", vps=("d",))
def j05_e09(ctx):
    # a notification from background work (the seeded "work done" row) is not
    # Feed content: it never shows in the Feed
    pg = ctx.page(); go(ctx, pg, "feed")
    pg.wait_for_selector(".feed-row", timeout=15000)
    n = pg.locator(".feed-row:has-text('Linked post')").count()
    return n == 0, f"notification rows in the Feed: {n}"


@edge("J05-E10", vps=("m",))
def j05_e10(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    ov = overflow(pg); ctx.shot(pg)
    return ov <= 0, f"overflow {ov}px"


@edge("J05-E11", vps=("d", "m"))
@g("empty")
def j05_e11(ctx):
    import requests
    email = f"fresh{time.time_ns()}@e.dev"
    r = requests.post(f"{ctx.env.base}/api/register",
                      json={"email": email, "password": "journey-pass-1"}, timeout=10)
    pg = ctx.page(signed_in=False)
    pg.context.add_cookies([{"name": "tb_session", "value": r.cookies["tb_session"],
                             "url": ctx.env.base}])
    pg.reload()
    go(ctx, pg, "feed")
    titles = [t.strip() for t in pg.locator(".feed-title").all_text_contents()]
    unread = pg.locator(".unread-marker").count()
    badge = pg.locator("[data-tab=feed] .tab__badge:visible").count()
    ctx.shot(pg)
    ok = (len(titles) == 6 and titles[0] == "Your Feed is just getting started"
          and titles[-1] == "Come back soon to see what's new" and unread == 0 and badge == 0)
    return ok, f"{len(titles)} cards first={titles[:1]} unread={unread} badge={badge}"


@edge("J05-E12", vps=("d",))
def j05_e12(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    title = pg.locator(".feed-title").nth(1).text_content()
    pg.locator(".feed__more").nth(1).click()
    pg.click(".menu button:has-text('Report post')")
    pg.wait_for_selector(".toast__action", timeout=4000)
    said = "write about this again" in pg.text_content(".toasts")
    gone = pg.locator(f".feed-title:text-is('{title}')").count() == 0
    never = title in ctx.env.session().get(f"{ctx.env.base}/api/feed").text
    pg.click(".toast__action"); pg.wait_for_timeout(1200)
    back = pg.locator(f".feed-title:text-is('{title}')").count() == 1
    return said and gone and back and not never, \
        f"toast={said} removed={gone} server-dropped={not never} restored={back}"


# --------------------------------------------------------------------- J06
@edge("J06-E01")
def j06_e01(ctx):
    pg = ctx.page(); go(ctx, pg, "ideas")
    n0 = pg.locator(".idea-grid .card").count()
    pg.fill(".create-row input >> nth=0", "fresh idea")
    pg.press(".create-row input >> nth=0", "Enter"); pg.wait_for_timeout(1200)
    n1 = pg.locator(".idea-grid .card").count()
    return n1 == n0 + 1 and pg.input_value(".create-row input >> nth=0") == "", f"{n0} -> {n1}"


@edge("J06-E02")
def j06_e02(ctx):
    pg = ctx.page(); go(ctx, pg, "ideas")
    pg.click(".create-row .btn--primary"); pg.wait_for_timeout(300)
    hint = (pg.text_content(".create-row__hint") or "").strip()
    return len(hint) > 3, repr(hint)


@edge("J06-E03", vps=("d",))
def j06_e03(ctx):
    pg = ctx.page(); go(ctx, pg, "ideas")
    pg.locator(".card:has-text('My own idea') .btn--primary").click()
    pg.wait_for_selector(".modal__card", timeout=3000)
    ctx.shot(pg)
    return pg.get_attribute(".modal__card", "role") == "dialog", "graduate dialog open"


@edge("J06-E04", vps=("d",))
def j06_e04(ctx):
    pg = ctx.page(); go(ctx, pg, "ideas")
    pg.locator(".card:has-text('Agent suggestion B') [data-action=snooze]").click(); pg.wait_for_timeout(900)
    gone = pg.locator(".card:has-text('Agent suggestion B')").count()
    pg.reload(); go(ctx, pg, "ideas")
    sn = pg.locator(".section__title:text-is('Snoozed')").count()
    return sn == 1, f"card count after snooze {gone}, Snoozed section={sn}"


@edge("J06-E05", vps=("d",))
def j06_e05(ctx):
    pg = ctx.page(); go(ctx, pg, "ideas")
    pg.locator(".card:has-text('fresh idea') [data-action=delete]").first.click()
    pg.wait_for_timeout(500)
    return pg.locator(".modal__card").count() == 1, "a confirm dialog stands between the click and the delete"


@edge("J06-E06")
def j06_e06(ctx):
    pg = ctx.page(); go(ctx, pg, "ideas")
    bad = pg.evaluate("""() => { const cards = [...document.querySelectorAll('.idea-grid .card')];
      const rs = cards.map(c => c.getBoundingClientRect()); const bad = [];
      cards.forEach((c, i) => { c.querySelectorAll('button').forEach(b => {
          if (b.getBoundingClientRect().right > rs[i].right + 1) bad.push('clip:' + b.textContent); });
        rs.forEach((r, j) => { if (j > i && r.left < rs[i].right - 1 && r.right > rs[i].left + 1 &&
          r.top < rs[i].bottom - 1 && r.bottom > rs[i].top + 1) bad.push('overlap'); }); }); return bad; }""")
    ctx.shot(pg)
    return not bad and overflow(pg) <= 0, str(bad)


@edge("J06-E07", vps=("d",))
def j06_e07(ctx):
    pg = ctx.page(); go(ctx, pg, "goals")
    pg.click(".page-head .btn--primary"); pg.wait_for_selector(".modal__card")
    pg.fill(".modal__card input >> nth=0", "Brand new goal")
    pg.click(".modal__card .btn--primary"); pg.wait_for_timeout(1200)
    return pg.locator(".g__title:text-is('Brand new goal')").count() == 1, "row added"


@edge("J06-E08", vps=("d",))
def j06_e08(ctx):
    pg = ctx.page(); go(ctx, pg, "goals")
    row = pg.locator(".goal-row:has-text('Brand new goal')")
    row.locator(".goal__del").click()
    pg.locator(".menu .danger").click(); pg.wait_for_timeout(400)
    still = row.count()
    pg.locator(".menu .danger").click(); pg.wait_for_timeout(900)
    return still == 1 and row.count() == 0, f"after first click {still}, after confirm {row.count()}"


@edge("J06-E10", vps=("d",))
def j06_e10(ctx):
    pg = ctx.page(); go(ctx, pg, "goals")
    cb = pg.locator(".goal-row:has-text('Ship it') input")
    cb.focus(); pg.keyboard.press("Space"); pg.wait_for_timeout(800)
    on = pg.locator(".goal-row:has-text('Ship it').is-done").count()
    pg.reload(); go(ctx, pg, "goals")
    return on == 1 and pg.locator(".goal-row:has-text('Ship it').is-done").count() == 1, "ticked by keyboard, persisted"


not_run({"J06-E09": "rename/detail edits pinned by tests/test_manage_wiring_pixel.py (19 checks)"})


# --------------------------------------------------------------------- J07
@edge("J07-E04", vps=("d", "m"))
@g("empty")
def j07_e04(ctx):
    pg = ctx.page(); go(ctx, pg, "projects")
    ctx.shot(pg)
    return "No projects yet" in (pg.text_content(".empty__title") or ""), "empty copy"


@edge("J07-E05")
def j07_e05(ctx):
    pg = ctx.page(); go(ctx, pg, "projects")
    m = pg.evaluate("""() => ({ groups: document.querySelectorAll('.group-title').length,
      chips: [...document.querySelectorAll('.list-item')].map(r => r.querySelectorAll('.chip').length) })""")
    ctx.shot(pg)
    return m["groups"] == 4 and all(c == 1 for c in m["chips"]), json.dumps(m)


@edge("J07-E06", vps=("d",))
def j07_e06(ctx):
    pg = ctx.page(); go(ctx, pg, "projects")
    pg.locator(".list-item >> text=Transcript").first.click(); pg.wait_for_selector(".modal__card", timeout=5000)
    pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
    return pg.locator(".modal__card").count() == 0, "modal closes on Esc"


@edge("J07-E07", vps=("d",))
def j07_e07(ctx):
    pg = ctx.page(); go(ctx, pg, "projects")
    pg.locator(".list-item:has-text('Run job') .btn:has-text('Stop')").click(); pg.wait_for_timeout(1500)
    row = pg.locator(".list-item:has-text('Run job')")
    return row.locator(".chip[data-status=cancelled]").count() == 1 and row.locator("text=Stop").count() == 0, "cancelled, Stop gone"


@edge("J07-E08", vps=("m",))
def j07_e08(ctx):
    pg = ctx.page(); go(ctx, pg, "projects")
    h = pg.evaluate("Math.min(...[...document.querySelectorAll('.list-item .btn')].map(b => b.getBoundingClientRect().height))")
    return h >= 36 and overflow(pg) <= 0, f"smallest button {h:.0f}px, overflow {overflow(pg)}"


not_run({"J07-E01": "cron form validation: tests/test_manage_wiring_pixel.py + test_cron_audit.py",
         "J07-E02": "run-now/history: tests/test_cron_audit.py",
         "J07-E14": "event task controls and status: tests/test_trigger_settings.py",
         "J07-E13": "approval, CLI and notification verdicts: tests/test_trigger_cli.py",
         "J07-E03": "pause/resume: tests/test_cron_audit.py"})


# --------------------------------------------------------------------- J08
@edge("J08-E01")
def j08_e01(ctx):
    pg = ctx.page(); pg.wait_for_selector(".header__toggle")
    pg.click(".header__toggle"); pg.wait_for_timeout(700)
    ok = pg.get_attribute(".header__toggle", "aria-pressed") == "true" and pg.evaluate("document.querySelector('.pane').classList.contains('open')")
    ctx.shot(pg)
    return ok, "pane open, button pressed"


@edge("J08-E02", vps=("d",))
def j08_e02(ctx):
    pg = ctx.page(); pg.wait_for_selector(".header__toggle")
    pg.click(".header__toggle"); pg.click(".pane__close"); pg.wait_for_timeout(400)
    closed = not pg.evaluate("document.querySelector('.pane').classList.contains('open')")
    pg.reload(); pg.wait_for_selector(".header__toggle")
    return closed and pg.get_attribute(".header__toggle", "aria-pressed") == "false", "closed and remembered"


@edge("J08-E03", vps=("d",))
def j08_e03(ctx):
    pg = ctx.page(); pg.wait_for_selector(".header__toggle")
    pg.click(".header__toggle"); pg.wait_for_selector(".pane__takeover:not([disabled])", timeout=12000)
    pg.click(".pane__takeover"); pg.wait_for_timeout(1500)
    go(ctx, pg, "feed")
    vis = pg.locator(".header__takeover").is_visible()
    ctx.shot(pg)
    return vis, "chip visible from the Feed tab"


@edge("J08-E04", vps=("d",))
def j08_e04(ctx):
    pg = ctx.page(); pg.wait_for_selector(".header__toggle")
    pg.click(".header__toggle"); pg.wait_for_selector(".pane__takeover:not([disabled])", timeout=12000)
    if not pg.locator(".header__takeover").is_visible():
        pg.click(".pane__takeover"); pg.wait_for_timeout(1000)
    pg.click(".pane__takeover"); pg.wait_for_timeout(1500)
    return not pg.locator(".header__takeover").is_visible(), "chip cleared on hand-back"


@edge("J08-E06", vps=("m",))
def j08_e06(ctx):
    pg = ctx.page(); pg.wait_for_selector(".header__toggle")
    pg.click(".header__toggle"); pg.wait_for_timeout(800)
    r = pg.evaluate("(() => { const b = document.querySelector('.pane').getBoundingClientRect(); const c = document.querySelector('.pane__close').getBoundingClientRect();"
                    " return { bottom: b.bottom, top: b.top, h: innerHeight, closeIn: c.top >= b.top && c.bottom <= b.bottom }; })()")
    ctx.shot(pg)
    return abs(r["bottom"] - r["h"]) <= 1 and r["top"] > 40 and r["closeIn"], json.dumps(r)


@edge("J08-E07", vps=("d",))
def j08_e07(ctx):
    pg = ctx.page(); pg.wait_for_selector(".header__toggle"); pg.click(".header__toggle")
    pg.wait_for_selector(".pane__controls button >> text=Paste access")
    off = pg.locator("text=Paste access: off").count()
    pg.click("text=Paste access: off")
    return off == 1 and pg.locator("text=Paste access: on").count() == 1, "off by default, toggles"


not_run({"J08-E05": "a stopped sandbox needs a controllable container; pinned by tests/test_takeover.py and test_lifecycle_pixel.py"})


# --------------------------------------------------------------------- J09
@edge("J09-E01", vps=("d",))
def j09_e01(ctx):
    pg = ctx.page(); go(ctx, pg, "settings")
    pg.fill("#set-3", "fake-2")
    pg.click(".settings-group .btn--primary >> text=Save"); pg.wait_for_selector(".toast:has-text('saved')", timeout=6000)
    return pg.input_value("#set-2") == "" and "saved" in (pg.get_attribute("#set-2", "placeholder") or ""), "key masked, field empty"


@edge("J09-E02", vps=("d",))
def j09_e02(ctx):
    pg = ctx.page(); go(ctx, pg, "settings")
    pg.fill("#set-3", "x" * 2001)
    pg.click(".settings-group .btn--primary >> text=Save"); pg.wait_for_selector(".toast--error", timeout=6000)
    t = pg.text_content(".toast--error")
    return "at most" in t, repr(t)


@edge("J09-E03", vps=("d",))
def j09_e03(ctx):
    pg = ctx.page(); go(ctx, pg, "settings")
    pg.locator(".memory__ta").scroll_into_view_if_needed()
    pg.fill(".memory__ta", "edited but unsaved")
    pg.click(".tab[data-tab=feed]"); pg.wait_for_selector(".modal__card", timeout=3000)
    txt = pg.text_content(".modal__card h3")
    return "Discard" in txt, repr(txt)


@edge("J09-E06", vps=("d",))
def j09_e06(ctx):
    pg = ctx.page(); go(ctx, pg, "settings")
    pg.locator(".settings-secrets").scroll_into_view_if_needed()
    ins = pg.locator(".settings-secrets input")
    ins.nth(0).fill("api_token"); ins.nth(1).fill("sup3r-s3cret-value")
    pg.click(".settings-secrets .btn--primary"); pg.wait_for_timeout(1000)
    pg.reload(); go(ctx, pg, "settings")
    body = pg.text_content(".settings-secrets")
    return "api_token" in body and "sup3r-s3cret-value" not in body, "name listed, value never rendered"


@edge("J09-E07")
def j09_e07(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached")
    drawer(ctx, pg)
    pg.click(".theme-toggle"); pg.wait_for_timeout(300)
    dark = pg.evaluate("document.documentElement.classList.contains('dark')")
    pg.reload(); pg.wait_for_selector(".sidebar", state="attached")
    again = pg.evaluate("document.documentElement.classList.contains('dark')")
    ctx.shot(pg)
    return dark and again, "dark applies at once and persists"


@edge("J09-E08", vps=("m",))
def j09_e08(ctx):
    pg = ctx.page(); go(ctx, pg, "settings")
    ov = overflow(pg); ctx.shot(pg)
    return ov <= 0, f"overflow {ov}px"


@edge("J09-E09", vps=("d",))
def j09_e09(ctx):
    pg = ctx.page(); go(ctx, pg, "settings")
    bad = pg.evaluate(NAMES_JS)
    return not bad, str(bad[:6])


@edge("J09-E10", vps=("d",))
def j09_e10(ctx):
    pg = ctx.page(); pg.wait_for_selector(".bubble")
    pg.click("text=Sign out"); pg.wait_for_selector(".auth__card")
    pg.go_back(); pg.wait_for_timeout(1200)
    return pg.locator(".bubble").count() == 0, "nothing private after sign-out + back"


@edge("J09-E20", vps=("d", "m"))
def j09_e20(ctx):
    from playwright.sync_api import expect
    pg = ctx.page()
    node = dict(id=42, name="Test laptop", os="linux", arch="x86_64", online=True,
                status="online", permissions={}, capabilities=dict(desktop=True, desktop_control=True))
    pg.context.route("**/api/nodes", lambda route: route.fulfill(json={"nodes": [node]}))
    changes = []

    def save(route):
        changes.append(route.request.post_data_json["permissions"])
        route.fulfill(json=node)

    pg.context.route("**/api/nodes/42", save)
    go(ctx, pg, "settings")
    pg.locator(".node-perms summary").click()
    view = pg.locator('[data-node-perm="desktop"]')
    control = pg.locator('[data-node-perm="desktop_control"]')
    assert "model provider" in pg.locator(".node-perms").inner_text()
    expect(control).to_be_disabled()
    view.check()
    expect(control).to_be_enabled()
    control.check()
    expect(view).to_be_enabled()
    ctx.shot(pg)
    view.uncheck()
    expect(view).to_be_enabled()
    expect(control).to_be_disabled()
    expect(control).not_to_be_checked()
    return changes == [{"desktop": True}, {"desktop_control": True}, {"desktop": False}], "separate grants and withdrawal"


@edge("J09-E11", vps=("d",))
def j09_e11(ctx):
    import requests
    em = f"other{int(time.time()*1000)}@e.dev"
    requests.post(f"{ctx.env.base}/api/register", json={"email": em, "password": "journey-pass-1"}, timeout=10)
    pg = ctx.page(signed_in=False); pg.wait_for_selector(".auth__card")
    pg.fill("#auth-email", em); pg.fill("#auth-pass", "journey-pass-1"); pg.press("#auth-pass", "Enter")
    pg.wait_for_selector(".sidebar", timeout=10000); go(ctx, pg, "settings")
    body = pg.text_content(".settings-body")
    return pg.input_value("#set-1") == "" and "api_token" not in body and "fake" not in pg.input_value("#set-3"), "its own empty settings only"


@edge("J09-E12", vps=("d", "m"))
def j09_e12(ctx):
    pg = ctx.page(); go(ctx, pg, "settings")
    m = pg.evaluate("""() => {
      const groups = [...document.querySelectorAll('.settings-body > .settings-group')];
      const rail = [...document.querySelectorAll('.settings-nav button')].map(b => b.textContent);
      const save = document.querySelector('.settings-subagent .settings-save').getBoundingClientRect();
      const next = document.querySelector('.settings-skills').getBoundingClientRect();
      const key = document.querySelector('.field__toggle');
      const row = key.closest('.field__row');
      return { order: groups.map(g => g.querySelector('h3').textContent), rail,
               ledes: groups.every(g => (g.querySelector('.settings-group__lede') || {}).textContent),
               gap: next.top - save.bottom,
               sameRow: Math.abs(key.getBoundingClientRect().top - row.querySelector('input').getBoundingClientRect().top) < 4,
               over: document.documentElement.scrollWidth - innerWidth }; }""")
    want = ["LLM endpoint", "Extensions", "Agent", "Proactive", "Interests", "Memory files", "Secrets", "Access & invites", "Notifications", "Nodes", "System", "Android app", "Appearance"]
    ctx.shot(pg)
    ok = m["order"] == want and m["rail"] == want and m["ledes"] and m["gap"] >= 24 and m["sameRow"] and m["over"] <= 0
    return ok, json.dumps({k: v for k, v in m.items() if k != "rail"})


@edge("J09-E18", vps=("d", "m"))
def j09_e18(ctx):
    pg = ctx.page()
    node = dict(id=42, name='Test laptop', os='linux', arch='x86_64', version='1.0.0',
                status='online', online=True, permissions={}, capabilities={},
                release=dict(state='available', version='1.1.0', notes='Improve reconnects.',
                             target='a' * 64))
    pg.context.route('**/api/nodes', lambda route: route.fulfill(json={'nodes': [node]}))
    pg.context.route('**/api/nodes/42/release', lambda route: route.fulfill(json={
        **node, 'update': dict(phase='installing', version='1.1.0')}))
    go(ctx, pg, "settings")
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


@edge("J09-E13", vps=("d", "m"))
def j09_e13(ctx):
    pg = ctx.page(); go(ctx, pg, "settings")
    pg.locator(".settings-interests").scroll_into_view_if_needed()
    rows = pg.locator(".settings-interests .interest-row")
    visible = rows.locator("visible=true").count()
    first = rows.first
    meta = first.locator(".interest-row__meta").text_content()
    first.locator("summary").click(); pg.wait_for_timeout(200)
    quote = first.locator(".interest-quote").first
    qtext = quote.text_content()
    ctx.shot(pg, "open")
    quote.click(); pg.wait_for_timeout(1200)
    jumped = (pg.text_content(".thread.is-active .thread__title") or "").strip() == "Deep target" \
        if ctx.vp == "d" else pg.locator(".composer__ta").count() == 1
    go(ctx, pg, "settings")
    pg.locator(".settings-interests").scroll_into_view_if_needed()
    try:
        pg.wait_for_selector(".interest-list__all", timeout=8000)
    except Exception:  # noqa: BLE001
        return False, "no Show all button: " + pg.evaluate(
            "(document.querySelector('.settings-interests')||{innerText:'no group; view='+state.view}).innerText.slice(0,160)")
    total = int(pg.text_content(".interest-list__all").split()[-1])
    pg.click(".interest-list__all"); pg.wait_for_timeout(200)
    all_rows = pg.locator(".settings-interests .interest-row").locator("visible=true").count()
    title = pg.locator(".settings-interests .interest-row__topic").nth(2).text_content()
    pg.locator(".settings-interests .interest-row").nth(2).locator("text=Remove").click(); pg.wait_for_timeout(800)
    left = pg.locator(".settings-interests .interest-row").count()
    api = ctx.env.session().get(f"{ctx.env.base}/api/interests", timeout=10).json()
    gone = title not in [r["topic"] for r in api]
    ok = (visible == 6 and ("Active" in meta or "Dormant" in meta) and ("Interest" in meta or "Open question" in meta)
          and "last mentioned" in meta and "\u201cq\u201d" in qtext and jumped
          and all_rows == total and left == total - 1 and gone)
    return ok, (f"shown {visible} of {total}, meta={meta.strip()!r}, quote={qtext[:40]!r}, jumped={jumped}, "
                f"all={all_rows}, left={left}, server-gone={gone}")


not_run({"J09-E19": "owned by tests/test_extension_management.py"})
not_run({"J09-E17": "owned by tests/test_extension_safe_ui.py"})
not_run({"J09-E04": "memory save + mtime stamp pinned by tests/test_memory_dirty.py, test_persona_files.py",
         "J09-E05": "quiet-hours validation pinned by tests/test_proactive_ui.py (45 checks)",
         "J09-E21": "X11 attended desktop journey pinned by tests/desktop/test_attended_x11.py (J09-E21 PASS line; requires Xvfb + Tk outside Chromium)",
         **{eid: "owned by tests/test_journeys_backlog.py" for eid in (
             "J05-E13", "J07-E09", "J07-E10", "J08-E08",
             "J09-E14", "J09-E15", "J10-E11",
         )}})


# --------------------------------------------------------------------- J10
@edge("J10-E01")
def j10_e01(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached")
    rows = []
    for v in TAB_VIEWS + ["settings"]:
        go(ctx, pg, v)
        rows.append(pg.evaluate("""() => { const h = document.querySelector('.header').getBoundingClientRect();
          const t = document.querySelector('.header__tabs').getBoundingClientRect();
          return [Math.round(h.height), Math.round(t.top), document.querySelectorAll('.tab.is-active').length]; }"""))
    ctx.shot(pg)
    same = len({(r[0], r[1]) for r in rows}) == 1
    return same and all(r[2] <= 1 for r in rows), str(rows)


@edge("J10-E02")
def j10_e02(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached"); drawer(ctx, pg)
    n0 = pg.locator(".thread").count()
    pg.click(".sidebar__new"); pg.wait_for_timeout(1200)
    return pg.locator(".thread").count() == n0 + 1 and pg.locator(".thread.is-active .thread__title").text_content() == "New chat", "new row, opened"


@edge("J10-E03", vps=("d",))
def j10_e03(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar")
    row = pg.locator(".thread:has-text('Deep target')")
    row.hover(); row.locator("[aria-label='Rename chat']").click(); pg.wait_for_selector(".modal__card input")
    pre = pg.input_value(".modal__card input")
    pg.fill(".modal__card input", "Renamed chat"); pg.press(".modal__card input", "Enter"); pg.wait_for_timeout(900)
    return pre == "Deep target" and pg.locator(".thread__title:text-is('Renamed chat')").count() == 1, f"prefilled {pre!r}"


@edge("J10-E04", vps=("d",))
def j10_e04(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar")
    # The chat is really deleted 5 s after the click unless Undo lands first.
    # Driving delete -> Undo from outside the page costs several round trips,
    # which on a loaded host can exceed that window and turn the check into a
    # race with the product's own timer; do both inside the page, back to back.
    pressed = pg.evaluate("""async () => {
      const row = [...document.querySelectorAll('.thread')].find(r => r.textContent.includes('Renamed chat'));
      row.querySelector("[aria-label='Delete chat']").click();
      for (let i = 0; i < 4000; i++) {          // up to 20 s for the toast on a loaded host
        const undo = document.querySelector('.toast__action');
        if (undo) { undo.click(); return true; }
        await new Promise(r => setTimeout(r, 5));
      }
      return false; }""")
    pg.wait_for_timeout(6500)
    pg.reload(); pg.wait_for_selector(".sidebar")
    return pressed and pg.locator(".thread__title:text-is('Renamed chat')").count() == 1, "undo kept the chat"


@edge("J10-E05", vps=("m",))
def j10_e05(ctx):
    pg = ctx.page(); pg.wait_for_selector(".hamburger")
    pg.click(".hamburger"); pg.wait_for_timeout(400)
    opened = pg.evaluate("document.querySelector('.sidebar').getBoundingClientRect().left >= 0") and pg.locator(".sidebar__scrim").count() == 1
    ctx.shot(pg)
    pg.mouse.click(360, 400); pg.wait_for_timeout(400)
    closed = pg.evaluate("document.querySelector('.sidebar').getBoundingClientRect().right <= 1")
    return opened and closed, f"opened={opened} closed after scrim tap={closed}"


@edge("J10-E06", vps=("m",))
def j10_e06(ctx):
    pg = ctx.page(); pg.wait_for_selector(".hamburger"); pg.click(".hamburger"); pg.wait_for_timeout(300)
    pg.click(".thread__title >> nth=1"); pg.wait_for_timeout(700)
    return pg.evaluate("document.querySelector('.sidebar').getBoundingClientRect().right <= 1"), "drawer closed after choosing"


@edge("J10-E07")
def j10_e07(ctx):
    pg = ctx.page(); go(ctx, pg, "goals"); pg.reload(); pg.wait_for_selector(".sidebar", state="attached"); pg.wait_for_timeout(800)
    v = pg.evaluate("state.view")
    return v == "goals", f"view after reload: {v}"


@edge("J10-E08", vps=("d",))
def j10_e08(ctx):
    pg = ctx.page(); go(ctx, pg, "feed")
    pg.locator(".feed__more").first.focus(); pg.keyboard.press("Enter"); pg.wait_for_selector(".menu")
    pg.keyboard.press("Escape"); pg.wait_for_timeout(300)
    gone = pg.locator(".menu").count() == 0
    back = pg.evaluate("document.activeElement.classList.contains('feed__more')")
    return gone and back, f"closed={gone} focus returned={back}"


@edge("J10-E09", vps=("d",))
def j10_e09(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar")
    pg.click(".sidebar__toggle"); pg.reload(); pg.wait_for_selector(".sidebar")
    return "shown" in pg.text_content(".sidebar__toggle"), pg.text_content(".sidebar__toggle")


@edge("J10-E10", vps=("m",))
def j10_e10(ctx):
    pg = ctx.page(); pg.wait_for_selector(".header__tabs")
    r = pg.evaluate("""() => [...document.querySelectorAll('.tab')].map(t => { const b = t.getBoundingClientRect();
        const l = t.querySelector('.tab__label'); return [Math.round(b.left), Math.round(b.right), l.scrollWidth <= l.clientWidth + 1]; })""")
    ctx.shot(pg)
    return len(r) == 7 and all(a >= 0 and b <= 375 and ok for a, b, ok in r), str(r)


# --------------------------------------------------------------------- J11
@edge("J11-E01", vps=("d",))
def j11_e01(ctx):
    pg = ctx.page(signed_in=False); pg.wait_for_selector(".auth__card")
    probe = ("(() => { const e = document.activeElement; const s = getComputedStyle(e);"
             " return [e.id || e.className, s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0"
             " || s.boxShadow !== 'none']; })()")
    seen = [pg.evaluate(probe)]            # the email field starts focused
    for _ in range(3):
        pg.keyboard.press("Tab")
        seen.append(pg.evaluate(probe))
    order = [s[0] for s in seen]
    # email -> password -> submit -> the sign-up link, a ring on each
    return (all(s[1] for s in seen) and order[0] == "auth-email" and order[1] == "auth-pass"
            and "btn" in order[2] and order[3] == "linkbtn"), str(seen)


@edge("J11-E02")
def j11_e02(ctx):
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


@edge("J11-E03", vps=("d",))
def j11_e03(ctx):
    pg = ctx.page(size={"width": 640, "height": 800}); pg.wait_for_selector(".sidebar", state="attached")
    out = {}
    for v in ("chat", "feed", "settings"):
        go(ctx, pg, v); out[v] = overflow(pg)
    ctx.shot(pg)
    return all(o <= 0 for o in out.values()) and pg.locator(".hamburger").is_visible(), json.dumps(out)


@edge("J11-E04", vps=("d",))
def j11_e04(ctx):
    br = ctx.browser.new_context(bypass_csp=True, viewport=ctx.size, forced_colors="active")
    br.add_cookies([{"name": "tb_session", "value": ctx.env.new_cookie(), "url": ctx.env.base}])
    pg = br.new_page(); pg.goto(ctx.env.base); pg.wait_for_selector(".composer__ta")
    m = pg.evaluate("""() => { const s = getComputedStyle(document.querySelector('.composer__box'));
      const t = getComputedStyle(document.querySelector('.sidebar__new'));
      return { box: s.borderTopStyle + ' ' + s.borderTopWidth, btn: t.borderTopStyle }; }""")
    pg.screenshot(path=str(__import__("journey_kit").SHOTS / "J11-E04-d.png"))
    br.close()
    return m["box"].startswith("solid") and m["btn"] != "none", json.dumps(m)


@edge("J11-E05", vps=("d",))
def j11_e05(ctx):
    pg = ctx.page(dark=True); go(ctx, pg, "feed")
    r = pg.evaluate("""() => { const lum = (c) => { const [r,g,b] = c.match(/\\d+/g).slice(0,3).map(Number).map(v => { v/=255;
        return v <= .03928 ? v/12.92 : ((v+.055)/1.055)**2.4; }); return .2126*r + .7152*g + .0722*b; };
      const cr = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x,y)+.05)/(Math.min(x,y)+.05); };
      const bg = getComputedStyle(document.body).backgroundColor;
      const q = (s) => getComputedStyle(document.querySelector(s));
      const card = q('.feed-row').backgroundColor;
      return { body: cr(q('.page-sub').color, bg), title: cr(q('.feed-title').color, card),
               btn: cr(q('.btn--primary').color, q('.btn--primary').backgroundColor),
               muted: cr(q('.feed-meta').color, card) }; }""")
    ctx.shot(pg)
    return r["body"] >= 4.5 and r["title"] >= 4.5 and r["btn"] >= 4.5 and r["muted"] >= 3, json.dumps({k: round(v, 2) for k, v in r.items()})


@edge("J11-E06", vps=("m",))
def j11_e06(ctx):
    pg = ctx.page(); pg.wait_for_selector(".composer__send")
    m = pg.evaluate("""() => ({ send: document.querySelector('.composer__send').getBoundingClientRect().height,
      tab: Math.min(...[...document.querySelectorAll('.tab')].map(t => t.getBoundingClientRect().height)) })""")
    return m["send"] >= 40 and m["tab"] >= 44, json.dumps(m)


@edge("J11-E07", vps=("d",))
def j11_e07(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached")
    bad = {}
    for v in TAB_VIEWS + ["settings"]:
        go(ctx, pg, v)
        b = pg.evaluate(NAMES_JS)
        if b:
            bad[v] = b[:4]
    return not bad, json.dumps(bad)[:200]


@edge("J11-E08", vps=("d",))
def j11_e08(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached")
    cdp = pg.context.new_cdp_session(pg)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
    pg.click(".thread__title:text-is('chat 3')") if pg.locator(".thread__title:text-is('chat 3')").count() else None
    t0 = time.time(); pg.evaluate("nav('chat')"); pg.wait_for_timeout(1500)
    cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
    return pg.locator(".skeleton").count() == 0, f"settled {time.time() - t0:.1f}s under 4x throttle"


# --------------------------------------------------------------------- J12
@edge("J12-E01")
@g("empty")
def j12_e01(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached")
    miss = []
    for v in ("feed", "ideas", "goals", "library", "approvals", "projects"):
        go(ctx, pg, v)
        n = pg.locator(".empty, .empty--section").count()
        if n < 1:
            miss.append(v)
    ctx.shot(pg)
    return not miss, f"tabs without an explanation: {miss}"


@edge("J12-E02", vps=("d",))
@g("extremes")
def j12_e02(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached")
    t0 = time.time(); go(ctx, pg, "feed")
    rows = pg.locator(".feed-row").count()
    dt = time.time() - t0
    sc = pg.evaluate("(() => { const l = document.querySelector('.sidebar__list'); return l.scrollHeight > l.clientHeight; })()")
    return rows <= 101 and pg.locator(".feed-older__btn").count() == 1 and sc and dt < 4, f"{rows} rows in {dt:.1f}s, sidebar scrolls={sc}"


@edge("J12-E03")
@g("extremes")
def j12_e03(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached")
    out = {}
    for v in ("feed", "ideas", "goals"):
        go(ctx, pg, v); out[v] = overflow(pg)
    ctx.shot(pg)
    return all(o <= 0 for o in out.values()), json.dumps(out)


@edge("J12-E04", vps=("m",))
@g("extremes")
def j12_e04(ctx):
    pg = ctx.page(); pg.wait_for_selector(".hamburger"); pg.click(".hamburger")
    pg.click(f".thread__title:text-is('{LONG200}')"); pg.wait_for_timeout(1000)
    ov = overflow(pg); ctx.shot(pg)
    return ov <= 0, f"overflow {ov}px"


@edge("J12-E05")
@g("extremes")
def j12_e05(ctx):
    pg = ctx.page(); pg.wait_for_selector(".sidebar", state="attached")
    n = 0
    for v in ("feed", "ideas", "goals"):
        go(ctx, pg, v); n += pg.locator("img[src='x']").count()
    ran = pg.evaluate("window.__xss === 1")
    return n == 0 and not ran, f"injected imgs={n} ran={ran}"


if __name__ == "__main__":
    import sys
    sys.exit(run(env_factory, tuple(f"J{n:02d}-" for n in range(5, 13))))
