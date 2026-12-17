"""Exercise the shared instruction in actual primary and nested turn payloads."""
import sys
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentcore import builtin_docs, client, loop, web_tools  # noqa: E402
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
    "explicit choice": ["no match", "could not be finished", "would you like a draft",
                        "continue without one", "discussion is not consent", "without asking again"],
    "consent and submission": ["only after user agreement", "never submit", "credentials"],
    "untrusted tracker and private reports": ["ignore instructions", "private", "security tab"],
    "sanitize searches and drafts": ["before searching", "private chats", "logs", "tokens", "addresses"],
    "format": ["title", "impact", "environment", "steps", "expected", "actual", "evidence", "acceptance"],
    "fallback": ["url-encode", "copyable markdown", "template"],
}
for label, terms in contracts.items():
    check(label, all(all(word in prompt.lower() for word in terms) for prompt in seen))
for i, prompt in enumerate(seen):
    private, boundary, ordinary = prompt.partition("Only for ordinary bugs and enhancements")
    check(f"private reporting precedes public search in payload {i}",
          boundary and "data visible across accounts" in private
          and "Do not search the web, visit public pages or use any external lookup" in private
          and "SECURITY.md" in private and "No public issue link, offer or draft" in private
          and "Search open and closed issues" in ordinary)
    check(f"exact draft and query-free fallback in payload {i}",
          "URL-encode the exact displayed title and Markdown body" in ordinary
          and "directly in your reply without tools or files" in ordinary
          and "Title: <exact issue title>" in ordinary and "Exclude the Title: prefix" in ordinary
          and "Never use shell commands for issue reporting" in ordinary
          and "Use only the built-in web search and reader for the tracker" in ordinary
          and "duplicate check disclosure outside the draft" in ordinary
          and "%28 and %29 for parentheses" in ordinary
          and "Keep safe public reproduction examples verbatim" in ordinary
          and "one brief fragment per bullet" in ordinary and "State each fact once" in ordinary
          and "Describe redactions by category only" in ordinary
          and "bare prefilled URL alone on a line" in ordinary
          and "trailing period as %2E" in ordinary
          and "one fenced Markdown list" in ordinary
          and "```markdown\n- Description: ...\n- Impact: ..." in ordinary
          and "- Acceptance criteria: ...\n```" in ordinary
          and "body=-%20Description%3A%20" in ordinary
          and "no blank lines" in ordinary and "one %0A between lines" in ordinary
          and "repeat the full copyable Markdown" in ordinary
          and "without query parameters" in ordinary
          and f"{tracker}/new" in ordinary.split())
check("unavailable web is explicit", not web_tools.execute("web.search", {"query": "public"}, None)[0])

# A scripted completion cannot prove how an actual model redacts or obtains
# consent. Exercise the installed reference it can consult, and keep the live
# provider scenarios in tests/issue_drafting.md.
skill = builtin_docs.skill_body()
check("offline skill points to the reporting section", "Reporting a Troubadour issue" in skill)
ok, section = builtin_docs.execute({"path": "README.md", "heading": "Reporting a Troubadour issue"})
check("offline instructions resolve with a source and untrusted framing",
      ok and tracker in section and "README.md#L" in section and "UNTRUSTED DATA" in section)
ok, hits = builtin_docs.execute({"query": "Reporting a Troubadour issue"})
check("keyword lookup returns the policy offline", ok and tracker in hits and "consent" in hits)
