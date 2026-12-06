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
import threading
import time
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

    # #116 review: submission_token (like validate_only and
    # action_label) travels as an extra top-level key on the
    # card_action body, not as a declared card field — validation
    # must ignore unknown top-level keys instead of rejecting the
    # submission for undeclared fields.
    try:
        _dt, _mn, clean_x, _lbl, _form, stored_x = cards.validate_card_action(
            INTERACTIVE_SPEC,
            {"card_seq": 1, "action_label": "Apply deployment",
             "form_id": "deploy_form",
             "values": {"env_name": "prod", "region": "us-east", "tier": "std",
                        "confirm": True},
             "validate_only": True, "submission_token": "tok",
             "bogus_extra_key": 1})
        check("#116 validate_card_action ignores unknown top-level keys (submission_token)",
              clean_x.get("env_name") == "prod" and stored_x == [],
              str(clean_x))
    except cards.CardError as exc:
        check("#116 validate_card_action ignores unknown top-level keys (submission_token)",
              False, str(exc))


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
    # #101: the direct preflight assertions run in their own env. A
    # preflight now claims the card's single-flight reservation, so
    # preflighting the UI card here would make the UI submit's own
    # preflight fail 409 ("already being submitted") — the double
    # preflight is exactly what #101 forbids.
    env_pre = Env(seed=seed, steps=[]).start()
    try:
        sess_pre = requests.Session()
        sess_pre.cookies.set("tb_session", env_pre.cookie)

        # #55 review (P2): validate_only preflights the submission
        # without persisting anything. Seed a working credential first
        # so a rejected preflight must leave the vault untouched.
        r_seed = sess_pre.post(f"{env_pre.base}/api/vault",
                           json={"name": "gmail_app", "value": "old-working-value"},
                           timeout=10)
        check("#55 setup: seed a working credential for the preflight test",
              r_seed.status_code == 201, str(r_seed.status_code))
        evs = sess_pre.get(f"{env_pre.base}/api/chats/{env_pre.chat}/events", timeout=10).json()
        card_ev = next(e for e in evs if e["type"] == "card")
        card_seq = card_ev["seq"]
        r_bad = sess_pre.post(f"{env_pre.base}/api/chats/{env_pre.chat}/card_action", json={
            "card_seq": card_seq,
            "action_label": "Store secret",
            "form_id": "secret_form",
            "values": {"note": "x" * 2001},
            "validate_only": True,
        }, timeout=10)
        check("#55 validate_only rejects an over-long ordinary field with 400",
              r_bad.status_code == 400 and "exceeds maximum length" in r_bad.text,
              r_bad.text[:160])
        r_ok = sess_pre.post(f"{env_pre.base}/api/chats/{env_pre.chat}/card_action", json={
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
        check("#101 validate_only returns a submission token for the final call",
              isinstance(r_ok.json().get("submission_token"), str)
              and len(r_ok.json()["submission_token"]) >= 20,
              str(r_ok.json().get("submission_token"))[:40])
        evs_pre = sess_pre.get(f"{env_pre.base}/api/chats/{env_pre.chat}/events", timeout=10).json()
        names_pre = sess_pre.get(f"{env_pre.base}/api/vault", timeout=10).json()
        check("#55 validate_only persists no card_action event and touches no vault entry",
              not any(e["type"] == "card_action" for e in evs_pre)
              and any(n.get("name") == "gmail_app" for n in names_pre.get("names", [])),
              str(names_pre)[:120])
    finally:
        env_pre.stop()

    env = Env(seed=seed, steps=steps).start()
    try:
        sess = requests.Session()
        sess.cookies.set("tb_session", env.cookie)
        # Seed the working credential here too, so the UI submit below
        # exercises the rotate (POST 409 -> PUT) path as before.
        r_seed = sess.post(f"{env.base}/api/vault",
                           json={"name": "gmail_app", "value": "old-working-value"},
                           timeout=10)
        assert r_seed.status_code == 201, r_seed.text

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


def test_secret_input_single_flight_race():
    """#101: a second concurrent submission cannot rotate the vault.

    Two tabs submit the same secret card at once. The loser's
    preflight must fail 409 while the winner holds the reservation,
    so the loser never reaches its vault PUT; the winner settles,
    the vault holds the winner's value, and exactly one card_action
    event exists. A final call with no (or a bogus) token is also
    rejected while the card is unsettled, so skipping the preflight
    cannot vault-then-409. The reservation TTL and the conditional
    settle are pinned at the store level (expiry/reclaim, concurrent
    appends with one winner) and over HTTP (two simultaneous final
    calls on a plain card settle exactly once).
    """

    def seed(store, uid, chat):
        store.settings_put(uid, {"context_window": 32768})
        store.events_append(chat, "user_message", {"text": "Store my Gmail app password"})
        store.events_append(chat, "card", {"spec": SECRET_SPEC, "source": "Agent"})
        store.events_append(chat, "assistant_message", {"text": "Fill in the secret card."})

    env = Env(seed=seed, steps=[]).start()
    try:
        # Two tabs, one user: separate sessions, same cookie.
        tab_a = requests.Session()
        tab_a.cookies.set("tb_session", env.cookie)
        tab_b = requests.Session()
        tab_b.cookies.set("tb_session", env.cookie)
        evs = tab_a.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
        card_seq = next(e for e in evs if e["type"] == "card")["seq"]
        preflight = {"card_seq": card_seq, "action_label": "Store secret",
                     "form_id": "secret_form",
                     "values": {"note": "for the gmail login"},
                     "validate_only": True}
        final = {"card_seq": card_seq, "action_label": "Store secret",
                 "form_id": "secret_form",
                 "values": {"note": "for the gmail login"}}
        r_seed = tab_a.post(f"{env.base}/api/vault",
                            json={"name": "gmail_app", "value": "old-working-value"},
                            timeout=10)
        assert r_seed.status_code == 201, r_seed.text

        # Winner preflights first and holds the reservation.
        r_a_pre = tab_a.post(f"{env.base}/api/chats/{env.chat}/card_action",
                             json=preflight, timeout=10)
        token_a = r_a_pre.json().get("submission_token") if r_a_pre.ok else None
        check("#101 winner's preflight succeeds and returns a token",
              r_a_pre.status_code == 200 and isinstance(token_a, str)
              and len(token_a) >= 20, r_a_pre.text[:160])
        # Loser preflights while the reservation is live: 409, before
        # any vault write — the race the issue reports.
        r_b_pre = tab_b.post(f"{env.base}/api/chats/{env.chat}/card_action",
                             json=preflight, timeout=10)
        check("#101 loser's concurrent preflight fails 409 while the reservation is live",
              r_b_pre.status_code == 409 and "already being submitted" in r_b_pre.text,
              r_b_pre.text[:160])
        # The loser cannot vault-then-409 by skipping the preflight:
        # a final call with no token (or a bogus one) is rejected
        # while the card is still unsettled.
        r_b_no_token = tab_b.post(f"{env.base}/api/chats/{env.chat}/card_action",
                                  json=final, timeout=10)
        check("#101 final call with no submission token is rejected with 409",
              r_b_no_token.status_code == 409
              and "already in progress" in r_b_no_token.text,
              r_b_no_token.text[:160])
        r_b_bogus = tab_b.post(f"{env.base}/api/chats/{env.chat}/card_action",
                               json=dict(final, submission_token="bogus-token"),
                               timeout=10)
        check("#101 final call with a bogus submission token is rejected with 409",
              r_b_bogus.status_code == 409
              and "already in progress" in r_b_bogus.text,
              r_b_bogus.text[:160])
        # The winner rotates the vault and settles with its token.
        r_put = tab_a.post(f"{env.base}/api/vault",
                           json={"name": "gmail_app", "value": "winner-value"},
                           timeout=10)
        if r_put.status_code == 409:
            r_put = tab_a.put(f"{env.base}/api/vault/gmail_app",
                              json={"value": "winner-value"}, timeout=10)
        check("#101 winner's vault write lands", r_put.status_code in (200, 201),
              str(r_put.status_code))
        r_a_final = tab_a.post(f"{env.base}/api/chats/{env.chat}/card_action",
                               json=dict(final, submission_token=token_a),
                               timeout=10)
        check("#101 winner's final call with its token settles the card",
              r_a_final.status_code == 200, r_a_final.text[:160])
        evs_after = tab_a.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
        actions = [e for e in evs_after
                   if e["type"] == "card_action"
                   and (e.get("payload") or {}).get("card_seq") == card_seq]
        check("#101 exactly one card_action event is persisted for the raced card",
              len(actions) == 1, f"count={len(actions)}")
        # The vault still holds the winner's value: the loser never PUT.
        val = tab_a.get(f"{env.base}/api/vault", timeout=10).json()
        check("#101 vault still lists the name after the race",
              any(n.get("name") == "gmail_app" for n in val.get("names", [])),
              str(val)[:120])
        # A retry after settlement is still the plain 409, not a
        # reservation error.
        r_retry = tab_b.post(f"{env.base}/api/chats/{env.chat}/card_action",
                             json=preflight, timeout=10)
        check("#101 preflight after settlement fails with the settled 409",
              r_retry.status_code == 409 and "already been submitted" in r_retry.text,
              r_retry.text[:160])
    finally:
        env.stop()

    # Store level: reservation expiry/reclaim and the conditional settle.
    tmp = Path(tempfile.mkdtemp(prefix="tbcard101-"))
    store = Store(str(tmp / "c101.db"))
    uid = store.create_user("c101@example.test", "secret-12345")
    chat = store.assistant_chat(uid)
    claimed = store.card_reservation_claim(chat, 7, "hash-a", now=1000.0)
    second = store.card_reservation_claim(chat, 7, "hash-b", now=1000.0)
    check("#101 reservation claim wins once; a live reservation refuses a second claim",
          claimed is True and second is False, f"{claimed} {second}")
    check("#101 reservation check accepts the holder's token and rejects another",
          store.card_reservation_check(chat, 7, "hash-a", now=1000.0)
          and not store.card_reservation_check(chat, 7, "hash-b", now=1000.0))
    check("#101 reservation is dead after its TTL",
          not store.card_reservation_check(chat, 7, "hash-a", now=1061.0))
    reclaimed = store.card_reservation_claim(chat, 7, "hash-b", now=1061.0)
    check("#101 an expired reservation can be reclaimed",
          reclaimed is True
          and store.card_reservation_check(chat, 7, "hash-b", now=1061.0))
    store.card_reservation_release(chat, 7)
    check("#101 release frees the reservation at once",
          not store.card_reservation_check(chat, 7, "hash-b", now=1061.0))

    # Two threads claiming the same card at once: one winner.
    barrier0 = threading.Barrier(2)
    claims = []

    def _claim_once(tag):
        barrier0.wait(timeout=10)
        claims.append(store.card_reservation_claim(chat, 8, tag, now=2000.0))

    threads = [threading.Thread(target=_claim_once, args=(f"hash-{i}",))
               for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    check("#101 concurrent reservation claims grant exactly one holder",
          sorted(claims) == [False, True], f"claims={sorted(claims)}")

    # Two threads appending the same card_action at once: one winner.
    barrier = threading.Barrier(2)
    results = []

    def _append_once():
        barrier.wait(timeout=10)
        results.append(store.card_action_append_once(
            chat, 9, {"card_seq": 9, "label": "Race", "values": {}}))

    threads = [threading.Thread(target=_append_once) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    winners = [r for r in results if r is not None]
    stored_actions = [e for e in store.events_after(chat, 0)
                      if e["type"] == "card_action"
                      and (e.get("payload") or {}).get("card_seq") == 9]
    check("#101 concurrent conditional settles persist exactly one card_action event",
          len(winners) == 1 and len(stored_actions) == 1,
          f"winners={len(winners)} stored={len(stored_actions)}")

    # HTTP level: two simultaneous final calls on a plain (secret-less)
    # card settle exactly once — the conditional settle, not the read check.
    def seed_plain(store, uid, chat):
        store.settings_put(uid, {"context_window": 32768})
        store.events_append(chat, "user_message", {"text": "Set up deployment"})
        store.events_append(chat, "card", {"spec": INTERACTIVE_SPEC, "source": "Deployer"})
        store.events_append(chat, "assistant_message", {"text": "Fill out the deployment card."})

    env_plain = Env(seed=seed_plain, steps=[]).start()
    try:
        evs = requests.get(f"{env_plain.base}/api/chats/{env_plain.chat}/events",
                           cookies={"tb_session": env_plain.cookie},
                           timeout=10).json()
        card_seq = next(e for e in evs if e["type"] == "card")["seq"]
        body = {"card_seq": card_seq, "action_label": "Apply deployment",
                "form_id": "deploy_form",
                "values": {"env_name": "prod", "region": "us-east", "tier": "std",
                           "confirm": True}}
        barrier2 = threading.Barrier(2)
        statuses = []

        def _final():
            sess = requests.Session()
            sess.cookies.set("tb_session", env_plain.cookie)
            barrier2.wait(timeout=10)
            r = sess.post(f"{env_plain.base}/api/chats/{env_plain.chat}/card_action",
                          json=body, timeout=10)
            statuses.append(r.status_code)

        threads = [threading.Thread(target=_final) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        evs2 = requests.get(f"{env_plain.base}/api/chats/{env_plain.chat}/events",
                            cookies={"tb_session": env_plain.cookie},
                            timeout=10).json()
        n_actions = len([e for e in evs2
                         if e["type"] == "card_action"
                         and (e.get("payload") or {}).get("card_seq") == card_seq])
        check("#101 two simultaneous final calls settle a plain card exactly once",
              sorted(statuses) == [200, 409] and n_actions == 1,
              f"statuses={sorted(statuses)} actions={n_actions}")
    finally:
        env_plain.stop()


def test_secret_input_reservation_expiry():
    """#116 review: HTTP-level reservation expiry.

    Preflight succeeds -> the reservation expires -> the final call
    with the now-stale token gets 409 "expired or already in
    progress" and settles nothing. A fresh preflight then succeeds
    at once (the expired row is reclaimed by the claim) and the
    retry settles with its new token. The store-level TTL is pinned
    in test_secret_input_single_flight_race; this pins the
    user-facing consequence over HTTP.
    """

    def seed(store, uid, chat):
        store.settings_put(uid, {"context_window": 32768})
        store.events_append(chat, "user_message", {"text": "Store my Gmail app password"})
        store.events_append(chat, "card", {"spec": SECRET_SPEC, "source": "Agent"})
        store.events_append(chat, "assistant_message", {"text": "Fill in the secret card."})

    env = Env(seed=seed, steps=[]).start()
    try:
        sess = requests.Session()
        sess.cookies.set("tb_session", env.cookie)
        evs = sess.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
        card_seq = next(e for e in evs if e["type"] == "card")["seq"]
        preflight = {"card_seq": card_seq, "action_label": "Store secret",
                     "form_id": "secret_form",
                     "values": {"note": "for the gmail login"},
                     "validate_only": True}
        final = {"card_seq": card_seq, "action_label": "Store secret",
                 "form_id": "secret_form",
                 "values": {"note": "for the gmail login"}}
        r_seed = sess.post(f"{env.base}/api/vault",
                           json={"name": "gmail_app", "value": "old-working-value"},
                           timeout=10)
        assert r_seed.status_code == 201, r_seed.text
        r_pre = sess.post(f"{env.base}/api/chats/{env.chat}/card_action",
                          json=preflight, timeout=10)
        token = r_pre.json().get("submission_token") if r_pre.ok else None
        check("#116 preflight succeeds and returns a token",
              r_pre.status_code == 200 and isinstance(token, str)
              and len(token) >= 20, r_pre.text[:160])
        # Force expiry: move the reservation's expiry into the past
        # through the test store (same SQLite file the server reads).
        # No new reservation is claimed, so the stale token is the
        # only reason the final call can fail.
        env.store._conn.execute(
            "UPDATE card_reservations SET expires_at = ? "
            "WHERE chat_id = ? AND card_seq = ?",
            (time.time() - 1, env.chat, card_seq))
        env.store._conn.commit()
        r_stale = sess.post(f"{env.base}/api/chats/{env.chat}/card_action",
                            json=dict(final, submission_token=token),
                            timeout=10)
        check("#116 final call with a token from an expired reservation fails 409",
              r_stale.status_code == 409 and "already in progress" in r_stale.text,
              r_stale.text[:160])
        evs_mid = sess.get(f"{env.base}/api/chats/{env.chat}/events", timeout=10).json()
        check("#116 expired-token final call settles nothing",
              not any(e["type"] == "card_action" for e in evs_mid))
        # Retry: the expired row is reclaimed, so a fresh preflight
        # succeeds at once and the retry settles with its new token.
        r_pre2 = sess.post(f"{env.base}/api/chats/{env.chat}/card_action",
                           json=preflight, timeout=10)
        token2 = r_pre2.json().get("submission_token") if r_pre2.ok else None
        check("#116 preflight after expiry succeeds at once",
              r_pre2.status_code == 200 and isinstance(token2, str)
              and token2 != token, r_pre2.text[:160])
        r_put = sess.put(f"{env.base}/api/vault/gmail_app",
                         json={"value": "new-value"}, timeout=10)
        check("#116 retry vault write lands", r_put.status_code == 200,
              str(r_put.status_code))
        r_final2 = sess.post(f"{env.base}/api/chats/{env.chat}/card_action",
                             json=dict(final, submission_token=token2),
                             timeout=10)
        check("#116 retry final call with the fresh token settles the card",
              r_final2.status_code == 200, r_final2.text[:160])
    finally:
        env.stop()


def main():
    test_unit_replay_and_validation()
    test_http_and_ui()
    test_secret_input_http_and_ui()
    test_secret_input_duplicate_label_ids()
    test_secret_input_single_flight_race()
    test_secret_input_reservation_expiry()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
