"""gh #75: an optional endpoint just for subagents.

A delegated run is long, tool-heavy work; the owner may want it on a
cheaper model without moving the main chat. Settings gain
``subagent_base_url`` / ``subagent_api_key`` / ``subagent_model``:
blank is today's behavior byte-for-byte, a partial fill inherits the
missing parts from the main model, and a full override swaps the
triple while keeping it as the ONE-SHOT fallback -- if the subagent
endpoint fails on the turn's first call (connection error or 4xx
except 429, before any tool ran), run_turn retries once on the main
model and says so in one status line. A 429 is shared throttling and
a 5xx is the host itself; neither is fixed by a second client.

Script-style like the other tests/: PASS/FAIL per check, exit
non-zero on any FAIL. Pure store + scripted client.chat; no network,
no browser. Red-first: every symbol this file probes may be absent,
and absence must FAIL, never crash.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, loop, tools  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class StubSandbox:
    def get_takeover(self, user_id):
        return False


class Scripted:
    """Scripted endpoint: one action per call, in call order.

    Actions: "ok" answers with `reply`; "tool" answers with an
    fs.read tool call; an int raises LLMError carrying that HTTP
    code; "net" raises the client's connection-error form. Every
    call records which model and base_url it was asked of, so
    "the fallback swapped the endpoint" is a measured claim.
    """

    def __init__(self, actions, reply="done"):
        self.actions = actions
        self.reply = reply
        self.calls: list[dict] = []

    def chat(self, cfg, messages, tools=None, on_delta=None, **kw):
        snap = json.loads(json.dumps(messages, default=str))
        self.calls.append({"model": cfg["model"],
                           "base_url": cfg["base_url"],
                           "messages": snap})
        act = self.actions[min(len(self.calls), len(self.actions)) - 1]
        if act == "ok":
            return {"content": self.reply, "reasoning": None,
                    "tool_calls": [], "usage": {}}
        if act == "tool":
            return {"content": None, "reasoning": None,
                    "tool_calls": [{"id": "t1", "name": "fs.read",
                                    "arguments": '{"path":"/x"}'}],
                    "usage": {}}
        if act == "net":
            raise client.LLMError("network error: Connection refused")
        raise client.LLMError(f"LLM HTTP {act}: scripted refusal")


tmp = Path(tempfile.mkdtemp(prefix="tbsub-"))
store = Store(str(tmp / "t.db"))

# --- cfg resolution: blank is invisible, partial inherits, full swaps
MAIN = {"base_url": "http://main/v1", "api_key": "sk-main",
        "model": "main-m", "subagent_base_url": "",
        "subagent_api_key": "", "subagent_model": "",
        "subagent_max": 2, "sandbox_root": "/x"}

sub_cfg_fn = getattr(loop, "subagent_cfg", None)
check("loop.subagent_cfg exists", callable(sub_cfg_fn))
if callable(sub_cfg_fn):
    out = sub_cfg_fn(MAIN)
    check("blank subagent settings are the parent cfg byte-for-byte",
          out == MAIN and "_fallback" not in out)
    part = sub_cfg_fn(dict(MAIN, subagent_model="sub-m"))
    check("partial fill swaps only the model and inherits the rest",
          part["model"] == "sub-m"
          and part["base_url"] == MAIN["base_url"]
          and part["api_key"] == MAIN["api_key"])
    check("an override keeps the main triple as one-shot fallback",
          part.get("_fallback") == {"base_url": MAIN["base_url"],
                                    "api_key": MAIN["api_key"],
                                    "model": "main-m"})
    full = sub_cfg_fn(dict(MAIN, subagent_base_url="http://sub/v1",
                           subagent_api_key="sk-sub",
                           subagent_model="sub-m"))
    check("full override swaps the whole triple",
          full["base_url"] == "http://sub/v1"
          and full["api_key"] == "sk-sub" and full["model"] == "sub-m")
    check("non-endpoint keys ride through the swap",
          full["sandbox_root"] == "/x" and full["subagent_max"] == 2
          and full.get("_fallback", {}).get("base_url")
          == "http://main/v1")
else:
    for n in ("blank subagent settings are the parent cfg byte-for-byte",
              "partial fill swaps only the model and inherits the rest",
              "an override keeps the main triple as one-shot fallback",
              "full override swaps the whole triple",
              "non-endpoint keys ride through the swap"):
        check(n, False, "subagent_cfg missing")

# --- store: the three columns persist; the masked form never overwrites
uid = store.create_user("sub@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://main/v1",
                         "api_key": "sk-main-abcd", "model": "main-m",
                         "subagent_base_url": "http://sub/v1",
                         "subagent_api_key": "sk-sub-wxyz",
                         "subagent_model": "sub-m"})
got = store.settings_get(uid)
check("the three subagent columns persist",
      got.get("subagent_base_url") == "http://sub/v1"
      and got.get("subagent_api_key") == "sk-sub-wxyz"
      and got.get("subagent_model") == "sub-m", json.dumps(
          {k: got.get(k) for k in ("subagent_base_url",
                                   "subagent_api_key",
                                   "subagent_model")}))
store.settings_put(uid, {"subagent_api_key": "****wxyz"})
got2 = store.settings_get(uid)
check("a masked subagent key round-trips without overwriting",
      got2.get("subagent_api_key") == "sk-sub-wxyz")

# --- routes: the GET mask keeps the secret off the wire
try:
    from server import routes as routes_mod
    routes_mod.store = store
    routes_mod.user_from_request = lambda req: {"id": uid}
    body = routes_mod.settings_get(None)
    check("GET /api/settings masks the subagent key",
          body.get("subagent_api_key") == "****wxyz"
          and body.get("subagent_api_key_set") is True,
          json.dumps({k: body.get(k) for k in
                      ("subagent_api_key", "subagent_api_key_set")}))
    check("no response carries the plaintext subagent key",
          "sk-sub-wxyz" not in json.dumps(body))
except Exception as exc:  # noqa: BLE001
    check("GET /api/settings masks the subagent key", False, repr(exc))
    check("no response carries the plaintext subagent key", False,
          repr(exc))

# --- run_turn: the one-shot fallback, pinned per trigger class


def base_cfg():
    cfg = dict(store.settings_get(uid))
    return sub_cfg_fn(cfg) if callable(sub_cfg_fn) else cfg


def run_case(scripted, cfg=None):
    chat = store.chat_create(uid, "sub fallback", "side")
    store.events_append(chat["id"], "user_message", {"text": "hello"})
    evs: list[tuple[str, dict]] = []

    def _emit(t, p):
        evs.append((t, p))

    orig_chat, orig_exec = client.chat, tools.execute
    client.chat = scripted.chat
    tools.execute = (lambda user_id, name, args, st, sb, cfg, cid:
                     (True, "tool out"))
    try:
        loop.run_turn(uid, chat["id"], "hello", store=store,
                      sandbox=StubSandbox(), cfg=cfg or base_cfg(), emit=_emit,
                      gate=lambda *a: "allow")
    except client.LLMError as exc:
        evs.append(("error", {"text": str(exc)}))
    finally:
        client.chat, tools.execute = orig_chat, orig_exec
    return evs


def statuses(evs):
    return [str(p.get("text", "")) for t, p in evs if t == "status"]


def replied(evs):
    return [p.get("text") for t, p in evs
            if t == "assistant_message"]


FB = "subagent endpoint failed"

from agentcore.loop_subagent import project_cfg  # noqa: E402
for mode in ("subagent", "fallback"):
    worker = Scripted(["net", "ok"])
    events = run_case(worker, project_cfg(store.settings_get(uid), mode))
    endpoints = [c["model"] for c in worker.calls]
    if mode == "subagent":
        check("subagent-only reports a failed worker without main",
              endpoints == ["sub-m"] and any(t == "error" for t, _ in events))
    else:
        check("explicit worker fallback retries once and announces the switch",
              endpoints == ["sub-m", "main-m"] and replied(events) == ["done"]
              and any(FB in t for t in statuses(events)))

s = Scripted([401, "ok"])
evs = run_case(s)
check("a 401 on the subagent endpoint retries once on the main model",
      len(s.calls) == 2 and s.calls[0]["model"] == "sub-m"
      and s.calls[1]["model"] == "main-m"
      and s.calls[1]["base_url"] == "http://main/v1"
      and replied(evs) == ["done"],
      f"calls={[(c['model'], c['base_url']) for c in s.calls]}")
check("the fallback says so in exactly one status line",
      sum(FB in t for t in statuses(evs)) == 1, str(statuses(evs)))

s = Scripted([401, 401])
evs = run_case(s)
check("the fallback is used at most once",
      len(s.calls) == 2 and any(t == "error" for t, _ in evs),
      f"calls={len(s.calls)}")

s = Scripted(["net", "ok"])
evs = run_case(s)
check("a connection error is fallback-eligible",
      len(s.calls) == 2 and replied(evs) == ["done"],
      f"calls={len(s.calls)}")

s = Scripted([429])
evs = run_case(s)
check("a 429 is not fallback-eligible",
      len(s.calls) == 1 and any(t == "error" for t, _ in evs)
      and not any(FB in t for t in statuses(evs)),
      f"calls={len(s.calls)}")

s = Scripted([502])
evs = run_case(s)
check("a 5xx is not fallback-eligible",
      len(s.calls) == 1 and any(t == "error" for t, _ in evs),
      f"calls={len(s.calls)}")

s = Scripted(["tool", 401])
evs = run_case(s)
check("no fallback after a tool has run",
      len(s.calls) == 2 and any(t == "error" for t, _ in evs)
      and not any(FB in t for t in statuses(evs)),
      f"calls={len(s.calls)} statuses={statuses(evs)}")

# text-only preference: the fallback attempt must not carry image
# parts, whichever endpoint it ends up on.
s = Scripted([401, "ok"])
orig_attach = loop._attach_turn_images


def inject(msgs, *a, **k):
    msgs[-1]["content"] = [
        {"type": "text", "text": "hello"},
        {"type": "image_url",
         "image_url": {"url": "http://x/s.png"}}]


loop._attach_turn_images = inject
try:
    evs = run_case(s)
finally:
    loop._attach_turn_images = orig_attach
check("the fallback attempt is text-only",
      len(s.calls) == 2
      and not any(p.get("type") == "image_url"
                  for m in s.calls[1]["messages"]
                  if isinstance(m.get("content"), list)
                  for p in m["content"]),
      f"calls={len(s.calls)}")

fails = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(fails)}/{len(RESULTS)} checks passed")
sys.exit(1 if fails else 0)
