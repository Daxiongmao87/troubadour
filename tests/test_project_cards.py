"""Project cards say something true, once.

Expected values, written before running (the owner's Feed showed "Project stalled ... 3 stints
in a row ended on the same report" and four bare "Your agent stopped this project." cards):

1. last_report is the worker's own words
2. three stints with different worker words -> no stall (stall_count 0, no stalled card)
3. a stint where the worker said nothing does not count as "the same report" either way
4. the worker saying the same thing stint after stint IS a stall: one card at the 2nd stint, none
   repeated at the 3rd and 4th, and one more once six hours have passed; the card says it may not be
   getting anywhere
5. (retired: there is no stint budget to overrun)
6. the manager stopping a project says why on the card, in its own words; no reason -> says so
7. project.stop requires a reason in its schema

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import threading
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, tools  # noqa: E402
from server import config, deps  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


class Hub:
    VIEWERS: set = set()

    def publish(self, *a):
        pass

    def count(self, chat_id):
        return 1 if chat_id in self.VIEWERS else 0


class Sandbox:
    def ensure(self, uid):
        return {}

    def get_takeover(self, uid):
        return False

    def run(self, uid, cmd, stdin=None):
        return {"rc": 0, "out": "ok", "err": ""}


tmp = Path(tempfile.mkdtemp(prefix="tbacc-"))
config.UPLOAD_ROOT = str(tmp / "up")
store = Store(str(tmp / "d.db"))
deps.store = store
uid = store.create_user("acc@e.dev", "pass-123")
store.settings_put(uid, {"base_url": "http://f/v1", "api_key": "k", "model": "m",
                         "proactive": "only-important", "context_window": 24000})
eng = Engine(store, Sandbox(), Hub())
main = store.assistant_chat(uid)
tools.SUBAGENT_ENABLED = True

READER = {"says": "NONE", "calls": [], "raise": False}
WORKER = {"says": "all good. [project: continue]"}
BACKGROUND = {"says": "Looked at it. [notify: none]"}
REQUESTS: list[list[dict]] = []


def fake_chat(cfg, messages, tools=None, on_delta=None, **kw):
    sysmsg = str(messages[0].get("content"))
    if not tools:
        if "independent reviewer" in sysmsg:
            READER["calls"].append(messages)
            if READER["raise"]:
                raise RuntimeError("endpoint down")
            return {"content": READER["says"], "reasoning": None, "tool_calls": [], "usage": {}}
        return {"content": "summary", "reasoning": None, "tool_calls": [], "usage": {}}
    REQUESTS.append(messages)
    last = next((str(m.get("content")) for m in reversed(messages)
                 if m.get("role") == "user"), "")
    if "Supervision check" in last:
        text = WORKER["says"]
    elif "waiting for your decision" in last:
        text = "Noted. [notify: none]"
    else:
        text = BACKGROUND["says"]
    if text == "__error__":
        raise client.LLMError("boom") if hasattr(client, "LLMError") else RuntimeError("boom")
    return {"content": text, "reasoning": None, "tool_calls": [], "usage": {}}


client.chat = fake_chat


def idle(*chats, t=30.0):
    end = time.time() + t
    while time.time() < end:
        if not any(eng.is_busy(c) for c in chats):
            return
        time.sleep(0.05)


def wait_for(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return fn()


def cards():
    return [dict(r) for r in store._conn.execute(
        "SELECT kind, important, title, body, chat_id, deliver_at FROM feed_items "
        "WHERE user_id = ? ORDER BY id", (uid,))]


def clear_cards():
    store._conn.execute("DELETE FROM feed_items WHERE user_id = ?", (uid,))
    store._conn.commit()


def dial(value):
    store.settings_put(uid, {"proactive": value})


def new_project(**kw):
    return store.project_add(uid, kw.pop("title", "write the report"),
                             kw.pop("spec", "report.md covers parts one and two"),
                             time.time(), manager_chat_id=main, **kw)


def seed_turn(pid, cmd="cat report.md", chat=None, report=True):
    """The manager's turn as the log holds it: the Project report, then a check."""
    chat = chat or main
    if report:
        store.events_append(chat, "user_message", {
            "text": f'Project {pid} "x" is waiting for your decision',
            "source": "engine", "label": "Project report"})
    cid = f"c{time.time_ns()}"
    store.events_append(chat, "tool_call", {"call_id": cid, "name": "shell", "args": {"cmd": cmd}})
    store.events_append(chat, "tool_result", {"call_id": cid, "ok": True, "output": "214 words, 2 sections"})
    return chat


def done(pid, chat=None, **over):
    args = dict(project_id=pid, summary="SUMMARY-MARKER report written", evidence=["cat report.md"],
                not_done="Nothing else was asked; no second reader has seen it.")
    args.update(over)
    cfg = eng._cfg(uid)
    return tools.execute(uid, "project.submit", args, store, Sandbox(), cfg, chat or main)


def in_review(pid):
    store.project_set(pid, {"status": "review", "review_reason": "done-claimed",
                            "next_check_at": 0, "notified_at": 1})



def review_stint(pid, says):
    """One finished supervision turn that asks for input, as the ledger sees it."""
    row = store.project_get(pid)
    store.project_set(pid, {"status": "running", "next_check_at": 0, "stint_checks": 1})
    chat_id = row["chat_id"]
    seq0 = store.events_last_seq(chat_id)
    if says:
        store.events_append(chat_id, "assistant_message", {"text": says + " [project: needs-input]"})
    eng._finish_project(store.project_get(pid), seq0, threading.Event())
    # the manager "decides": a fresh stint, as project.note would start
    store.project_new_stint(pid, time.time())


def stalled_cards(title):
    return [c for c in cards() if c["title"].startswith("Project stalled") and title in c["title"]]


a = new_project(title="alpha")
review_stint(a["id"], "wrote the portal header")
review_stint(a["id"], "wrote the diary generator")
review_stint(a["id"], "fixed the ledger totals")
row = store.project_get(a["id"])
check("1. the project's report is the worker's own words",
      "ledger totals" in row["last_report"], row["last_report"])
check("2. three stints with different worker words: not a stall",
      row["stall_count"] == 0 and not stalled_cards("alpha"), f"stall={row['stall_count']}")

b = new_project(title="beta")
review_stint(b["id"], "found the bug in the cadence gate")
review_stint(b["id"], None)
r1 = store.project_get(b["id"])
check("3. a stint with no worker words neither adds to nor clears the stall count",
      r1["stall_count"] == 0 and (r1["last_report"] or "").startswith("found the bug"), f"{r1['stall_count']}")

clear_cards()
g = new_project(title="gamma")
for n in range(1, 5):
    review_stint(g["id"], "I am still reading the same file")
    if n == 2:
        two = len(stalled_cards("gamma"))
    if n == 3:
        three = len(stalled_cards("gamma"))
four = stalled_cards("gamma")
store._conn.execute("UPDATE feed_items SET created_at = created_at - 7 * 3600 WHERE title LIKE 'Project stalled%'")
store._conn.commit()
review_stint(g["id"], "I am still reading the same file")
later = stalled_cards("gamma")
check("4. the same words stint after stint: one card, not one per stint; another after six hours",
      two == 1 and three == 1 and len(four) == 1 and len(later) == 2 and "may not be getting anywhere" in four[0]["body"],
      f"after2={two} after3={three} after4={len(four)} later={len(later)}")

clear_cards()
s1 = new_project(title="epsilon")
s2 = new_project(title="zeta")
ok1, _ = tools.execute(uid, "project.stop", {"project_id": s1["id"], "reason": "folded into the zeal.city project: same product"},
                       store, Sandbox(), eng._cfg(uid), main)
ok2, _ = tools.execute(uid, "project.stop", {"project_id": s2["id"]}, store, Sandbox(), eng._cfg(uid), main)
c1 = [c for c in cards() if "epsilon" in c["title"]]
c2 = [c for c in cards() if "zeta" in c["title"]]
check("6. a stop card says why in the agent's words; without a reason it says it gave none",
      ok1 and ok2 and "folded into the zeal.city project" in c1[0]["body"] and "gave no reason" in c2[0]["body"],
      f"{c1[0]['body'][:80]} / {c2[0]['body'][:60]}")
import subprocess  # noqa: E402
r = subprocess.run([sys.executable, "-c",
    "import os; os.environ['TROUBADOUR_SUBAGENT_ENABLED']='true'; import sys; sys.path.insert(0,'');"
    "import agentcore.tools as t;"
    "s=[x for x in t.TOOL_SCHEMAS if x['function']['name']=='project.stop'][0];"
    "print(s['function']['parameters']['required'])"],
    cwd=str(Path(__file__).resolve().parent.parent), capture_output=True, text=True, timeout=30)
check("7. project.stop requires a reason", "reason" in r.stdout, r.stdout.strip() + r.stderr[-80:])

# #310: a supervision turn that produced no assistant text (endpoint down)
# must defer the next check instead of re-emitting an error every tick.
eta = new_project(title="eta")
store.project_set(eta["id"], {"status": "running", "next_check_at": 0})
seq0 = store.events_last_seq(eta["chat_id"])
store.events_append(eta["chat_id"], "error", {"text": "endpoint down, cooling off"})
eng._finish_project(store.project_get(eta["id"]), seq0, threading.Event())
eta_row = store.project_get(eta["id"])
check("8. #310 failed supervision turn (no assistant text) defers next check",
      eta_row["status"] == "running"
      and eta_row["next_check_at"] > time.time() + 60,
      f"next_check_at-now={eta_row['next_check_at'] - time.time():.0f}s")
theta = new_project(title="theta")
store.project_set(theta["id"], {"status": "running", "next_check_at": 0})
seq0 = store.events_last_seq(theta["chat_id"])
store.events_append(theta["chat_id"], "assistant_message",
                    {"text": "Made progress. [project: continue]"})
eng._finish_project(store.project_get(theta["id"]), seq0, threading.Event())
theta_row = store.project_get(theta["id"])
check("9. #310 successful supervision turn still re-checks immediately",
      theta_row["status"] == "running"
      and theta_row["next_check_at"] <= time.time() + 1,
      f"next_check_at-now={theta_row['next_check_at'] - time.time():.0f}s")

import threading  # noqa: E402,F811
failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
