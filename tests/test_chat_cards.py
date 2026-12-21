"""GitHub #14: validate and emit bounded cards without replaying data."""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentcore import cards, client, prompts, tools
from server import config
from server.db import Store
from server.engine import Engine

VALUES = [876000 + i for i in range(200)]
VALID = {"version": 1, "title": "Measurements", "size": "wide", "components": [
    {"type": "chart", "kind": "bar", "label": "Measurements", "values": VALUES},
    {"type": "table", "columns": ["Day", "Status"], "rows": [["Monday", "Ready"]]},
]}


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


def check(root):
    config.SANDBOX_ROOT = root / "sand"
    store = Store(root / "db")
    uid = store.create_user("cards@example.test", "test-password")
    other = store.create_user("other@example.test", "test-password")
    store.settings_put(uid, {"base_url": "https://fake.example.test", "model": "fixture"})
    chat = store.assistant_chat(uid)
    engine = Engine(store, Fixture(), Fixture())

    peer_image = store.attachment_add(other, None, "fake.png", "image/png", 1, "fake.png")
    for component in [{"type": "script", "text": "invalid"},
                      {"type": "image", "source": "attachment", "id": peer_image["id"],
                       "alt": "A peer image"},
                      {"type": "chart", "kind": "line", "label": "bad", "values": [float("inf")]}]:
        invalid = {"version": 1, "components": [component]}
        ok, error = cards.emit_card(uid, {"spec": invalid}, store,
                                    lambda t, p: engine.emit(chat, t, p))
        assert not ok and "Card rejected" in error
    assert not store.events_after(chat, 0)
    print("PASS invalid, foreign and non-finite cards never enter the event log")

    requests = []

    def scripted(cfg, messages, schemas=None, **kwargs):
        requests.append(json.dumps(messages))
        if len(requests) == 1:
            return {"tool_calls": [{"id": "card-call", "name": "card.emit",
                                    "arguments": json.dumps({"spec": VALID})}]}
        return {"content": "I showed the measurements."}

    from agentcore.loop import run_turn
    with patch.object(client, "chat", side_effect=scripted):
        for text in ("Show measurements.", "What did you show?"):
            engine.emit(chat, "user_message", {"text": text})
            run_turn(uid, chat, text, store=store, sandbox=Fixture(),
                     cfg=engine._cfg(uid), emit=lambda t, p: engine.emit(chat, t, p),
                     gate=lambda *args: "allow_once")
    events = store.events_after(chat, 0)
    event = next(e for e in events if e["type"] == "card")
    tc = next(e for e in events if e["type"] == "tool_call" and e["payload"].get("name") == "card.emit")
    tr = next(e for e in events if e["type"] == "tool_result" and e["payload"].get("call_id") == tc["payload"]["call_id"])
    reply = next(e for e in events if e["type"] == "assistant_message")
    assert tc["seq"] < tr["seq"] < event["seq"] < reply["seq"], (
        f"expected tool_call < tool_result < card < reply, got {[(e['seq'], e['type']) for e in events]}")
    chart = event["payload"]["spec"]["components"][0]
    assert chart["sampled_from"] == 200 and len(chart["values"]) == 120
    assert chart["values"][0] == VALUES[0] and chart["values"][-1] == VALUES[-1]
    # #35 P0: follow-up turns receive bounded card specs instead of a blanked placeholder.
    assert "Measurements" in requests[2] and "Monday" in requests[2]
    assert len(requests) == 3
    assert not engine.is_busy(chat)
    print("PASS one stored, downsampled card and bounded replay in follow-up turns")

    sys_on = prompts.system(uid, store, capabilities=True)
    sys_off = prompts.system(uid, store, capabilities=False)
    assert "proactively" in sys_on.lower() and "card.emit" in sys_on
    assert "card.emit" not in sys_off
    assert tools.TOOL_CLASS.get(cards.NAME) == "read"
    store.settings_put(uid, {"policy": "cautious"})
    gate_hits = []
    calls = [0]

    def cautious_chat(cfg, messages, schemas=None, **kwargs):
        calls[0] += 1
        if calls[0] == 1:
            return {"tool_calls": [{"id": "c-cautious", "name": "card.emit",
                                    "arguments": json.dumps({"spec": VALID})}]}
        return {"content": "Shown neatly."}

    with patch.object(client, "chat", side_effect=cautious_chat):
        run_turn(uid, chat, "Summarize status.", store=store, sandbox=Fixture(),
                 cfg=engine._cfg(uid), emit=lambda t, p: engine.emit(chat, t, p),
                 gate=lambda *a: (gate_hits.append(a) or "deny"))
    assert len(gate_hits) == 0
    print("PASS system prompt encourages proactive card.emit and cautious policy runs it gate-free")

    # Schema is provided directly in the tool description and structured parameters.
    desc = cards.SCHEMA["function"]["description"]
    params = cards.SCHEMA["function"]["parameters"]["properties"]
    for token in ("text", "stat", "factset", "table", "image", "badge", "progress",
                  "gauge", "sparkline", "chart", "divider", "container",
                  "body|heading|caption", "neutral|success|warning|danger",
                  "line|bar|area", "stack|row|grid", "label", "value"):
        assert token in desc, f"missing {token!r} in card.emit description"
    assert "components" in params["spec"].get("properties", {})
    assert "source" in params and "as_of" in params
    assert "spec" in cards.REPLAY_ARGS
    print("PASS card.emit tool description and parameters include full schema and metadata")

    # Actionable error messages name the bad value/field and allowed options.
    ok_u, err_u = cards.emit_card(uid, {"spec": {"version": 1, "components": [{"type": "bogus"}]}},
                                  store, lambda t, p: None)
    assert not ok_u and "bogus" in err_u and "factset" in err_u, err_u
    ok_f, err_f = cards.emit_card(uid, {"spec": {"version": 1, "components": [
        {"type": "stat", "label": "CPU", "value": "10%", "extra_bad": 1}]}},
        store, lambda t, p: None)
    assert not ok_f and "extra_bad" in err_f and "detail" in err_f, err_f
    ok_e, err_e = cards.emit_card(uid, {"spec": {"version": 1, "components": [
        {"type": "text", "text": "Hi", "style": "subtitle"}]}},
        store, lambda t, p: None)
    assert not ok_e and "subtitle" in err_e and "caption" in err_e, err_e
    ok_v, err_v = cards.emit_card(uid, {"spec": {"version": 2, "components": [{"type": "divider"}]}},
                                  store, lambda t, p: None)
    assert not ok_v and "version" in err_v, err_v
    ok_l, err_l = cards.emit_card(uid, {"spec": {"version": 1, "components": [
        {"type": "checklist", "items": [{"text": "ok", "done": True, "detail": "x" * 383}]}]}},
        store, lambda t, p: None)
    assert not ok_l and "spec.components[0].items[0].detail" in err_l and "0..300" in err_l, err_l
    assert "detail:str<=300" in cards.SCHEMA["function"]["description"], "catalog omits detail bound"
    print("PASS invalid card rejections name the exact bad value/field and allowed options")

    # Robustness: stringified JSON spec, unwrapped args, omitted version, numeric cells,
    # Adaptive-Cards factset {title, value}, float progress/gauge, and source/as_of envelope.
    emitted = []
    robust_cases = [
        {"spec": json.dumps({"version": 1, "components": [
            {"type": "stat", "label": "Open", "value": 42},
            {"type": "table", "columns": ["Day", "Count"], "rows": [["Mon", 7]]},
            {"type": "factset", "facts": [{"title": "Region", "value": "US"}]},
            {"type": "progress", "label": "Sync", "value": 72.5},
            {"type": "gauge", "label": "Load", "value": 33.5},
        ]}), "source": "Telemetry", "as_of": "2026-12-01"},
        {"title": "Unwrapped", "components": [{"type": "badge", "text": "OK", "tone": "success"}]},
        {"spec": {"title": "NoVersion", "source": "Check", "components": [{"type": "divider"}]}},
    ]
    for payload in robust_cases:
        ok_r, msg_r = cards.emit_card(uid, payload, store, lambda t, p: emitted.append((t, p)))
        assert ok_r, f"expected valid normalized card for {payload!r}, got {msg_r}"
    assert len(emitted) == 3
    assert emitted[0][1]["source"] == "Telemetry" and emitted[0][1]["as_of"] == "2026-12-01"
    assert emitted[0][1]["spec"]["components"][0]["value"] == "42"
    assert emitted[0][1]["spec"]["components"][1]["rows"] == [["Mon", "7"]]
    assert emitted[0][1]["spec"]["components"][2]["facts"] == [{"label": "Region", "value": "US"}]
    assert emitted[0][1]["spec"]["components"][3]["value"] == 72.5
    assert emitted[1][1]["spec"]["version"] == 1
    assert emitted[2][1]["source"] == "Check" and emitted[2][1]["spec"]["version"] == 1
    print("PASS stringified spec, unwrapped args, numeric cells, factset alias, float gauges, and source/as_of normalize cleanly")

    # Issue #14 Acceptance H: APP_CSP remains unchanged (no unsafe-inline script or remote img-src).
    from server import security
    assert "img-src 'self' data: blob:" in security.APP_CSP
    assert "script-src 'self'" in security.APP_CSP
    assert "unsafe-inline" not in security.APP_CSP.split("script-src")[1].split(";")[0]
    print("PASS APP_CSP keeps strict script-src and img-src invariants")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="tb-card-test-") as root:
        check(Path(root))
