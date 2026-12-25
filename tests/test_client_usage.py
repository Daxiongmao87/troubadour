"""gh #58 regression: the client asks for usage on every streamed
call, survives a server that rejects the field, and can sniff a
context window out of GET /models without ever breaking a turn.

The endpoint probe behind the issue measured the owner's gateway: the
usage frame arrives when stream_options is asked for (and sometimes
when it is not), 2 of 24 models carry a window, and there is no
counting endpoint at all. These pins are that contract, faked -- no
network.

Pins:
  1. a streamed payload carries stream_options {include_usage: true};
     a non-stream payload does not.
  2. a 400 naming stream_options resends ONCE without the field and
     caches the rejection per base_url; a later call never re-probes.
  3. a 400 that does not name stream_options raises once, unretried.
  4. a 422 naming the field takes the same recovery path.
  5. discover_window: meta.n_ctx, top-level max_model_len, no
     metadata, unknown model, transport error, malformed JSON, and a
     non-200 each resolve to an int or None -- never a raise -- and
     the verdict is cached (one probe) until reset.
  6. usage still rides back on the plain-JSON path (gh #49 behavior).
  7. gh #62: max_tokens reaches the payload when the caller asks for a
     bounded answer (the compaction summary bound), and is absent when
     it does not.

Script-style: PASS/FAIL per check, exit non-zero on any FAIL.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class FakeResp:
    def __init__(self, status=200, body=None, text="", headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = text or json.dumps(body or {})
        self.headers = headers or {}

    def json(self):
        return self._body

    def close(self):
        pass


class FakeRequests:
    """Minimal requests stand-in: records every post/get payload."""

    class RequestException(Exception):
        pass

    def __init__(self, post_replies=None, get_reply=None, get_raises=False):
        self.post_replies = list(post_replies or [])
        self.get_reply = get_reply
        self.get_raises = get_raises
        self.posts: list[dict] = []
        self.gets = 0

    def post(self, url, json=None, headers=None, timeout=None,
             stream=None, allow_redirects=None):
        self.posts.append(json)
        reply = self.post_replies.pop(0) if self.post_replies \
            else FakeResp(200, {"choices": [{"message": {
                "content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 11}})
        if isinstance(reply, Exception):
            raise reply
        return reply

    def get(self, url, headers=None, timeout=None, allow_redirects=None):
        self.gets += 1
        if self.get_raises:
            raise FakeRequests.RequestException("boom")
        return self.get_reply or FakeResp(200, {"data": []})


# the person's own call: plain request shapes, no retry. Background calls
# always stream and retry (tests/test_background_llm.py).
CFG = {"base_url": "http://g/v1", "api_key": "k", "model": "the-model",
       "_priority": "user"}
MSGS = [{"role": "user", "content": "hi"}]
SSE = "data: [DONE]\n\n"
STREAM_HDRS = {"content-type": "text/event-stream"}


def sse_resp(frames):
    class StreamResp(FakeResp):
        def iter_lines(self, chunk_size=1):
            for f in frames:
                yield f

        def close(self):
            pass
    return StreamResp(200, headers=STREAM_HDRS)


orig_requests = client.requests
try:
    # 1. streamed calls ask for usage; plain calls do not.
    fake = FakeRequests()
    client.requests = fake
    client.chat(CFG, MSGS, None, on_delta=lambda *a: None)
    plain = client.chat(CFG, MSGS, None)
    check("1a streamed payload asks for usage",
          fake.posts[0].get("stream_options") == {"include_usage": True},
          f"payload={json.dumps(fake.posts[0])[:120]}")
    check("1b non-stream payload does not",
          "stream_options" not in fake.posts[1])

    # 2. rejection: 400 naming the field -> one resend without it,
    #    cached per base_url (the next call skips the probe entirely).
    fake = FakeRequests(post_replies=[
        FakeResp(400, text='{"error":"Unknown field stream_options"}'),
        FakeResp(200, {"choices": [{"message": {"content": "ok"},
                                    "finish_reason": "stop"}]}),
    ])
    client.requests = fake
    client.reset_usage_rejections()
    out = client.chat(CFG, MSGS, None, on_delta=lambda *a: None)
    check("2a rejected field resends once without it",
          len(fake.posts) == 2 and "stream_options" not in fake.posts[1]
          and out.get("content") == "ok",
          f"posts={len(fake.posts)}")
    fake2 = FakeRequests()
    client.requests = fake2
    client.chat(CFG, MSGS, None, on_delta=lambda *a: None)
    check("2b rejection cached per base_url",
          len(fake2.posts) == 1
          and "stream_options" not in fake2.posts[0],
          f"posts={json.dumps(fake2.posts)[:120]}")
    client.reset_usage_rejections()
    fake3 = FakeRequests()
    client.requests = fake3
    client.chat(CFG, MSGS, None, on_delta=lambda *a: None)
    check("2c reset re-arms the probe",
          fake3.posts[0].get("stream_options") == {"include_usage": True})

    # 3. an unrelated 400 is one error, never a retry storm.
    fake = FakeRequests(post_replies=[FakeResp(400, text="bad image"),
                                      FakeResp(200, {})])
    client.requests = fake
    raised = None
    try:
        client.chat(CFG, MSGS, None, on_delta=lambda *a: None)
    except client.LLMError as exc:
        raised = str(exc)
    check("3 unrelated 400 raises once, no retry",
          raised is not None and "LLM HTTP 400" in raised
          and len(fake.posts) == 1, f"posts={len(fake.posts)}")

    # #626: the transport passes the real model and exact error body
    # to the turn's context recovery without a transport-level retry.
    message = "request (30000 tokens) exceeds the available context size (14000 tokens)"
    fake = FakeRequests(post_replies=[FakeResp(400, body={"error": {
        "message": message, "type": "exceed_context_size_error", "code": 400}})])
    client.requests = fake
    caught = None
    try:
        client.chat(CFG, MSGS, None, on_delta=lambda *a: None)
    except client.LLMError as exc:
        caught = exc
    check("3b llama.cpp HTTP refusal retains message and selected model",
          caught is not None and message in str(caught)
          and "exceed_context_size_error" in str(caught)
          and getattr(caught, "model", None) == CFG["model"]
          and len(fake.posts) == 1)

    # 4. 422 takes the same recovery path.
    fake = FakeRequests(post_replies=[
        FakeResp(422, text='{"detail":"stream_options: extra input"}'),
        FakeResp(200, {"choices": [{"message": {"content": "fine"},
                                    "finish_reason": "stop"}]}),
    ])
    client.requests = fake
    client.reset_usage_rejections()
    out = client.chat(CFG, MSGS, None, on_delta=lambda *a: None)
    check("4 422 naming the field recovers the same way",
          out.get("content") == "fine" and len(fake.posts) == 2
          and "stream_options" not in fake.posts[1],
          f"posts={len(fake.posts)}")
    client.reset_usage_rejections()

    # 5. discovery: sniff, cache, never raise.
    def models(payload):
        return FakeResp(200, payload)

    client.reset_window_cache()
    fake = FakeRequests(get_reply=models({"data": [
        {"id": "the-model", "meta": {"n_ctx": 262144}}]}))
    client.requests = fake
    check("5a meta.n_ctx is used",
          client.discover_window(CFG) == 262144)
    check("5b the verdict is cached (one probe)",
          fake.gets == 1 and client.discover_window(CFG) == 262144
          and fake.gets == 1, f"gets={fake.gets}")
    client.reset_window_cache()
    fake = FakeRequests(get_reply=models({"data": [
        {"id": "other", "meta": {"n_ctx": 1}},
        {"id": "the-model", "max_model_len": 32768}]}))
    client.requests = fake
    check("5c top-level vLLM max_model_len is used",
          client.discover_window(CFG) == 32768)
    client.reset_window_cache()
    fake = FakeRequests(get_reply=models({"data": [
        {"id": "the-model"}]}))
    client.requests = fake
    check("5d a metadata-free model is None",
          client.discover_window(CFG) is None)
    client.reset_window_cache()
    fake = FakeRequests(get_reply=models({"data": [
        {"id": "different"}]}))
    client.requests = fake
    check("5e an unknown model is None",
          client.discover_window(CFG) is None)
    client.reset_window_cache()
    fake = FakeRequests(get_raises=True)
    client.requests = fake
    check("5f a transport error never raises",
          client.discover_window(CFG) is None)
    client.reset_window_cache()
    fake = FakeRequests(get_reply=FakeResp(401, text="nope"))
    client.requests = fake
    check("5g a 401 is a cached miss, not a raise",
          client.discover_window(CFG) is None)
    client.reset_window_cache()

    class JunkResp(FakeResp):
        def json(self):
            raise ValueError("not json")
    fake = FakeRequests(get_reply=JunkResp(200))
    client.requests = fake
    check("5h malformed JSON is a miss, not a raise",
          client.discover_window(CFG) is None)
    check("5i a miss is cached (no probe storm)",
          fake.gets == 1 and client.discover_window(CFG) is None
          and fake.gets == 1, f"gets={fake.gets}")
    client.reset_window_cache()
    fake = FakeRequests(get_reply=models({"data": [
        {"id": "the-model", "meta": {"n_ctx": "big"}}]}))
    client.requests = fake
    check("5j a non-integer window is not trusted",
          client.discover_window(CFG) is None)

    # 6. the plain-JSON path still returns usage (gh #49).
    fake = FakeRequests()
    client.requests = fake
    out = client.chat(CFG, MSGS, None)
    check("6 plain path still returns usage",
          out.get("usage") == {"prompt_tokens": 11},
          f"usage={out.get('usage')}")

    # 7. a stream that carries usage without being asked still
    #    harvests it (the gh #55 plumbing #58 now acts on).
    fake = FakeRequests(post_replies=[sse_resp([
        b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n',
        b'data: {"usage":{"prompt_tokens":7}}\n\n',
        b"data: [DONE]\n\n"])])
    client.requests = fake
    client.reset_usage_rejections()
    out = client.chat(CFG, MSGS, None, on_delta=lambda *a: None)
    check("6b streamed usage still harvested",
          out.get("usage") == {"prompt_tokens": 7},
          f"usage={out.get('usage')}")

    # 7. gh #62: max_tokens reaches the payload when the caller asks for
    #    a bounded answer and is absent when it does not. The fold's
    #    summary bound is only real if the wire carries it.
    fake = FakeRequests()
    client.requests = fake
    client.reset_usage_rejections()
    client.chat(CFG, MSGS, None)
    client.chat(CFG, MSGS, None, max_tokens=512)
    check("7a max_tokens is absent unless it is asked for",
          "max_tokens" not in fake.posts[0],
          f"payload={json.dumps(fake.posts[0])[:120]}")
    check("7b max_tokens reaches the payload when asked for",
          fake.posts[1].get("max_tokens") == 512,
          f"payload={json.dumps(fake.posts[1])[:120]}")
finally:
    client.requests = orig_requests

fails = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(fails)}"
      + (f" -> {fails}" if fails else ""))
sys.exit(1 if fails else 0)
