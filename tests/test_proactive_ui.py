"""gh #36 UI + #34 + #35 visual/behavior gate: Feed, Ideas, Goals/Cron, Proactive.

Private port (default 8931), docker PATH stub, fake LLM, elastic sandbox.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from _boot import wait_up
from _feedkit import drop_onboarding
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = os.environ.get("TB_PORT", "8931")
BASE = f"http://127.0.0.1:{PORT}"
FAKE_PORT = int(os.environ.get("TB_FAKE_PORT", "8932"))
EMAIL = f"ui{int(time.time())}@x.io"
PASSWORD = "ui-pass-1"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f" [{str(detail)[:120]}]" if detail else ""))


def write_stub(tmp):
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "docker"
    stub.write_text('#!/usr/bin/env bash\necho "$*" >> "$STUB_LOG"\nexit 0\n')
    stub.chmod(stub.stat().st_mode | 0o111)
    return stub


def boot_server(tmp):
    stub = write_stub(tmp)
    env = dict(os.environ, PATH=f"{stub.parent}:{os.environ['PATH']}",
               STUB_LOG=str(tmp / "docker.log"),
               TROUBADOUR_PORT=PORT,
               TROUBADOUR_DB_PATH=str(tmp / "d.db"),
               TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
               TROUBADOUR_SANDBOX_MODE="elastic",
               TROUBADOUR_CRON_ENABLED="false",
               TROUBADOUR_DISK_FLOOR_GB="1",
               TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_HEARTBEAT_TICK_S="900")
    srv = subprocess.Popen([sys.executable, "-m", "server.main"], env=env,
                           cwd=str(ROOT), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    return srv, env


def wait_ready(srv):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if srv.poll() is not None:
            raise RuntimeError(f"test server exited during startup (rc={srv.returncode})")
        try:
            if requests.get(f"{BASE}/", timeout=1).ok:
                return
        except (requests.ConnectionError, requests.Timeout):
            pass
        time.sleep(0.25)
    raise TimeoutError("test server did not become ready in 60 seconds")


def stop_process(proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="tb34ui-"))
    srv, env = boot_server(tmp)
    fake = None
    try:
        wait_ready(srv)
        db_path = tmp / "d.db"
        # fake LLM
        fake_env = dict(os.environ, FAKE_STEPS=json.dumps([{"role": "assistant", "content": "ok"}]))
        fake = subprocess.Popen([sys.executable, "-m", "uvicorn", "scripts.fake_llm:app",
                                "--port", str(FAKE_PORT), "--log-level", "warning"],
                               cwd=str(ROOT), env=fake_env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        wait_up(FAKE_PORT)
        s = requests.Session()
        r = s.post(f"{BASE}/api/register", json={"email": EMAIL, "password": PASSWORD}, timeout=10)
        check("register", r.status_code == 201, r.text[:80])
        # in-process seed
        sys.path.insert(0, str(ROOT))
        os.environ.update({k: env[k] for k in env if k.startswith("TROUBADOUR_")})
        os.environ["TROUBADOUR_DB_PATH"] = str(db_path)
        from server import db as dbmod
        store = dbmod.Store(str(db_path))
        con = sqlite3.connect(str(db_path))
        uid = con.execute("SELECT id FROM users WHERE email=?", (EMAIL,)).fetchone()[0]
        con.close()
        # gh #48: boot now greets fresh accounts; this suite's scripted
        # FakeLLM has ONE step and its scenario is a returning user -
        # claim the greeting through the product's one-shot so the
        # greeting turn neither hangs nor consumes that step.
        store.claim_greeting(uid)
        drop_onboarding(store, uid)
        # the Feed tab holds posts (researched, each citing its source);
        # notifications of other kinds live in chat and on the phone
        for n in range(5):
            store.feed_add(uid, "post", f"Feed post {n}", f"body {n}", important=True,
                           sources=[{"title": f"src {n}", "url": f"https://news.example/{n}"}])
        for kind in ["work_done", "found", "alert", "digest", "needs_you"]:
            store.feed_add(uid, kind, f"Feed {kind}", f"body {kind}", important=True)
        store.idea_add(uid, "agent idea one", "agent body one", source="agent")
        store.idea_add(uid, "agent idea two", "agent body two", source="agent")
        store.idea_add(uid, "agent idea three", "agent body three",
                       source="agent")
        store.idea_add(uid, "user idea one", "user body one", source="user")
        s.put(f"{BASE}/api/settings", json={
            "base_url": f"http://127.0.0.1:{FAKE_PORT}/v1",
            "api_key": "sk-ui", "model": "fake", "policy": "standard"}, timeout=10)

        cookie = s.cookies.get("tb_session")

        with sync_playwright() as p:
            browser = p.chromium.launch()
            pg = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 900})
            pg.goto(BASE, wait_until="domcontentloaded")
            pg.evaluate("c => document.cookie='tb_session='+c+'; path=/'", cookie)
            pg.goto(BASE, wait_until="networkidle")

            # --- Feed tab ---
            pg.locator(".tab[data-tab='feed']").click()
            pg.wait_for_selector(".feed-row", timeout=8000)
            rows = pg.locator(".feed-row")
            check("feed: renders 5 rows", rows.count() == 5, f"count={rows.count()}")
            # every post leads with a tile; no notification row is here
            tiles = pg.locator(".feed-row .feed-tile").count()
            check("feed: posts only, each with a tile",
                  tiles == 5
                  and pg.locator(".feed-row[data-kind='post']").count() == 5
                  and pg.locator(".feed-row:has-text('Feed needs_you')").count() == 0,
                  f"tiles={tiles}")
            unseen_markers = pg.locator(".unread-marker").count()
            check("feed: unseen markers on all 5", unseen_markers == 5,
                  f"markers={unseen_markers}")
            badge = pg.locator(".tab[data-tab='feed'] .tab__badge")
            badge_txt = badge.inner_text() if badge.count() else "0"
            check("feed: tab badge shows 5", badge_txt == "5", f"badge={badge_txt}")

            # mark seen on click
            first_row = pg.locator(".feed-row").first
            first_row.click()
            time.sleep(0.6)
            # API check: first feed item seen_at set
            feed_data = s.get(f"{BASE}/api/feed").json()
            seen_count = sum(1 for it in feed_data["items"] if it.get("seen_at"))
            check("feed: click marks seen (api)", seen_count >= 1, f"seen={seen_count}")
            badge_txt2 = (pg.locator(".tab[data-tab='feed'] .tab__badge").inner_text()
                          if pg.locator(".tab[data-tab='feed'] .tab__badge").count() else "0")
            check("feed: badge drops in DOM", badge_txt2 == "4", f"badge={badge_txt2}")
            markers2 = pg.locator(".unread-marker").count()
            check("feed: marker removed from clicked row", markers2 == 4, f"markers={markers2}")

            pg.screenshot(path="/tmp/tb34_feed_1280.png")
            pg.set_viewport_size({"width": 375, "height": 800})
            time.sleep(0.4)
            overflow = pg.evaluate("document.scrollingElement.scrollWidth - window.innerWidth")
            check("feed: no h-overflow at 375", int(overflow) <= 1, f"overflow={overflow}px")
            pg.screenshot(path="/tmp/tb34_feed_375.png")
            pg.set_viewport_size({"width": 1280, "height": 900})
            time.sleep(0.3)

            # --- Ideas tab ---
            pg.locator(".tab[data-tab='ideas']").click()
            pg.wait_for_selector(".card", timeout=8000)
            time.sleep(0.5)
            cards = pg.locator(".card")
            # agent cards before user ideas: first card has source chip agent
            first_chip = cards.first.locator(".source-chip")
            check("ideas: first card is agent-source",
                  first_chip.count() >= 1 and "agent" in first_chip.inner_text().lower(),
                  first_chip.inner_text() if first_chip.count() else "none")
            agent_count = pg.locator(".card--agent").count()
            check("ideas: 3 agent cards", agent_count == 3, f"agent={agent_count}")

            # Do on an agent card
            agent_card = pg.locator(".card--agent").first
            # find its title to verify accepted later
            title_txt = agent_card.locator(".card__title").inner_text()
            ws_state = pg.evaluate("() => state.ws ? state.ws.readyState : -1")
            agent_card.locator("button:has-text('Do')").first.click()
            # gh #69: Do now asks what will exist first; chat ("Just
            # talk") is the modal's default. The old expectation -
            # Do sends straight to chat with no modal - encoded the
            # pre-#69 button and blocked every later click here.
            pg.wait_for_selector(".modal__card", timeout=4000)
            pg.locator(".modal__card .btn--primary").click()
            deadline = time.time() + 8
            delivered = False
            seen = []
            chats = []
            while time.time() < deadline:
                time.sleep(0.5)
                chats = s.get(f"{BASE}/api/chats").json()
                seen = []
                hit = False
                for c in (chats if isinstance(chats, list) else [chats]):
                    evs = s.get(f"{BASE}/api/chats/{c['id']}/events").json()
                    rows_ev = evs if isinstance(evs, list) else \
                        evs.get("events", [])
                    texts = [str((e.get("payload") or {}).get("text", ""))[:40]
                             for e in rows_ev]
                    seen.append(f"chat{c['id']}({c.get('kind')}):{texts}")
                    if any(title_txt[:20] in t for t in texts):
                        hit = True
                if hit:
                    delivered = True
                    break
            check("ideas: Do sends text to chat", delivered,
                  f"ws={ws_state} " + " | ".join(seen))
            # state accepted via API
            ideas_now = s.get(f"{BASE}/api/ideas").json()
            acc = [i for i in ideas_now if i["title"] == title_txt and i.get("state") == "accepted"]
            check("ideas: Do flips state accepted", len(acc) >= 1)

            # Snooze -> snoozed section; unsnooze restores.
            # gh #69 ships optimistic removal: the card leaves the
            # working grid at once and the Snoozed section is built
            # at the next draw. The old expectation - a live
            # Unsnooze button with no redraw - encoded the pre-#69
            # full repaint.
            second_agent = pg.locator(".card--agent").first
            stitle = second_agent.locator(".card__title").inner_text()
            second_agent.locator("button:has-text('Snooze')").first.click()
            time.sleep(0.8)
            check("ideas: snooze removes the card in place",
                  pg.locator(
                      f".card--agent .card__title:has-text('{stitle}')")
                  .count() == 0, "")
            pg.reload(wait_until="networkidle")
            pg.locator(".tab[data-tab='ideas']").click()
            pg.wait_for_selector(".card, .section__title", timeout=8000)
            unsnooze_btns = pg.locator("button:has-text('Unsnooze')")
            check("ideas: snooze creates unsnooze control",
                  unsnooze_btns.count() >= 1,
                  f"unsnooze={unsnooze_btns.count()}")
            # state snoozed via API
            ideas_now2 = s.get(f"{BASE}/api/ideas").json()
            sn = [i for i in ideas_now2 if i["title"] == stitle and i.get("state") == "snoozed"]
            check("ideas: snooze state snoozed (api)", len(sn) >= 1)
            # unsnooze
            unsnooze_btns.first.click()
            time.sleep(0.8)
            ideas_now3 = s.get(f"{BASE}/api/ideas").json()
            op = [i for i in ideas_now3 if i["title"] == stitle and i.get("state") == "open"]
            check("ideas: unsnooze restores open (api)", len(op) >= 1)

            # Dismiss: Do and snooze above consumed exactly two agent
            # cards; the third seeded card must remain. The old
            # `if count > 0` guard ran zero checks once both cards
            # were gone - a silent free pass, never a failure.
            check("ideas: an agent card remains for dismiss",
                  pg.locator(".card--agent").count() >= 1,
                  f"cards={pg.locator('.card--agent').count()}")
            dcard = pg.locator(".card--agent").first
            dtitle = dcard.locator(".card__title").inner_text()
            dcard.locator("button:has-text('Dismiss')").first.click()
            time.sleep(0.8)
            ideas_now4 = s.get(f"{BASE}/api/ideas").json()
            gone = all(i["title"] != dtitle for i in ideas_now4)
            check("ideas: dismiss removes via API", gone)
            # DOM gone
            check("ideas: dismiss removes from DOM",
                  pg.locator(f".card__title:has-text('{dtitle}')").count() == 0)

            pg.screenshot(path="/tmp/tb34_ideas_1280.png")
            pg.set_viewport_size({"width": 375, "height": 800})
            time.sleep(0.4)
            overflow = pg.evaluate("document.scrollingElement.scrollWidth - window.innerWidth")
            check("ideas: no h-overflow at 375", int(overflow) <= 1, f"overflow={overflow}px")
            pg.screenshot(path="/tmp/tb34_ideas_375.png")
            pg.set_viewport_size({"width": 1280, "height": 900})
            time.sleep(0.3)

            # --- Goals tab ---
            pg.locator(".tab[data-tab='goals']").click()
            pg.wait_for_selector("button:has-text('Add')", timeout=8000)
            time.sleep(0.5)
            pg.locator("button:has-text('Add')").first.click()
            pg.wait_for_selector(".modal__card", timeout=5000)
            # fill title
            title_input = pg.locator(".modal__card input[placeholder='Title']")
            title_input.fill("goal one")
            sub_input = pg.locator(".modal__card input[placeholder='Subtitle']")
            if sub_input.count():
                sub_input.fill("sub one")
            pg.locator(".modal__card button:has-text('Save')").click()
            time.sleep(0.8)
            check("goals: created goal in DOM", pg.locator(".goal-row:has-text('goal one')").count() >= 1)
            goals_api = s.get(f"{BASE}/api/goals").json()
            check("goals: created goal in API", any(g.get("title") == "goal one" for g in goals_api))
            # edit title — via the row ⋯ menu Rename… (#34 affordance)
            row1 = pg.locator(".goal-row:has-text('goal one')")
            row1.locator(".goal__del").click()
            pg.locator(".menu button:has-text('Rename…')").click()
            pg.wait_for_selector(".modal__card", timeout=5000)
            ei = pg.locator(".modal__card input")
            ei.fill("goal one edited")
            pg.locator(".modal__card button:has-text('Save')").click()
            time.sleep(0.8)
            check("goals: edit persists DOM", pg.locator(".goal-row:has-text('goal one edited')").count() >= 1)
            goals_api2 = s.get(f"{BASE}/api/goals").json()
            check("goals: edit persists API", any(g.get("title") == "goal one edited" for g in goals_api2))
            # delete — inline two-step confirm inside the menu (gh #25)
            row2 = pg.locator(".goal-row:has-text('goal one edited')")
            row2.locator(".goal__del").click()
            pg.locator(".menu .danger").click()
            check("goals: first delete click confirms, not deletes",
                  pg.locator(".goal-row:has-text('goal one edited')").count() == 1
                  and "Confirm" in pg.locator(".menu .danger").inner_text())
            pg.locator(".menu .danger").click()
            time.sleep(0.8)
            check("goals: delete removes DOM", pg.locator(".goal-row:has-text('goal one edited')").count() == 0)
            goals_api3 = s.get(f"{BASE}/api/goals").json()
            check("goals: delete removes API", all(g.get("title") != "goal one edited" for g in goals_api3))

            # --- Settings proactive + crons ---
            pg.locator(".tab[data-tab='settings']").click() if False else None
            # navigate settings via nav? use tab? settings not in TABS? Actually TABS includes? TABS = chat,feed,ideas,goals,library,approvals. Settings via sidebar button.
            # open settings via avatar? Use sidebar button text Settings
            pg.locator(".sidebar__foot button:has-text('Settings')").first.click()
            pg.wait_for_selector("#set-proactive", timeout=8000)
            time.sleep(0.5)

            # gh #47 regression: a second draw dispatched while the
            # first /api/settings fetch is in flight must not append
            # beside it. Two nav() calls in ONE evaluate: JS cannot
            # resolve a fetch inside a synchronous task, so both
            # draws are in flight before either append -- without
            # draw()'s generation guard every settings id mounts
            # twice (caught by the #47 UI gate at 375px).
            pg.evaluate("() => { nav('settings'); nav('settings'); }")
            pg.wait_for_selector("#set-proactive", timeout=8000)
            time.sleep(0.5)
            n_pro = pg.locator("#set-proactive").count()
            n_cch = pg.locator("#set-crosschat").count()
            check("settings: double nav mounts each field once",
                  n_pro == 1 and n_cch == 1,
                  f"proactive={n_pro} crosschat={n_cch}")

            # proactive dial -> off persists
            pg.select_option("#set-proactive", "off")
            time.sleep(0.8)
            st = s.get(f"{BASE}/api/settings").json()
            check("proactive: dial off persists", st.get("proactive") == "off", str(st.get("proactive")))

            # invalid quiet hours
            # set an invalid start via JS
            pg.evaluate("() => { const e = document.querySelector('#set-qh-start'); e.value = '99:99'; e.dispatchEvent(new Event('change')); }")
            time.sleep(0.8)
            pg.locator(".settings-proactive .field__hint").count() > 0
            # check any hint with color danger text
            inline_err = pg.evaluate("() => { const els = document.querySelectorAll('.settings-proactive .field__hint'); return Array.from(els).some(e => e.getAttribute('style') && e.textContent.trim().length > 0); }")
            check("proactive: invalid quiet hours inline error", bool(inline_err), "err shown")
            st2 = s.get(f"{BASE}/api/settings").json()
            # stored unchanged: start still original (01:00) or whatever
            qh_stored = st2.get("quiet_hours")
            if isinstance(qh_stored, str):
                import json as _j
                qh_stored = _j.loads(qh_stored)
            check("proactive: stored value unchanged on invalid",
                  qh_stored.get("start") != "99:99", str(qh_stored))

            # Next-digest hint
            pg.locator(".settings-proactive .field__hint").first.inner_text() if pg.locator(".settings-proactive .field__hint").count() else ""
            # check at least one hint contains 'within 24 hours' or 'Next digest'
            all_hints = pg.locator(".settings-proactive .field__hint").all_inner_texts()
            check("proactive: next-digest hint present",
                  any("Next digest" in h or "within 24 hours" in h for h in all_hints),
                  str(all_hints))

            # gh #67: consent files as tabs + heartbeat row in Proactive
            pg.click(".memory-tabs button:has-text('PROACTIVE_PREFERENCES')")
            pg.wait_for_function(
                "() => document.querySelector('.memory__ta').value"
                ".includes('Never tell me about')", timeout=5000)
            check("gh67: consent file tab opens its template", True)
            hb_line = pg.evaluate(
                "() => { const e = document.querySelector"
                "('.settings-heartbeat__status'); return e ? e.textContent : ''; }")
            check("gh67: heartbeat row carries server cadence, zero-state",
                  "Heartbeat" in hb_line and "15 minutes" in hb_line
                  and "no checks yet" in hb_line, hb_line)
            pg.click(".settings-heartbeat button:has-text('Edit checks')")
            pg.wait_for_function(
                "() => document.querySelector('.memory__ta').value"
                ".includes('# HEARTBEAT')", timeout=5000)
            active = pg.evaluate(
                "() => document.querySelector('.memory-tabs button.is-active')"
                ".textContent")
            check("gh67: Edit checks opens HEARTBEAT.md in the editor",
                  active == "HEARTBEAT", active)

            # Cron create via dialog (in settings scheduled)
            if pg.locator("button:has-text('Add')").count():
                # find Add within settings scheduled: last Add maybe
                pg.locator("#cron-add").click()
                pg.wait_for_selector(".modal__card", timeout=5000)
                pg.locator(".modal__card input[placeholder='Prompt']").fill("cron prompt one")
                # modalForm uses the field label as placeholder
                # (web/app.js:141-142); the shipped cron field reads
                # 'Every (seconds, or HH:MM daily)'. The old
                # 'Cron expression' placeholder predates that label.
                pg.locator(
                    ".modal__card input[placeholder^='Every']").fill(
                    "999999")
                pg.locator(".modal__card button:has-text('Save')").click()
                time.sleep(0.8)
                check("cron: created in DOM", pg.locator(".cron-row:has-text('cron prompt one')").count() >= 1)
                crons_api = s.get(f"{BASE}/api/crons").json()
                check("cron: created in API", any(c.get("prompt") == "cron prompt one" for c in crons_api))
                # active toggle PUTs
                if pg.locator(".cron-row:has-text('cron prompt one') input[type='checkbox']").count():
                    cb = pg.locator(".cron-row:has-text('cron prompt one') input[type='checkbox']").first
                    before = cb.is_checked()
                    cb.click()
                    time.sleep(0.8)
                    crons_api2 = s.get(f"{BASE}/api/crons").json()
                    row = [c for c in crons_api2 if c.get("prompt") == "cron prompt one"]
                    if row:
                        check("cron: active toggle persists",
                              bool(row[0].get("active")) != before,
                              str(row[0].get("active")))
                # regression #34: paused state must survive reload — SQLite
                # ints arrive as 0/1; `x !== false` is always true in JS, so
                # an inactive cron used to render checked on every reload.
                crons_api3 = s.get(f"{BASE}/api/crons").json()
                row3 = [c for c in crons_api3 if c.get("prompt") == "cron prompt one"]
                if row3 and row3[0].get("active") == 0:
                    pg.reload(wait_until="networkidle")
                    pg.locator(".sidebar__foot button:has-text('Settings')").first.click()
                    pg.wait_for_selector("#set-proactive", timeout=8000)
                    cb2 = pg.locator(
                        ".cron-row:has-text('cron prompt one') input[type='checkbox']").first
                    check("cron: paused renders unchecked after reload",
                          not cb2.is_checked(), f"checked={cb2.is_checked()}")

            pg.screenshot(path="/tmp/tb34_settings_proactive_1280.png")
            pg.set_viewport_size({"width": 375, "height": 800})
            time.sleep(0.4)
            overflow = pg.evaluate("document.scrollingElement.scrollWidth - window.innerWidth")
            check("settings: no h-overflow at 375", int(overflow) <= 1, f"overflow={overflow}px")
            pg.screenshot(path="/tmp/tb34_settings_proactive_375.png")
            pg.set_viewport_size({"width": 1280, "height": 900})
            time.sleep(0.3)

            browser.close()
        # --- regression pins for #34 server semantics (red before fix) ---
        r_act = s.post(f"{BASE}/api/crons",
                       json={"prompt": "born paused", "cron": "999999",
                             "active": False})
        pid = r_act.json().get("id")
        rows_b = s.get(f"{BASE}/api/crons").json()
        born = [c for c in rows_b if c.get("id") == pid]
        check("cron: create with active=false persists",
              bool(born) and born[0].get("active") == 0, str(born)[:80])
        cid_due = store.cron_add(uid, "due-check", "1")
        store.cron_update(uid, cid_due, active=False)
        time.sleep(1.3)
        due_ids = [c["id"] for c in store.crons_due()]
        check("crons_due skips paused cron", cid_due not in due_ids,
              str(due_ids))
        store.cron_update(uid, cid_due, active=True)
        due_ids2 = [c["id"] for c in store.crons_due()]
        check("cron: re-enable does not fire missed backlog",
              cid_due not in due_ids2, str(due_ids2))
        cid_run = store.cron_add(uid, "run-now marker", "999999")
        rr = s.post(f"{BASE}/api/crons/{cid_run}/run", timeout=10)
        run_chat_id = (rr.json() or {}).get("chat_id") if rr.status_code == 200 else None
        # A failed request or a missing chat_id is its own failure, not a
        # prompt that never arrived, and there is no anchor fallback (#104 review).
        check("cron: run-now request returns its chat_id",
              rr.status_code == 200 and run_chat_id is not None,
              f"post={rr.status_code} body={rr.text[:120]}")
        chat_id = run_chat_id
        seen_prompt = False
        evs, q_rows = [], []
        # #38: run-now executes in the cron's internal channel (returned as
        # chat_id) rather than polluting the visible anchor chat.
        deadline = time.time() + 15 if chat_id is not None else 0
        while time.time() < deadline:
            evs = s.get(f"{BASE}/api/chats/{chat_id}/events", timeout=5).json()
            q_rows = s.get(f"{BASE}/api/chats/{chat_id}/queued", timeout=5).json()
            hit = lambda rows: any("run-now marker" in json.dumps(x)  # noqa: E731
                                   for x in rows)
            if hit(evs) or hit(q_rows):
                seen_prompt = True
                break
            time.sleep(0.5)
        if not seen_prompt:
            Path("/tmp/rn_evidence.json").write_text(json.dumps({
                "post_status": rr.status_code, "post_body": rr.text[:200],
                "paused": store.paused(uid), "chat_id": chat_id,
                "events": evs, "queue": q_rows}))
        check("cron: run-now reaches internal cron channel (#38)",
              seen_prompt and run_chat_id is not None
              and run_chat_id != store.assistant_chat(uid),
              f"post={rr.status_code} chat_id={run_chat_id}")

        # sibling suites not run here
    finally:
        stop_process(srv)
        if fake is not None:
            stop_process(fake)
        shutil.rmtree(tmp, ignore_errors=True)

    bad = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
