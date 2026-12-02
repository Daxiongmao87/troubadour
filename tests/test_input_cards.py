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
    captured_requests = []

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


def main():
    test_unit_replay_and_validation()
    test_http_and_ui()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
