"""Secret-input single-flight reservation tests (#55 review, #101, #116).

Split out of tests/test_input_cards.py so no tracked file exceeds the
1000-line limit (CONTRIBUTING.md). Holds the duplicate-label-ids check
and the single-flight / reservation-expiry checks, with the card specs
they seed.
"""
from __future__ import annotations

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
from journey_kit import Env  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from server.db import Store  # noqa: E402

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
    test_secret_input_duplicate_label_ids()
    test_secret_input_single_flight_race()
    test_secret_input_reservation_expiry()
    failed = sum(1 for _, ok in RESULTS if not ok)
    print(f"TOTAL {len(RESULTS)} FAIL {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
