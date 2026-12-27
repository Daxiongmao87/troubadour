"""A failed turn reads as a sentence, not a repr (audit U-1).

Mechanism pinned: agentcore/errtext.explain maps the failures a person
can act on -- endpoint down / unresolvable / slow, bad key, wrong
path or model, rate limit, server error -- to one plain sentence that
names the Settings field to fix; the engine puts that text in the error
row, and logs an LLMError as ONE warning line (the live journal held
197 full tracebacks in 24 h for "connection refused").

Script-style like the other tests/: PASS/FAIL per check, non-zero exit
on any FAIL. In-process, no server, no endpoint.
"""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbet-", dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand")
sys.path.insert(0, ROOT)

import agentcore.loop as loop  # noqa: E402
from agentcore import errtext  # noqa: E402
from agentcore.client import LLMError  # noqa: E402
from server.bus import Hub  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:200]}")


URL = "http://10.1.2.3:8080/v1"
urllib3_refused = ("network error: HTTPConnectionPool(host='10.1.2.3', "
                   "port=8080): Max retries exceeded with url: "
                   "/v1/chat/completions (Caused by NewConnectionError("
                   "'<urllib3.connection.HTTPConnection object at 0x7f>: "
                   "Failed to establish a new connection: [Errno 111] "
                   "Connection refused'))")
cases = [
    ("refused", LLMError(urllib3_refused), ["refused", "10.1.2.3:8080",
                                            "Settings", "running"]),
    ("timeout", LLMError("network error: Read timed out. (read timeout="
                         "300)"), ["did not answer", "Settings"]),
    ("dns", LLMError("network error: NameResolutionError: Failed to "
                     "resolve 'h'"), ["does not resolve", "Settings"]),
    ("401", LLMError("LLM HTTP 401: bad key"), ["API key", "Settings"]),
    ("403", LLMError("LLM HTTP 403: nope"), ["API key", "Settings"]),
    ("404", LLMError("LLM HTTP 404: no such"), ["404", "Model",
                                                 "Settings"]),
    ("429", LLMError("LLM HTTP 429: slow"), ["rate-limiting", "again"]),
    ("500", LLMError("LLM HTTP 503: down"), ["internal error", "503"]),
    ("400", LLMError("LLM HTTP 400: ctx"), ["refused the request",
                                            "Context window"]),
]
for name, exc, needles in cases:
    text = errtext.explain(exc, URL)
    check(f"{name}: names the fix", all(n in text for n in needles),
          text)
    check(f"{name}: no urllib3 machinery in the sentence",
          "HTTPConnectionPool" not in text.split("(", 1)[0]
          and "NewConnectionError" not in text, text)
    check(f"{name}: stays under 400 chars", len(text) < 400, str(len(text)))

actions = {"refused", "timeout", "dns", "401", "403", "404", "400"}
for name, exc, _ in cases + [
    ("unexpected", LLMError("unexpected JSON: Settings"), []),
    ("unrelated", KeyError("Settings"), []),
    ("rate-limit-with-tail", LLMError("LLM HTTP 429: Settings"), []),
]:
    text, action = errtext.explain_with_action(exc, URL)
    check(f"{name}: action is independent of raw wording",
          action == ("settings" if name in actions else None), str(action))
    check(f"{name}: text-only helper remains compatible", text == errtext.explain(exc, URL))

other = errtext.explain(KeyError("cmd"), URL)
check("other failures keep their type", "KeyError" in other, other)

# --- through the engine: text and log shape ----------------------------------
records: list[logging.LogRecord] = []


class Catch(logging.Handler):
    def emit(self, record):
        records.append(record)


logging.getLogger("troubadour.engine").addHandler(Catch())


def dead_endpoint(user_id, chat_id, text, *, store, sandbox, cfg, emit,
                  gate, depth=0):
    raise LLMError(urllib3_refused)


class Box:
    def ensure(self, uid):
        return None


loop.run_turn = dead_endpoint
store = Store(TMP + "/e.db")
uid = store.create_user("et@t.co", "secret1")
store.settings_put(uid, {"base_url": URL, "model": "m",
                         "context_window": 16384})
eng = Engine(store=store, manager=Box(), hub=Hub())
chat = store.assistant_chat(uid)
eng.submit_user_message(uid, chat, "hello")
end = time.time() + 5
while time.time() < end and eng.is_busy(chat):
    time.sleep(0.05)
errs = [e for e in store.events_after(chat, 0) if e["type"] == "error"]
text = errs[0]["payload"]["text"] if errs else ""
check("engine: one error row", len(errs) == 1, str(errs))
check("engine: the row is the explained sentence",
      "Couldn't reach your model endpoint" in text
      and "Settings" in text, text)
check("engine: the row carries the explicit Settings action",
      len(errs) == 1 and errs[0]["payload"].get("action") == "settings")
check("engine: the row leaves out the repr wrapper",
      not text.startswith("LLMError("), text)
turn_logs = [r for r in records if "turn failed" in r.getMessage()]
check("engine: an LLMError logs one warning without a traceback",
      len(turn_logs) == 1 and turn_logs[0].levelno == logging.WARNING
      and not turn_logs[0].exc_info,
      str([(r.levelname, bool(r.exc_info)) for r in turn_logs]))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
