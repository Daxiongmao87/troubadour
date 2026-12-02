"""A project is held to a checklist, and the owner's verdict is kept (issue #7 items 2, 5-8).

Expected values, written before running:

CHECKLIST (project.add criteria, project.submit verdicts)
 1. criteria are stored with their origin; a bare string and an unknown origin
    are the MANAGER's; blank entries and more than 20 are dropped
 2. a project with a checklist cannot be accepted without verdicts: refused,
    the missing criteria named; a "met" with no `how` counts as missing
 3. an owner-stated criterion marked unmet blocks the accept (it is not done)
 4. every criterion graded, one manager-chosen criterion unmet -> accepted; the
    owner's card lists the unmet criterion and the criteria the manager chose
    itself (computed from the stored origins, not from the manager's prose)
 5. an ask with NO owner-origin criterion -> the card says none of the criteria
    is the owner's; a project with an ask and no checklist at all -> the card
    says no checklist was recorded
 6. the independent reader is shown the checklist with origins, and still not
    the manager's summary or its verdicts

STAKEHOLDER REVIEW (the owner decides; the manager only submits)
 7. a submission leaves the project in stakeholder_review, not done, with the
    proposal (summary, not_done, evidence, provenance notes) stored on it
 8. only the owner's own project takes a decision: another account, a live
    project and an unknown decision are refused; "accept" works only from
    stakeholder_review; "changes" needs the owner's words
 9. "changes" (from a submission, or from a project already done: they may
    change their mind) puts it back in review with reason changes-requested,
    their words stored verbatim, the round counted, the stale objection
    cleared, and the manager told them as written
10. the ledger counts awaiting, accepted, accepted as submitted, sent back
11. the HTTP route: 400 for a bad decision or empty changes, 409 for a project
    not waiting on them, 200 otherwise; the list carries the parsed proposal
    and criteria

PROJECTS ARE BODIES OF WORK, NOT TASKS (the owner: the game itself IS the project)
12. the system prompt tells the agent so: a project is the whole game/app/codebase,
    new asks inside it go to project.note (even when done), and it looks first
13. project.add is refused while the account has another live or finished project,
    listing them and naming project.note; separate=true proceeds; stopped or
    failed projects do not count; an account with none is not asked
14. project.note on a DONE project picks it up again with a fresh stint, the
    owner's new words appended to its ask and new criteria to its checklist; a
    cancelled one still takes nothing

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentcore import client, tools  # noqa: E402
from server import acceptance, config, deps  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:170]}")


class Hub:
    def publish(self, *a):
        pass

    def count(self, chat_id):
        return 0


class Sandbox:
    def ensure(self, uid):
        return {}

    def get_takeover(self, uid):
        return False

    def run(self, uid, cmd, stdin=None):
        return {"rc": 0, "out": "ok", "err": ""}


tmp = Path(tempfile.mkdtemp(prefix="tbacc-"))
config.UPLOAD_ROOT = str(tmp / "up")
config.SUBAGENT_MAX = 3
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
    kw.setdefault("max_turns", 40)
    kw.setdefault("budget_chars", 200000)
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



# ------------------------------------------------------------------ CHECKLIST
ok, out = tools.execute(uid, "project.add", {
    "title": "release", "spec": "ship it", "ask": "make this an indie-level release",
    "criteria": [{"text": "has a licence", "origin": "owner"}, "has a CI job",
                 {"text": "  ", "origin": "owner"}, {"text": "has audio", "origin": "whatever"}]},
    store, Sandbox(), eng._cfg(uid), main)
rows = [r for r in store.project_list(uid) if r["title"] == "release"]
crit = json.loads(rows[0]["criteria"]) if rows and rows[0]["criteria"] else []
check("1. criteria stored with origin; bare strings and unknown origins are the manager's; blanks dropped",
      ok and [(c["text"], c["origin"]) for c in crit] == [
          ("has a licence", "owner"), ("has a CI job", "manager"), ("has audio", "manager")], str(crit))
many = acceptance.parse_criteria([f"c{i}" for i in range(40)])
check("1b. at most 20 criteria", len(many) == 20)

p = rows[0]
in_review(p["id"])
seed_turn(p["id"])
ok, out = done(p["id"])
check("2a. a checklist project is refused without verdicts, naming the criteria",
      not ok and "has a licence" in out and store.project_get(p["id"])["status"] == "review", out[:140])
ok, out = done(p["id"], verdicts=[{"n": 1, "verdict": "met", "how": ""}, {"n": 2, "verdict": "met", "how": "cat ci.yml"},
                                  {"n": 3, "verdict": "met", "how": "cat audio.md"}])
check("2b. a 'met' with no how counts as missing", not ok and "has a licence" in out, out[:140])
ok, out = done(p["id"], verdicts=[{"n": 1, "verdict": "unmet"}, {"n": 2, "verdict": "met", "how": "cat ci.yml"},
                                  {"n": 3, "verdict": "met", "how": "cat audio.md"}])
check("3. an owner-stated criterion left unmet blocks the accept",
      not ok and "owner-stated" in out and "has a licence" in out
      and store.project_get(p["id"])["status"] == "review", out[:160])

clear_cards()
READER["says"] = "NONE"
READER["calls"].clear()
seed_turn(p["id"])
ok, out = done(p["id"], verdicts=[{"n": 1, "verdict": "met", "how": "cat report.md"},
                                  {"n": 2, "verdict": "unmet"},
                                  {"n": 3, "verdict": "met", "how": "cat report.md"}])
card = [c for c in cards() if c["title"].startswith("Ready for your review")]
body = card[0]["body"] if card else ""
check("4. all graded, a manager criterion unmet -> accepted; the card names it and the criteria the manager chose",
      ok and store.project_get(p["id"])["status"] == "stakeholder_review"
      and "Criteria left unmet: has a CI job" in body
      and "chose itself" in body and "has a CI job" in body and "has audio" in body
      and "has a licence" not in body.split("chose itself")[1], body[:260])
reader_body = READER["calls"][0][1]["content"] if READER["calls"] else ""
check("6. the reader saw the checklist with origins, and not the summary or the verdicts",
      "[owner] has a licence" in reader_body and "[manager] has a CI job" in reader_body
      and "SUMMARY-MARKER" not in reader_body and "cat ci.yml" not in reader_body, reader_body[:200])

# an ask, with a checklist none of which is the owner's
q = store.project_add(uid, "all mine", "x", time.time(), 40, 200000, manager_chat_id=main,
                      ask="make it feel finished", criteria=[{"text": "has a menu", "origin": "manager"}])
in_review(q["id"])
seed_turn(q["id"])
clear_cards()
ok, out = done(q["id"], verdicts=[{"n": 1, "verdict": "met", "how": "cat report.md"}])
body = ([c for c in cards() if c["title"].startswith("Ready for your review")] or [{"body": ""}])[0]["body"]
check("5a. an ask with no owner-origin criterion: the card says none is the owner's",
      ok and "None of the criteria is one you stated" in body, body[:200])
r = new_project(title="no list", ask="do the whole thing")
in_review(r["id"])
seed_turn(r["id"])
clear_cards()
ok, out = done(r["id"])
body = ([c for c in cards() if c["title"].startswith("Ready for your review")] or [{"body": ""}])[0]["body"]
check("5b. an ask with no checklist at all: the card says no checklist was recorded",
      ok and "No checklist was recorded" in body, body[:200])

# ------------------------------------------------------------------ STAKEHOLDER REVIEW
prop = json.loads(store.project_get(p["id"])["proposal"] or "{}")
check("7. a submission waits for the stakeholder, with the proposal stored",
      store.project_get(p["id"])["status"] == "stakeholder_review"
      and not store.project_get(p["id"])["finished_at"]
      and prop.get("not_done") and prop.get("evidence") == ["cat report.md"]
      and any("chose itself" in n for n in prop.get("notes", [])), str(prop)[:200])
other = store.create_user("other@e.dev", "pass-123")
live = new_project(title="still going")
check("8a. a live project takes no decision", store.project_decide(uid, live["id"], "accept", "", time.time()) is None)
check("8b. another account cannot decide", store.project_decide(other, p["id"], "accept", "", time.time()) is None)
try:
    store.project_decide(uid, p["id"], "great", "", time.time())
    bad = False
except Exception:  # noqa: BLE001
    bad = True
check("8c. an unknown decision is refused", bad)
acc = store.project_decide(uid, p["id"], "accept", "", time.time())
check("8d. the owner's accept makes a submitted project done",
      acc and acc["status"] == "done" and acc["finished_at"])
check("8e. accept works only from stakeholder_review: a done project cannot be accepted again",
      store.project_decide(uid, p["id"], "accept", "", time.time()) is None)

store.project_set(r["id"], {"audit_objection": "stale"})
before = len(REQUESTS)
row = eng.project_decide(uid, r["id"], "changes", "Also add a licence; I changed my mind about the scope.")
idle(main)
after = store.project_get(r["id"])
told = [m for reqs in REQUESTS[before:] for m in reqs
        if "asked for changes" in str(m.get("content")) and "I changed my mind about the scope" in str(m.get("content"))]
check("9a. changes from a submission: back in review, their words kept, round counted, manager told as written",
      row and after["status"] == "review" and after["review_reason"] == "changes-requested"
      and after["stakeholder_note"].startswith("Also add a licence") and after["review_rounds"] == 1
      and not after["audit_objection"] and told, f"{after['status']} {after['review_reason']} told={len(told)}")
done_row = store.project_get(p["id"])
back = eng.project_decide(uid, p["id"], "changes", "On reflection I want audio too.")
check("9b. changes from a project already DONE: they may change their mind",
      back and back["status"] == "review" and back["review_rounds"] == 1, str(back and back["status"]))

led = store.project_ledger(uid)
check("10. the ledger counts awaiting, accepted, accepted as submitted and sent back",
      led["needed_changes"] == 2 and led["accepted"] == 0 and led["awaiting"] >= 1, str(led))

# ------------------------------------------------------------------ PROJECTS ARE BODIES OF WORK
from agentcore import prompts  # noqa: E402

tools.SUBAGENT_ENABLED = True
sysmsg = str(prompts.system(uid, store))
check("12. the prompt says a project is the whole body of work and new asks go to project.note",
      "The game itself IS the project" in sysmsg and "project.note" in sysmsg and "never one task" in sysmsg,
      sysmsg[sysmsg.find("A project is") : sysmsg.find("A project is") + 120] if "A project is" in sysmsg else "missing")
fresh = store.create_user("fresh@e.dev", "pass-123")
store.settings_put(fresh, {"base_url": "http://f/v1", "api_key": "k", "model": "m", "context_window": 24000})
fcfg = dict(eng._cfg(fresh))
fmain = store.assistant_chat(fresh)
first_ok, _ = tools.execute(fresh, "project.add", {"title": "the game", "spec": "make it"}, store, Sandbox(), fcfg, fmain)
second_ok, second_out = tools.execute(fresh, "project.add", {"title": "multiplayer for the game", "spec": "add netcode"},
                                      store, Sandbox(), fcfg, fmain)
forced_ok, _ = tools.execute(fresh, "project.add", {"title": "a different thing", "spec": "unrelated", "separate": True},
                             store, Sandbox(), fcfg, fmain)
game = [r for r in store.project_list(fresh) if r["title"] == "the game"][0]
store.project_set(game["id"], {"status": "cancelled"})
for r in store.project_list(fresh):
    if r["title"] == "a different thing":
        store.project_set(r["id"], {"status": "failed"})
after_ok, _ = tools.execute(fresh, "project.add", {"title": "third", "spec": "x"}, store, Sandbox(), fcfg, fmain)
check("13. project.add: none yet -> fine; another exists -> refused with the list and project.note; "
      "separate=true proceeds; stopped/failed ones do not count",
      first_ok and not second_ok and "the game" in second_out and "project.note" in second_out
      and forced_ok and after_ok, second_out[:200])
done_p = new_project(title="the whole game")
store.project_set(done_p["id"], {"status": "done", "finished_at": time.time()})
ok, out = eng.project_note(store.project_get(done_p["id"]), "the owner wants multiplayer", None, None,
                           ask_more="Also add multiplayer",
                           criteria=[{"text": "two players can join", "origin": "owner"}])
row = store.project_get(done_p["id"])
check("14a. a note on a DONE project picks it up again: fresh stint, ask appended, criteria added",
      ok and row["status"] == "queued" and row["stint"] == 2 and not row["finished_at"]
      and "Also add multiplayer" in row["ask"] and "two players can join" in row["criteria"], f"{out} {row['status']}")
store.project_set(done_p["id"], {"status": "cancelled"})
ok, out = eng.project_note(store.project_get(done_p["id"]), "more", None, None)
check("14b. a cancelled project takes nothing", not ok and "cancelled" in out, out)

# ------------------------------------------------------------------ ROUTE
import requests  # noqa: E402
import subprocess  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("TB_PORT", "18979"))
BASE = f"http://127.0.0.1:{PORT}"
srv_env = dict(os.environ, TROUBADOUR_PORT=str(PORT), TROUBADOUR_DB_PATH=str(tmp / "srv.db"),
               TROUBADOUR_ENV_FILE="", TROUBADOUR_CRON_ENABLED="false", TROUBADOUR_NIGHTLY_ENABLED="false",
               TROUBADOUR_UPLOAD_ROOT=str(tmp / "srvup"), TROUBADOUR_SANDBOX_ROOT=str(tmp / "srvsand"),
               TROUBADOUR_DISK_FLOOR_GB="1", DISK_FLOOR_GB="1")
srv = subprocess.Popen([sys.executable, "-m", "server.main"], cwd=str(ROOT), env=srv_env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    sys.path.insert(0, str(ROOT / "tests"))
    from _boot import wait_up  # noqa: E402
    wait_up(PORT)
    s = requests.Session()
    s.post(f"{BASE}/api/register", json={"email": "r@e.dev", "password": "pass-123"}, timeout=10).raise_for_status()
    srv_store = Store(str(tmp / "srv.db"))
    rid = srv_store._conn.execute("SELECT id FROM users WHERE email='r@e.dev'").fetchone()[0]
    sub_p = srv_store.project_add(rid, "d", "s", time.time(), 5, 1000)
    srv_store.project_submit(sub_p["id"], {"summary": "made it", "not_done": "nothing much", "evidence": ["ls"], "notes": []}, time.time())
    live_p = srv_store.project_add(rid, "l", "s", time.time(), 5, 1000)
    d = lambda pid, **b: s.post(f"{BASE}/api/projects/{pid}/decision", json=b, timeout=10)  # noqa: E731
    r1 = d(sub_p["id"], decision="nope")
    r2 = d(sub_p["id"], decision="changes", note="  ")
    r3 = d(live_p["id"], decision="accept")
    lst = s.get(f"{BASE}/api/projects", timeout=10).json()
    mine = [x for x in lst if x["id"] == sub_p["id"]][0]
    r4 = d(sub_p["id"], decision="accept")
    led = s.get(f"{BASE}/api/projects/ledger", timeout=10).json()
    check("11. the route: 400 bad decision, 400 empty changes, 409 not waiting, 200 accept; list carries the proposal",
          (r1.status_code, r2.status_code, r3.status_code, r4.status_code) == (400, 400, 409, 200)
          and mine["proposal"]["not_done"] == "nothing much" and isinstance(mine["criteria"], list)
          and led["accepted"] == 1 and led["as_submitted"] == 1,
          f"{r1.status_code} {r2.status_code} {r3.status_code} {r4.status_code} {led}")
finally:
    srv.terminate()
    try:
        srv.wait(timeout=10)
    except subprocess.TimeoutExpired:
        srv.kill()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
