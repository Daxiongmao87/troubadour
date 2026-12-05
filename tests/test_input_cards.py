"""Wave 3 (#35) verification suite:
- P0: Card specs survive replay (never blanked) and truncate cleanly to 4000 chars.
- P1: Interactive declarative components (form, input, textarea, select, choice,
  checkbox, button with closed send/open actions), templates with input fields,
  and POST /api/chats/{id}/card_action strict server-side re-validation,
  non-terminal card_action event, and model note delivery.
- P2: 1280px light & 375px dark Playwright UI verification including long-value
  submission, live settle-in-place, reload settlement, and follow-up agent reply.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["TROUBADOUR_SEARCH_URL"] = "http://127.0.0.1:9"
os.environ["TROUBADOUR_SEARCH"] = "ddgs"
os.environ["TROUBADOUR_ALLOWED_PRIVATE_LLM_HOSTS"] = "127.0.0.1,localhost"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import requests  # noqa: E402
from agentcore import cards, fold  # noqa: E402
from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from server.db import Store, TERMINAL_EVENT_TYPES  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


INTERACTIVE_SPEC = {
    "version": 1,
    "title": "Deployment Preferences",
    "size": "normal",
    "components": [
        {"type": "text", "text": "Choose your deployment settings below.", "style": "body"},
        {
            "type": "form",
            "id": "deploy_form",
            "submit_label": "Apply deployment",
            "message": "Submit deployment preferences",
            "children": [
                {"type": "input", "name": "env_name", "label": "Environment name",
                 "placeholder": "production", "required": True},
                {"type": "textarea", "name": "notes", "label": "Release notes", "rows": 3},
                {"type": "select", "name": "region", "label": "Region", "required": True,
                 "options": [
                     {"label": "US East", "value": "us-east"},
                     {"label": "EU West", "value": "eu-west"},
                 ]},
                {"type": "choice", "name": "tier", "label": "Tier", "required": True,
                 "options": [
                     {"label": "Standard", "value": "std"},
                     {"label": "High Availability", "value": "ha"},
                 ]},
                {"type": "choice", "name": "checks", "label": "Pre-flight checks", "multi": True,
                 "options": [
                     {"label": "Smoke tests", "value": "smoke"},
                     {"label": "Backup", "value": "backup"},
                 ]},
                {"type": "checkbox", "name": "confirm", "label": "Confirm rollout", "required": True},
                {"type": "button", "label": "Apply deployment", "style": "primary",
                 "action": {"type": "send", "form": "deploy_form", "message": "Deployment confirmed",
                            "context": {"source": "deploy-card"}}},
            ],
        },
        {"type": "button", "label": "Read rollout docs", "style": "secondary",
         "action": {"type": "open", "url": "https://example.com/rollout"}},
    ],
}


def test_unit_replay_and_validation():
    tmp = Path(tempfile.mkdtemp(prefix="tbcard35-"))
    store = Store(str(tmp / "c35.db"))
    uid = store.create_user("c35@example.test", "secret-12345")

    # P0: replay_args & fold._project keep real specs and bound huge ones
    small = cards.replay_args({"spec": INTERACTIVE_SPEC})
    check("P0 replay_args preserves full small/medium card spec",
          small.get("spec", {}).get("title") == "Deployment Preferences")

    huge_spec = {
        "version": 1,
        "title": "Huge Card",
        "components": [{"type": "text", "text": "x" * 3500}, {"type": "text", "text": "y" * 3500}],
    }
    bounded_args = cards.replay_args({"spec": huge_spec})
    check("P0 replay_args truncates oversized card cleanly within bound",
          bounded_args["spec"].get("truncated") is True
          and len(json.dumps(bounded_args)) <= cards.CARD_REPLAY_MAX + 200)

    fmt_huge = cards.format_card_for_replay({"spec": huge_spec})
    check("P0 format_card_for_replay truncates oversized stored card to CARD_REPLAY_MAX",
          len(fmt_huge) <= cards.CARD_REPLAY_MAX and "[card truncated]" in fmt_huge,
          f"len={len(fmt_huge)}")

    # Fold projects standalone card events into model history
    msgs, _ = fold._project([
        {"seq": 1, "type": "user_message", "payload": {"text": "Show options"}},
        {"seq": 2, "type": "card", "payload": {"spec": INTERACTIVE_SPEC}},
        {"seq": 3, "type": "user_message", "payload": {"text": "What options were shown?"}},
    ])
    check("P0 fold._project includes stored card spec in model history",
          any(m["role"] == "assistant" and "Deployment Preferences" in (m.get("content") or "")
              and "us-east" in (m.get("content") or "") for m in msgs))

    # P1: closed action validation (reject javascript: URLs and invalid actions)
    bad_js = {"version": 1, "components": [
        {"type": "button", "label": "Evil", "action": {"type": "open", "url": "javascript:alert(1)"}}
    ]}
    ok_js, err_js = cards.emit_card(uid, {"spec": bad_js}, store, lambda t, p: None)
    check("P1 rejects javascript: URL in button open action", not ok_js, err_js)

    bad_act = {"version": 1, "components": [
        {"type": "button", "label": "Bad", "action": {"type": "exec", "message": "rm -rf"}}
    ]}
    ok_act, err_act = cards.emit_card(uid, {"spec": bad_act}, store, lambda t, p: None)
    check("P1 rejects unknown button action type", not ok_act, err_act)

    # P2: template with interactive input fields
    tpl = {
        "version": 1,
        "title": "{{title}}",
        "components": [{
            "type": "form",
            "id": "ask_form",
            "submit_label": "{{btn}}",
            "children": [
                {"type": "input", "name": "answer", "label": "{{prompt}}", "required": True},
            ],
        }],
    }
    ok_s, _ = cards.save_template(uid, {"name": "quick_prompt", "spec": tpl}, store)
    emitted = []
    ok_e, msg_e = cards.emit_card(
        uid,
        {"template": "quick_prompt",
         "values": {"title": "Quick Question", "btn": "Send answer", "prompt": "Your preference"}},
        store,
        lambda t, p: emitted.append((t, p)),
    )
    check("P2 saved template with input fields renders and emits cleanly",
          ok_s and ok_e and len(emitted) == 1 and emitted[0][1]["spec"]["title"] == "Quick Question",
          msg_e)

    # Non-terminal event invariant
    check("P1 card_action is NOT in TERMINAL_EVENT_TYPES",
          "card_action" not in TERMINAL_EVENT_TYPES)


def test_http_and_ui():

    def seed(store, uid, chat):
        store.settings_put(uid, {"context_window": 32768})
        store.events_append(chat, "user_message", {"text": "Set up deployment"})
        store.events_append(chat, "card", {"spec": INTERACTIVE_SPEC, "source": "Deployer"})
        store.events_append(chat, "assistant_message", {"text": "Fill out the deployment card."})

    steps = [{"content": "Got your deployment preferences — proceeding with EU West HA."}]
    env = Env(seed=seed, steps=steps).start()
    try:
        cookie = env.new_cookie()
        sess = requests.Session()
        sess.cookies.set("tb_session", cookie)

        evs = sess.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
        card_ev = next(e for e in evs if e["type"] == "card")
        card_seq = card_ev["seq"]

        # Strict server-side validation checks BEFORE valid submit
        r_extra = sess.post(f"{env.base}/api/chats/{env.chat}/card_action", json={
            "card_seq": card_seq,
            "action_label": "Apply deployment",
            "form_id": "deploy_form",
            "values": {"env_name": "prod", "region": "us-east", "tier": "std",
                       "confirm": True, "injected_field": "sneaky"},
        }, timeout=10)
        check("P1 POST card_action rejects undeclared field with 400",
              r_extra.status_code == 400 and "undeclared" in r_extra.text.lower(), r_extra.text)

        r_badopt = sess.post(f"{env.base}/api/chats/{env.chat}/card_action", json={
            "card_seq": card_seq,
            "action_label": "Apply deployment",
            "form_id": "deploy_form",
            "values": {"env_name": "prod", "region": "mars-1", "tier": "std", "confirm": True},
        }, timeout=10)
        check("P1 POST card_action rejects invalid select option with 400",
              r_badopt.status_code == 400, r_badopt.text)

        r_big = sess.post(f"{env.base}/api/chats/{env.chat}/card_action", json={
            "card_seq": card_seq,
            "action_label": "Apply deployment",
            "form_id": "deploy_form",
            "values": {"env_name": "prod", "notes": "A" * 9000, "region": "us-east",
                       "tier": "std", "confirm": True},
        }, timeout=10)
        check("P1 POST card_action rejects oversized (>8KB) payload with 400",
              r_big.status_code == 400, r_big.text)

        # Playwright UI: 1280px light & 375px dark + long-value submission + reload persistence
        out = Path(os.environ.get("TB_SHOT_DIR") or tempfile.mkdtemp(prefix="tbwave3-"))
        out.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            br = pw.chromium.launch()

            # Mobile 375px dark screenshot before submission
            mctx = br.new_context(viewport={"width": 375, "height": 812}, service_workers="block")
            mctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            mpg = mctx.new_page()
            mpg.goto(env.base, wait_until="domcontentloaded")
            mpg.wait_for_selector(".chat-card .card__form", timeout=15000)
            mpg.evaluate("() => setTheme(true)")
            mpg.wait_for_timeout(120)
            ov_m = mpg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
            mpg.locator(".chat-card").scroll_into_view_if_needed()
            mpg.screenshot(path=str(out / "input-card-375-dark.png"))
            check("P2 375px dark interactive card renders with zero horizontal overflow", ov_m)
            mctx.close()

            # Desktop 1280px light: fill long values, submit, observe live settle + agent reply + reload
            dctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            dctx.add_cookies([{"name": "tb_session", "value": cookie, "url": env.base}])
            dpg = dctx.new_page()
            dpg.goto(env.base, wait_until="domcontentloaded")
            dpg.wait_for_selector(".chat-card .card__form", timeout=15000)
            dpg.locator(".chat-card").scroll_into_view_if_needed()
            dpg.screenshot(path=str(out / "input-card-1280-light.png"))

            long_notes = "Zero-downtime blue/green rollout with automated database snapshot verification. " * 4
            dpg.fill(".chat-card input[name='env_name']", "prod-eu-west-01")
            dpg.fill(".chat-card textarea[name='notes']", long_notes)
            dpg.select_option(".chat-card select[name='region']", "eu-west")
            dpg.locator(".chat-card input[type='radio'][value='ha']").check()
            dpg.locator(".chat-card input[type='checkbox'][value='smoke']").check()
            dpg.locator(".chat-card input[type='checkbox'][value='backup']").check()
            dpg.locator(".chat-card input[name='confirm']").check()
            dpg.locator(".chat-card button", has_text="Apply deployment").click()

            dpg.wait_for_selector(".chat-card.is-settled .card__settled", timeout=15000)
            dpg.wait_for_function(
                "() => document.body.innerText.includes('Got your deployment preferences')",
                timeout=15000,
            )
            ov_d = dpg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
            dpg.screenshot(path=str(out / "input-card-settled-1280-light.png"))
            check("P1/P2 submitting interactive card settles in place & triggers follow-up agent turn",
                  ov_d and dpg.locator(".chat-card.is-settled button").first.is_disabled())

            # Duplicate submit rejected with 409
            r_dup = sess.post(f"{env.base}/api/chats/{env.chat}/card_action", json={
                "card_seq": card_seq,
                "action_label": "Apply deployment",
                "form_id": "deploy_form",
                "values": {"env_name": "prod", "region": "eu-west", "tier": "ha", "confirm": True},
            }, timeout=10)
            check("P1 duplicate card_action on already-settled card rejected with 409",
                  r_dup.status_code == 409, str(r_dup.status_code))

            # Verify stored user_message carries structured note for the model
            evs_after = sess.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
            um = [e for e in evs_after if e["type"] == "user_message"][-1]
            note = (um.get("payload") or {}).get("note") or ""
            check("P1 follow-up user_message carries structured 'User chose' and 'Form values' note",
                  "User chose: Apply deployment" in note and '"region": "eu-west"' in note
                  and '"tier": "ha"' in note and '"source": "deploy-card"' in note,
                  note[:160])

            # Reload and verify card stays settled with persisted values
            dpg.reload(wait_until="domcontentloaded")
            dpg.wait_for_selector(".chat-card.is-settled .card__settled", timeout=15000)
            reloaded_env = dpg.input_value(".chat-card input[name='env_name']")
            reloaded_disabled = dpg.locator(".chat-card input[name='env_name']").is_disabled()
            check("P1/P2 reload preserves settled card state and submitted values",
                  reloaded_env == "prod-eu-west-01" and reloaded_disabled,
                  f"val={reloaded_env} disabled={reloaded_disabled}")

            br.close()
    finally:
        env.stop()


SECRET_VALUE = "daxiongmao87@gmail.com:abcd efgh ijkl mnop"
SECRET_SPEC = {
    "version": 1,
    "title": "Store your Gmail app password",
    "size": "normal",
    "components": [
        {
            "type": "form",
            "id": "secret_form",
            "submit_label": "Store secret",
            "message": "Secret stored",
            "children": [
                {"type": "secret_input", "name": "gmail_app",
                 "label": "Gmail app password",
                 "hint": "email:abcd efgh ijkl mnop",
                 "pattern_hint": "lowercase, spaces are part of the value",
                 "required": True},
                {"type": "input", "name": "note", "label": "Note for the agent"},
            ],
        },
    ],
}


def test_secret_input_http_and_ui():
    """#55: secret_input is vaulted by the browser and never enters events.

    UI submits the password through POST /api/vault, the card settles with
    ``stored `gmail_app` ``, the event log and server log hold zero copies of
    the literal, the follow-up model note names the secret only, reload
    shows the stored name with an empty password field, and an invalid
    vault name surfaces the server's own error inline without settling.
    """

    def seed(store, uid, chat):
        store.settings_put(uid, {"context_window": 32768})
        store.events_append(chat, "user_message", {"text": "Store my Gmail app password"})
        store.events_append(chat, "card", {"spec": SECRET_SPEC, "source": "Agent"})
        store.events_append(chat, "assistant_message", {"text": "Fill in the secret card."})

    steps = [{"content": "Stored — I'll use the Gmail secret when you ask."}]
    env = Env(seed=seed, steps=steps).start()
    try:
        sess = requests.Session()
        sess.cookies.set("tb_session", env.cookie)

        # #55 review (P2): validate_only preflights the submission
        # without persisting anything. Seed a working credential first
        # so a rejected preflight must leave the vault untouched; the
        # later UI submit then exercises the rotate (409 -> PUT) path.
        r_seed = sess.post(f"{env.base}/api/vault",
                           json={"name": "gmail_app", "value": "old-working-value"},
                           timeout=10)
        check("#55 setup: seed a working credential for the preflight test",
              r_seed.status_code == 201, str(r_seed.status_code))
        evs = sess.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
        card_ev = next(e for e in evs if e["type"] == "card")
        card_seq = card_ev["seq"]
        r_bad = sess.post(f"{env.base}/api/chats/{env.chat}/card_action", json={
            "card_seq": card_seq,
            "action_label": "Store secret",
            "form_id": "secret_form",
            "values": {"note": "x" * 2001},
            "validate_only": True,
        }, timeout=10)
        check("#55 validate_only rejects an over-long ordinary field with 400",
              r_bad.status_code == 400 and "exceeds maximum length" in r_bad.text,
              r_bad.text[:160])
        r_ok = sess.post(f"{env.base}/api/chats/{env.chat}/card_action", json={
            "card_seq": card_seq,
            "action_label": "Store secret",
            "form_id": "secret_form",
            "values": {"note": "for the gmail login"},
            "validate_only": True,
        }, timeout=10)
        check("#55 validate_only accepts a valid submission without settling it",
              r_ok.status_code == 200 and r_ok.json().get("validated") is True
              and r_ok.json().get("stored_secrets") == ["gmail_app"],
              r_ok.text[:160])
        evs_pre = sess.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
        names_pre = sess.get(f"{env.base}/api/vault", timeout=10).json()
        check("#55 validate_only persists no card_action event and touches no vault entry",
              not any(e["type"] == "card_action" for e in evs_pre)
              and any(n.get("name") == "gmail_app" for n in names_pre.get("names", [])),
              str(names_pre)[:120])

        out = Path(os.environ.get("TB_SHOT_DIR") or tempfile.mkdtemp(prefix="tbsecret55-"))
        out.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            br = pw.chromium.launch()

            # Mobile 375px dark: the secret card renders with zero overflow.
            mctx = br.new_context(viewport={"width": 375, "height": 812}, service_workers="block")
            mctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
            mpg = mctx.new_page()
            mpg.goto(env.base, wait_until="domcontentloaded")
            mpg.wait_for_selector(".chat-card input[type='password'][name='gmail_app']", timeout=15000)
            mpg.evaluate("() => setTheme(true)")
            mpg.wait_for_timeout(120)
            ov_m = mpg.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
            mpg.screenshot(path=str(out / "secret-card-375-dark.png"))
            check("#55 375px dark secret card renders with zero horizontal overflow", ov_m)
            mctx.close()

            dctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            dctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
            dpg = dctx.new_page()
            dpg.goto(env.base, wait_until="domcontentloaded")
            dpg.wait_for_selector(".chat-card input[type='password'][name='gmail_app']", timeout=15000)
            # #55 review: the `*` marker is schema-driven (emit normalizes
            # secret_input to required=true); the seeded spec carries it.
            lbl = dpg.locator(".chat-card .card__field-label", has_text="Gmail app password").first.inner_text()
            check("#55 secret field label carries the schema-driven required marker",
                  lbl.strip() == "Gmail app password *", repr(lbl))
            # #55 review: explicit label association for screen readers, and
            # the pattern hint is a dedicated field hint below the input,
            # smaller than the label (hint placeholder lives inside it).
            # Review-o-tron Mediums on #98: aria-labelledby overrides the
            # wrapping label, so the required-ness must be named explicitly
            # in the accessible name, and the hint must be reachable via
            # aria-describedby.
            a11y = dpg.evaluate("""() => {
              const inp = document.querySelector(".chat-card input[type='password'][name='gmail_app']");
              const ids = (inp && inp.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
              const labelledText = ids.map((id) => { const e = document.getElementById(id); return e ? e.textContent : ''; }).join(' ');
              const lbl = ids.length && document.getElementById(ids[0]);
              const hint = document.querySelector(".chat-card .card__field-hint");
              const hintId = inp && inp.getAttribute('aria-describedby');
              const hintEl = hintId && document.getElementById(hintId);
              const fs = (e) => e && parseFloat(getComputedStyle(e).fontSize);
              return { labelled: !!(lbl && lbl.textContent.includes('Gmail app password')),
                       requiredAnnounced: labelledText.includes('Gmail app password') && labelledText.includes('required'),
                       hintText: hint ? hint.textContent : null,
                       hintSmaller: !!(hint && lbl && fs(hint) < fs(lbl)),
                       hintDescribed: !!(hintEl && hintEl === hint) };
            }""")
            check("#55 secret input has an explicit aria-labelledby association with its label",
                  a11y["labelled"], str(a11y))
            check("#55 secret input announces required in its accessible name",
                  a11y["requiredAnnounced"], str(a11y))
            check("#55 pattern hint is a dedicated field hint, smaller than the label",
                  a11y["hintText"] == "lowercase, spaces are part of the value" and a11y["hintSmaller"],
                  str(a11y))
            check("#55 pattern hint is programmatically associated via aria-describedby",
                  a11y["hintDescribed"], str(a11y))
            dpg.fill(".chat-card input[name='gmail_app']", SECRET_VALUE)
            dpg.fill(".chat-card input[name='note']", "for the gmail login")
            dpg.locator(".chat-card button", has_text="Store secret").click()

            dpg.wait_for_selector(".chat-card.is-settled .card__settled", timeout=15000)
            dpg.wait_for_function(
                "() => document.body.innerText.includes(\"Stored — I'll use the Gmail secret\")",
                timeout=15000,
            )
            badge = dpg.locator(".chat-card .card__settled").inner_text()
            pw_value = dpg.input_value(".chat-card input[name='gmail_app']")
            pw_disabled = dpg.locator(".chat-card input[name='gmail_app']").is_disabled()
            stored_note = dpg.locator(".chat-card .card__stored-note").inner_text()
            check("#55 submitting a secret card settles with stored name, empty password field",
                  "stored `gmail_app`" in badge and "Stored `gmail_app`" in stored_note
                  and pw_value == "" and pw_disabled,
                  f"badge={badge!r} note={stored_note!r} val={pw_value!r}")

            # The vault holds the name; the event log holds zero copies of the value.
            vault_names = sess.get(f"{env.base}/api/vault", timeout=10).json()
            check("#55 vault lists the card-stored secret by name only",
                  any(n.get("name") == "gmail_app" for n in vault_names.get("names", [])),
                  str(vault_names)[:120])
            evs_after = sess.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
            blob = json.dumps(evs_after, ensure_ascii=False)
            check("#55 full scan of chat events finds zero copies of the submitted literal",
                  SECRET_VALUE not in blob)
            action = next(e for e in evs_after if e["type"] == "card_action")
            payload = action.get("payload") or {}
            check("#55 card_action event records stored name only, no value",
                  payload.get("stored_secrets") == ["gmail_app"]
                  and payload.get("values") == {"note": "for the gmail login"}
                  and SECRET_VALUE not in json.dumps(payload), str(payload)[:200])
            um = [e for e in evs_after if e["type"] == "user_message"][-1]
            note = (um.get("payload") or {}).get("note") or ""
            check("#55 follow-up model note names the secret and never the value",
                  "User stored secret 'gmail_app'" in note and SECRET_VALUE not in note,
                  note[:160])
            server_log = (env.tmp / "server.log").read_text(errors="replace")
            check("#55 server log holds no copy of the submitted literal",
                  SECRET_VALUE not in server_log)

            # Reload: the card stays settled, the password field stays empty.
            dpg.reload(wait_until="domcontentloaded")
            dpg.wait_for_selector(".chat-card.is-settled .card__settled", timeout=15000)
            check("#55 reload shows stored name with an empty password field",
                  "stored `gmail_app`" in dpg.locator(".chat-card .card__settled").inner_text()
                  and dpg.input_value(".chat-card input[name='gmail_app']") == ""
                  and dpg.locator(".chat-card input[name='gmail_app']").is_disabled())
            br.close()
    finally:
        env.stop()

    # Invalid vault name: the server's own error surfaces inline, nothing settles.
    bad_spec = json.loads(json.dumps(SECRET_SPEC))
    bad_spec["components"][0]["children"][0]["name"] = "Bad Name!"

    def seed_bad(store, uid, chat):
        store.settings_put(uid, {"context_window": 32768})
        store.events_append(chat, "user_message", {"text": "Store my Gmail app password"})
        store.events_append(chat, "card", {"spec": bad_spec, "source": "Agent"})
        store.events_append(chat, "assistant_message", {"text": "Fill in the secret card."})

    env_bad = Env(seed=seed_bad, steps=[]).start()
    try:
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env_bad.cookie, "url": env_bad.base}])
            pg = ctx.new_page()
            pg.goto(env_bad.base, wait_until="domcontentloaded")
            pg.wait_for_selector(".chat-card input[type='password'][name='Bad Name!']", timeout=15000)
            pg.fill(".chat-card input[name='Bad Name!']", SECRET_VALUE)
            pg.locator(".chat-card button", has_text="Store secret").click()
            pg.wait_for_selector(".chat-card .card__error", timeout=15000)
            err_text = pg.locator(".chat-card .card__error").inner_text()
            settled = pg.locator(".chat-card.is-settled").count()
            check("#55 invalid secret name surfaces the server error inline without settling",
                  "name must match [a-z0-9_-]{1,40}" in err_text and settled == 0, err_text[:160])
            br.close()
        sess = requests.Session()
        sess.cookies.set("tb_session", env_bad.cookie)
        evs_bad = sess.get(f"{env_bad.base}/api/chats/{env_bad.chat}/events", timeout=10).json()
        check("#55 rejected secret submission persists no card_action event",
              not any(e["type"] == "card_action" for e in evs_bad))
    finally:
        env_bad.stop()

    # Rotation: the name already exists, so the browser's POST 409s and the
    # card must rotate via PUT (matched on the error status, not the message
    # text) and settle instead of surfacing the duplicate error inline.
    env_rot = Env(seed=seed, steps=[]).start()
    try:
        sess = requests.Session()
        sess.cookies.set("tb_session", env_rot.cookie)
        r = sess.post(f"{env_rot.base}/api/vault",
                      json={"name": "gmail_app", "value": "old-value"}, timeout=10)
        assert r.status_code == 201, r.text
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env_rot.cookie, "url": env_rot.base}])
            pg = ctx.new_page()
            pg.goto(env_rot.base, wait_until="domcontentloaded")
            pg.wait_for_selector(".chat-card input[type='password'][name='gmail_app']", timeout=15000)
            pg.fill(".chat-card input[name='gmail_app']", SECRET_VALUE)
            pg.locator(".chat-card button", has_text="Store secret").click()
            pg.wait_for_selector(".chat-card.is-settled .card__settled", timeout=15000)
            check("#55 re-storing an existing name rotates via PUT and settles",
                  "stored `gmail_app`" in pg.locator(".chat-card .card__settled").inner_text())
            br.close()
    finally:
        env_rot.stop()

    # `__proto__` is a valid vault name; the browser must store it as data
    # (null-prototype dict), not lose it to Object.prototype's setter.
    proto_spec = json.loads(json.dumps(SECRET_SPEC))
    proto_spec["components"][0]["children"][0]["name"] = "__proto__"

    def seed_proto(store, uid, chat):
        store.settings_put(uid, {"context_window": 32768})
        store.events_append(chat, "user_message", {"text": "Store my Gmail app password"})
        store.events_append(chat, "card", {"spec": proto_spec, "source": "Agent"})
        store.events_append(chat, "assistant_message", {"text": "Fill in the secret card."})

    env_proto = Env(seed=seed_proto, steps=[]).start()
    try:
        sess = requests.Session()
        sess.cookies.set("tb_session", env_proto.cookie)
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env_proto.cookie, "url": env_proto.base}])
            pg = ctx.new_page()
            pg.goto(env_proto.base, wait_until="domcontentloaded")
            pg.wait_for_selector(".chat-card input[type='password'][name='__proto__']", timeout=15000)
            pg.fill(".chat-card input[name='__proto__']", SECRET_VALUE)
            pg.locator(".chat-card button", has_text="Store secret").click()
            pg.wait_for_selector(".chat-card.is-settled .card__settled", timeout=15000)
            names = sess.get(f"{env_proto.base}/api/vault", timeout=10).json()
            check("#55 a secret named __proto__ is vaulted as data and the card settles",
                  any(n.get("name") == "__proto__" for n in names.get("names", []))
                  and "stored `__proto__`" in pg.locator(".chat-card .card__settled").inner_text(),
                  str(names)[:120])
            br.close()
    finally:
        env_proto.stop()


DUP_LABEL_SPEC_A = {
    "version": 1,
    "title": "Store your Gmail app password",
    "size": "normal",
    "components": [
        {"type": "form", "id": "secret_form_a", "submit_label": "Store secret",
         "message": "Secret stored",
         "children": [
             {"type": "secret_input", "name": "gmail_app", "label": "Gmail app password",
              "hint": "email:abcd efgh ijkl mnop", "required": True},
             {"type": "input", "name": "note", "label": "Note for the agent"},
         ]},
    ],
}
DUP_LABEL_SPEC_B = {
    "version": 1,
    "title": "Rotate your Gmail app password",
    "size": "normal",
    "components": [
        {"type": "form", "id": "secret_form_b", "submit_label": "Store secret",
         "message": "Secret stored",
         "children": [
             {"type": "secret_input", "name": "gmail_app",
              "label": "Gmail app password (rotation)",
              "hint": "email:abcd efgh ijkl mnop", "required": True},
             {"type": "input", "name": "note", "label": "Note for the agent"},
         ]},
    ],
}


def test_secret_input_duplicate_label_ids():
    """#55 review (P2): two cards asking for the same secret name get
    distinct label ids, and a rejected submission writes no secret.

    The later input's aria-labelledby must resolve to its own card's
    label, not the first card's; and a card whose ordinary field fails
    validation must show the error without settling and without the
    fresh secret name appearing in the vault.
    """

    def seed(store, uid, chat):
        store.settings_put(uid, {"context_window": 32768})
        store.events_append(chat, "user_message", {"text": "Store my Gmail app password, twice"})
        store.events_append(chat, "card", {"spec": DUP_LABEL_SPEC_A, "source": "Agent"})
        store.events_append(chat, "card", {"spec": DUP_LABEL_SPEC_B, "source": "Agent"})
        store.events_append(chat, "assistant_message", {"text": "Fill in the secret cards."})

    env = Env(seed=seed, steps=[]).start()
    try:
        sess = requests.Session()
        sess.cookies.set("tb_session", env.cookie)
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 820}, service_workers="block")
            ctx.add_cookies([{"name": "tb_session", "value": env.cookie, "url": env.base}])
            pg = ctx.new_page()
            pg.goto(env.base, wait_until="domcontentloaded")
            pg.wait_for_function(
                "() => document.querySelectorAll(\".chat-card input[type='password'][name='gmail_app']\").length === 2",
                timeout=15000)
            ids = pg.evaluate("""() => {
              const inps = [...document.querySelectorAll(".chat-card input[type='password'][name='gmail_app']")];
              return inps.map(inp => {
                // aria-labelledby may name the label plus a visually-hidden
                // "required" span; the label itself is always the first id.
                const id = (inp.getAttribute('aria-labelledby') || '').split(/\\s+/)[0];
                const lbl = id && document.getElementById(id);
                return { id, label: lbl ? lbl.textContent : null };
              });
            }""")
            check("#55 two cards asking for the same secret get distinct label ids",
                  len(ids) == 2 and len({i["id"] for i in ids}) == 2, str(ids))
            check("#55 each secret input's aria-labelledby resolves to its own card's label",
                  bool(ids[0]["label"]) and "Gmail app password" in ids[0]["label"]
                  and "(rotation)" not in ids[0]["label"]
                  and bool(ids[1]["label"]) and "(rotation)" in ids[1]["label"], str(ids))
            # Rejected submission: an over-long ordinary field on the
            # second card must fail before any vault write.
            second = pg.locator(".chat-card").nth(1)
            second.locator("input[name='gmail_app']").fill("new-value-should-not-land")
            second.locator("input[name='note']").fill("x" * 2001)
            second.locator("button", has_text="Store secret").click()
            second.locator(".card__error").wait_for(state="visible", timeout=15000)
            err_text = second.locator(".card__error").inner_text()
            settled = second.locator(".card__settled").count()
            names = sess.get(f"{env.base}/api/vault", timeout=10).json()
            evs = sess.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
            check("#55 rejected secret submission shows the validation error without settling",
                  "exceeds maximum length" in err_text and settled == 0, err_text[:160])
            check("#55 rejected secret submission writes no secret to the vault and persists no card_action",
                  not any(n.get("name") == "gmail_app" for n in names.get("names", []))
                  and not any(e["type"] == "card_action" for e in evs))
            br.close()
    finally:
        env.stop()


def main():
    test_unit_replay_and_validation()
    test_http_and_ui()
    test_secret_input_http_and_ui()
    test_secret_input_duplicate_label_ids()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
