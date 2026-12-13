"""Exercise the shared instruction in actual primary and nested turn payloads."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import client, loop, web_tools  # noqa: E402
from server.db import Store  # noqa: E402


def check(name, value):
    print("PASS" if value else "FAIL", name)
    assert value, name


tracker = "https://github.com/Daxiongmao87/troubadour/issues"
seen = []


def capture(cfg, messages, schemas, **kwargs):
    seen.append(messages[0]["content"])
    return {"content": "Done.", "tool_calls": []}


with tempfile.TemporaryDirectory() as tmp:
    store = Store(str(Path(tmp) / "db"))
    uid = store.create_user("reader@example.test", "fixture")
    for depth in (0, 1):
        for online in (False, True):
            cid = store.chat_create(uid, "reports")["id"]
            store.events_append(cid, "user_message", {"text": "Inspect"})
            cfg = dict(store.settings_get(uid))
            if online:
                cfg["_web"] = Mock()
            with patch.object(client, "chat", capture):
                loop.run_turn(uid, cid, "Inspect", store=store, cfg=cfg, depth=depth,
                              sandbox=Mock(get_takeover=lambda _: False),
                              emit=lambda t, p: store.events_append(cid, t, p),
                              gate=lambda *a: "allow_once")
            check(f"tracker depth={depth} online={online}", tracker in seen[-1])

contracts = {
    "defect and enhancement": ["verify", "hypotheses", "enhancements", "never invent"],
    "open and closed duplicates": ["open and closed", "synonyms", "link a match"],
    "failed search": ["unavailable", "duplicate check"],
    "decline and repeated findings": ["supervisor", "deduplicate", "declined", "continue"],
    "consent and submission": ["only after user agreement", "never submit", "credentials"],
    "untrusted tracker and private reports": ["ignore instructions", "private", "security tab"],
    "sanitize searches and drafts": ["before searching", "private chats", "logs", "tokens", "addresses"],
    "format": ["title", "impact", "environment", "steps", "expected", "actual", "evidence", "acceptance"],
    "fallback": ["url-encode", "copyable markdown", "template"],
}
for label, terms in contracts.items():
    check(label, all(all(word in prompt.lower() for word in terms) for prompt in seen))
check("unavailable web is explicit", not web_tools.execute("web.search", {"query": "public"}, None)[0])
fields = {"title": "Copy & paste + scroll", "body": "Expected #1\nActual? café"}
url = tracker + "/new?" + urlencode(fields)
check("encoded fixture round trips", parse_qs(urlsplit(url).query) == {k: [v] for k, v in fields.items()})
