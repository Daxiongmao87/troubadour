"""GitHub #55: agent-requested secret capture that never enters the event log.

A ``secret_input`` card component is POSTed by the browser straight to
``/api/vault``; the ``card_action`` that settles the card carries no value,
the persisted ``card_action`` event records the secret name and outcome
only, and the model's follow-up turn learns the name, never the value.

Unit coverage (fast suite, no browser): schema + validation, the fail-closed
``validate_card_action`` path, a full scan of the chat's events for the
submitted literal, the replayed model messages, and ``secret.exec``
consuming what the card stored from a real vault file.
"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import cards, fold, tools
from server import config
from server.db import Store
from server.engine import Engine
from server.vault import Vault

VALUE = "daxiongmao87@gmail.com:abcd efgh ijkl mnop"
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
                 "pattern_hint": "lowercase, spaces are part of the value"},
                {"type": "input", "name": "note", "label": "Note for the agent"},
            ],
        },
    ],
}


class Fixture:
    """No physical sandbox or live viewers are needed."""

    def ensure(self, user_id):
        return {}

    def get_takeover(self, user_id):
        return False

    def count(self, chat_id):
        return 1

    def publish(self, chat_id, event):
        pass


class RecordingSandbox:
    """Records what secret.exec hands to the sandbox command."""

    def __init__(self):
        self.runs = []

    def run(self, user_id, cmd, stdin=None, secrets=None):
        self.runs.append({"user_id": user_id, "cmd": cmd,
                          "stdin": stdin, "secrets": secrets})
        return {"rc": 0, "out": "stored ok\n", "err": ""}


def check(root):
    config.SANDBOX_ROOT = root / "sand"
    store = Store(root / "db")
    uid = store.create_user("secret55@example.test", "test-password")
    store.settings_put(uid, {"base_url": "https://fake.example.test", "model": "fixture"})
    chat = store.assistant_chat(uid)
    engine = Engine(store, Fixture(), Fixture())
    vault = Vault(str(root / "vault.json"))

    # Schema: secret_input is a real component; a value on it is rejected
    # outright (additionalProperties false) so no value can ride the spec.
    emitted = []
    ok, msg = cards.emit_card(uid, {"spec": SECRET_SPEC}, store,
                              lambda t, p: emitted.append((t, p)))
    assert ok, msg
    assert emitted[0][1]["spec"]["components"][0]["children"][0]["type"] == "secret_input"
    print("PASS secret_input card emits; spec carries name/label/hints, no value field")
    # #55 review: the `*` marker is schema-driven, so emit normalizes a
    # secret_input to required=true (an empty secret can never be vaulted).
    assert emitted[0][1]["spec"]["components"][0]["children"][0].get("required") is True
    print("PASS emitted secret_input spec carries required=true even when omitted")
    not_required = json.loads(json.dumps(SECRET_SPEC))
    not_required["components"][0]["children"][0]["required"] = False
    emitted2 = []
    ok2, msg2 = cards.emit_card(uid, {"spec": not_required}, store,
                                lambda t, p: emitted2.append((t, p)))
    assert ok2, msg2
    assert emitted2[0][1]["spec"]["components"][0]["children"][0].get("required") is True
    print("PASS an explicit required=false on secret_input is normalized to true at emit")
    assert "secret_input" in cards.SCHEMA["function"]["description"]
    print("PASS card.emit tool description advertises secret_input to the model")

    bad = json.loads(json.dumps(SECRET_SPEC))
    bad["components"][0]["children"][0]["value"] = VALUE
    ok_bad, err_bad = cards.emit_card(uid, {"spec": bad}, store, lambda t, p: None)
    assert not ok_bad and "value" in err_bad, err_bad
    print("PASS a secret_input spec carrying a value is rejected at emit time")

    spec = emitted[0][1]["spec"]
    body = {"card_seq": 1, "action_label": "Store secret",
            "form_id": "secret_form",
            "values": {"note": "for the gmail login"}}

    # Fail closed: a value smuggled into card_action is rejected, and the
    # card is not settled by the attempt.
    smuggled = json.loads(json.dumps(body))
    smuggled["values"]["gmail_app"] = VALUE
    try:
        cards.validate_card_action(spec, smuggled)
    except cards.CardError as exc:
        assert "vault" in str(exc), str(exc)
    else:
        raise AssertionError("secret value in card_action was accepted")
    print("PASS validate_card_action rejects a secret value in the card_action body")

    # The browser step: value goes to the vault directly, never to the card.
    vault.add(uid, "gmail_app", VALUE)
    assert vault.get_value(uid, "gmail_app") == VALUE
    assert json.loads(Path(root / "vault.json").read_text())[str(uid)]["gmail_app"]["value"] == VALUE
    print("PASS browser-side vault write lands in a real vault file under the account")

    display, note, clean, label, scope, stored = cards.validate_card_action(spec, body)
    assert stored == ["gmail_app"], stored
    assert "gmail_app" not in clean and VALUE not in json.dumps(clean)
    assert "User stored secret 'gmail_app'" in note, note
    assert VALUE not in note
    assert "for the gmail login" in note  # the ordinary field still flows
    assert label == "Store secret" and scope == "secret_form"
    print("PASS validate_card_action records the stored name only; model note names it, never the value")

    # Persist exactly what the route persists, then scan the whole chat.
    engine.emit(chat, "card", {"spec": spec})
    card_ev = store.events_after(chat, 0)[-1]
    action_payload = {"card_seq": card_ev["seq"], "label": label,
                      "values": clean, "form_id": scope, "stored_secrets": stored}
    engine.emit(chat, "card_action", action_payload)
    engine.emit(chat, "user_message", {"text": display, "note": note})
    engine.emit(chat, "assistant_message", {"text": "Stored. I can use it now."})
    events = store.events_after(chat, 0)
    blob = json.dumps(events, ensure_ascii=False)
    assert VALUE not in blob, "secret literal found in the event log"
    assert blob.count("gmail_app") >= 2  # card spec + card_action + note
    print("PASS full scan of the chat's events finds zero copies of the submitted literal")

    # The replayed model messages carry the name and never the value.
    msgs, _ = fold._project(events)
    replayed = json.dumps(msgs, ensure_ascii=False)
    assert "gmail_app" in replayed and VALUE not in replayed
    assert "User stored secret 'gmail_app'" in replayed
    print("PASS replayed model messages contain the secret name and not the value")

    # secret.exec consumes what the card stored, from the real vault file.
    sandbox = RecordingSandbox()
    ok_exec, out = tools.execute(uid, "secret.exec",
                                 {"id": "gmail_app", "cmd": "gh auth login --with-token"},
                                 store, sandbox, {"_vault": vault}, chat)
    assert ok_exec, out
    assert len(sandbox.runs) == 1
    assert sandbox.runs[0]["stdin"] == VALUE
    assert sandbox.runs[0]["secrets"] == {"gmail_app": VALUE}
    print("PASS secret.exec pipes the card-stored value to the command from the real vault file")

    # Rotation: re-storing the same name overwrites (PUT semantics) and the
    # new value is what secret.exec sees; the old literal is gone everywhere.
    vault.add(uid, "gmail_app", "rotated-value-2")
    assert vault.get_value(uid, "gmail_app") == "rotated-value-2"
    ok_rot, _ = tools.execute(uid, "secret.exec",
                              {"id": "gmail_app", "cmd": "true"},
                              store, sandbox, {"_vault": vault}, chat)
    assert ok_rot and sandbox.runs[-1]["stdin"] == "rotated-value-2"
    print("PASS re-storing rotates the secret and secret.exec sees the new value")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tb-secret55-") as root:
        check(Path(root))
