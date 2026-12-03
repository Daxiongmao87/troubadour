"""Accepting a project has to be earned, and background work reaches a person.

Expected values, written before running (they come from the owner's issues
#7 "project.submit is a rubber stamp" and #8 "notify by judgement"):

SUBMIT (server/acceptance.py + supervisor.project_submit)
 1. no not_done                      -> refused, project stays in review
 2. no evidence                      -> refused
 3. evidence only in the WORKER's transcript, or only before the latest
    Project report                   -> refused, naming the missing check
 4. an independent reader that objects refuses the FIRST accept with the
    objection verbatim, recorded on the project; the second goes through
    and the Feed card carries the open objection
 5. the reader is shown the ask, the spec and the checks' output, and NOT the
    manager's summary
 6. a reader that cannot run does not make a project impossible to close
 7. an accepted project posts ONE important card, in the manager's chat, with
    "Not done:" and the evidence; it survives the owner's "only important" dial

TELLING THE PERSON (the deterministic floor + the agent's own verdict)
 8. needs-input        -> an important card in the manager's chat
 9. a routine cap      -> NO card while someone watches the manager's chat (the
    manager decides); ONE "Project update" card when nobody does, and no
    second card on top of a needs-input/overrun/stall one
10. a stint budget overrun >= 2x -> a card with both numbers
11. the same report two stints in a row -> a "stalled" card, not after one
12. the manager stopping a project -> a card; the owner stopping it -> none
13. inside quiet hours a card is held (deliver_at), not dropped
14. a background turn ending "[notify: urgent]" -> an important card;
    "[notify: none]" -> nothing; "[notify: feed]" -> a card only under the
    "all" dial; the card text carries no verdict line; the model was told the
    convention; the stored prompt text is unchanged
15. a background turn that errors always tells the person
16. a scheduled task: none -> no digest, urgent -> an important one

ARCHIVE (#4)
17. a finished project can be archived: off the list, on the archived list,
    restorable; a live one refuses

HEARTBEAT
18. the heartbeat model is sent the account's projects and its notes are
    important, so "only important" keeps them

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Pure store +
engine + scripted client; no network, no browser, no server.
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
from server import acceptance, account_jobs, config, deps, heartbeat  # noqa: E402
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
ATTENTION = {"verdict": {"notify": False}, "calls": []}
REQUESTS: list[list[dict]] = []


def fake_chat(cfg, messages, tools=None, on_delta=None, **kw):
    sysmsg = str(messages[0].get("content"))
    if not tools:
        if "Decide whether the owner needs an update" in sysmsg:
            ATTENTION["calls"].append((cfg, messages, tools, kw))
            return {"content": json.dumps(ATTENTION["verdict"])}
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


# ------------------------------------------------------------------ ACCEPT
p = new_project(ask="Make this an indie-level release")
in_review(p["id"])
seed_turn(p["id"])
ok, out = done(p["id"], not_done="")
check("1. no not_done: refused, still in review",
      not ok and "not_done" in out and store.project_get(p["id"])["status"] == "review", out[:80])
ok, out = done(p["id"], evidence=[])
check("2. no evidence: refused", not ok and "evidence" in out, out[:80])

seed_turn(p["id"], cmd="render_proof.sh", chat=p["chat_id"], report=False)       # worker ran it
ok, out = done(p["id"], evidence=["render_proof.sh"])
check("3a. a check only in the WORKER's transcript does not count",
      not ok and "render_proof.sh" in out and store.project_get(p["id"])["status"] == "review", out[:100])
seed_turn(p["id"], cmd="old_check.sh")                          # an earlier turn...
store.events_append(main, "user_message", {"text": f'Project {p["id"]} "x" is waiting for your decision',
                                           "source": "engine", "label": "Project report"})   # ...then a new report
ok, out = done(p["id"], evidence=["old_check.sh"])
check("3b. a check from before the latest report does not count", not ok and "old_check.sh" in out, out[:100])

seed_turn(p["id"], cmd="cat report.md")
READER["says"] = "The ask says 'indie-level release' but nothing shown covers a licence."
READER["calls"].clear()
ok, out = done(p["id"])
row = store.project_get(p["id"])
check("4a. a reader's objection refuses the first accept, verbatim",
      not ok and "licence" in out and row["status"] == "review" and "licence" in (row["audit_objection"] or ""),
      out[:120])
msgs = READER["calls"][0]
body = msgs[1]["content"]
check("5. the reader saw the ask, the spec and the output - not the summary",
      "indie-level release" in body and "parts one and two" in body and "214 words" in body
      and "SUMMARY-MARKER" not in body, body[:160])
clear_cards()
seed_turn(p["id"], cmd="cat report.md")
ok, out = done(p["id"])
row = store.project_get(p["id"])
card = [c for c in cards() if c["title"].startswith("Ready for your review")]
check("4b. the second submission goes through, with the objection recorded on the card",
      ok and row["status"] == "stakeholder_review" and card and "objection" in card[0]["body"].lower()
      and "licence" in card[0]["body"], out[:100])
check("7. the submission posts ONE important card in the manager's chat, with Not done and evidence",
      len(card) == 1 and card[0]["important"] == 1 and card[0]["chat_id"] == main
      and "Not done:" in card[0]["body"] and "Evidence: cat report.md" in card[0]["body"], str(card)[:200])
check("7b. ... and it survives the dial's 'only important'", len(cards()) >= 1)
clear_cards()
accepted = eng.project_decide(uid, p["id"], "accept")
c = cards()
check("7c. acceptance reaches the originating chat with an important update",
      accepted and accepted["status"] == "done" and len(c) == 1
      and c[0]["title"].startswith("Project accepted") and c[0]["chat_id"] == main
      and c[0]["important"] == 1, str(c)[:160])

q = new_project(title="second")
in_review(q["id"])
READER["says"], READER["raise"] = "NONE", True
seed_turn(q["id"])
ok, out = done(q["id"])
READER["raise"] = False
check("6. an unreachable reader does not make a project impossible to close",
      ok and "could not run" in [c for c in cards() if "second" in c["title"]][0]["body"])

audit = new_project(title="review proof", criteria=[{"origin": "owner", "text": "Find two sections"}])
in_review(audit["id"])
seed_turn(audit["id"])
READER["says"] = "NONE"
grades = [{"n": 1, "verdict": "met", "how": "cat report.md shows both sections"}]
store.events_append(main, "user_message", {"text": "Review the newly changed file"})
ok, _ = done(audit["id"], verdicts=grades)
check("#23 a later manager turn cannot reuse checks from the old project report", not ok)
seed_turn(audit["id"], report=False)
ok, _ = done(audit["id"], verdicts=grades)
proposal = json.loads(store.project_get(audit["id"])["proposal"] or "{}")
check("#23 the submitted proposal keeps every graded clause and its evidence mapping",
      ok and proposal.get("verdicts") == [{"text": "Find two sections", "origin": "owner",
                                           "verdict": "met", "how": "cat report.md shows both sections"}])
check("#23 the submitted proposal contains the check's real bounded output",
      any("cat report.md" in item["cmd"] and "214 words, 2 sections" in item["out"]
          for item in proposal.get("evidence_detail", [])))
samples = [{"name": "shell", "args": f"check {i}", "ok": True, "output": "x" * 1500} for i in range(10)]
detail = acceptance.evidence_detail(samples)
check("#23 the proof snapshot uses the auditor's per-check and total output limits",
      sum(len(item["out"]) for item in detail) == acceptance.OUT_TOTAL
      and len(detail[0]["out"]) == acceptance.OUT_EACH and all(item["truncated"] for item in detail))

# ------------------------------------------------------------------ TELLING THE PERSON
clear_cards()
WORKER["says"] = "I need the file path. [project: needs-input]"
n = new_project(title="needs a path")
eng._project_tick(store.project_get(n["id"]))
wait_for(lambda: store.project_get(n["id"])["status"] == "review")
idle(main, n["chat_id"])
c = [x for x in cards() if "needs a path" in x["title"]]
check("8. needs-input reaches the person: important, in the manager's chat",
      len(c) == 1 and c[0]["important"] == 1 and c[0]["chat_id"] == main
      and c[0]["title"].startswith("Project needs you"), str(c)[:160])

clear_cards()
WORKER["says"] = "kept going. [project: continue]"
Hub.VIEWERS = {main}
r = new_project(title="routine", max_turns=1)
eng._project_tick(store.project_get(r["id"]))
wait_for(lambda: store.project_get(r["id"])["status"] == "review")
idle(main, r["chat_id"])
check("9a. a routine cap with someone watching the originating chat stays silent",
      not [x for x in cards() if "routine" in x["title"]], str(cards())[:120])
Hub.VIEWERS = set()
clear_cards()
r2 = new_project(title="away", max_turns=1)
eng._project_tick(store.project_get(r2["id"]))
wait_for(lambda: store.project_get(r2["id"])["status"] == "review")
idle(main, r2["chat_id"])
c = [x for x in cards() if "away" in x["title"]]
check("9b. the same transition with nobody watching: ONE Project update card, in the manager's chat",
      len(c) == 1 and c[0]["title"].startswith("Project update") and c[0]["chat_id"] == main
      and "stint cap" in c[0]["body"], str(c)[:200])
clear_cards()
o0 = new_project(title="away and overran", budget_chars=30000)
store.project_set(o0["id"], {"stint_chars": 99000, "review_reason": "cap", "status": "review"})
eng._announce_review(store.project_get(o0["id"]))
c = [x for x in cards() if "away and overran" in x["title"]]
check("9c. an overrun card is not doubled by the update card", len(c) == 1 and "overran" in c[0]["title"], str(c)[:160])
check("9d. the deterministic floor and live originating chat skip the extra decision",
      not ATTENTION["calls"])

clear_cards()
milestone = new_project(title="import milestone")
store.project_set(milestone["id"], {"review_reason": "done-claimed", "status": "review",
                                    "last_report": "Browser import passed with all 40 records."})
milestone = store.project_get(milestone["id"])
Hub.VIEWERS = {milestone["chat_id"]}
ATTENTION["verdict"] = {"notify": True, "important": True, "target": "manager",
                         "text": "The 40-record browser import passed."}
eng._announce_review(milestone)
wait_for(lambda: not account_jobs.running(f"project-attention:{milestone['id']}", uid))
c = cards()
call = ATTENTION["calls"][0] if ATTENTION["calls"] else None
check("9e. a tool-free decision can send a milestone to the unwatched originating chat",
      # #42: replaced the old hardcoded max_tokens==150 assertion; arbitrary low
      # output caps starved reasoning models before emitting JSON.
      call and call[0]["_single_attempt"] and not call[2] and call[3].get("max_tokens") is None
      and "40 records" in call[1][1]["content"]
      and len(c) == 1 and c[0]["important"] == 1 and c[0]["chat_id"] == main
      and c[0]["body"] == "The 40-record browser import passed.", str(c)[:160])
clear_cards()
ATTENTION["verdict"]["target"] = "unrelated"
eng._consider_project_update(milestone, main)
check("9f. an unrecognized target from the model produces no update", not cards())
Hub.VIEWERS = set()

clear_cards()
o = new_project(title="overran", budget_chars=30000)
store.project_set(o["id"], {"stint_chars": 99000, "review_reason": "cap", "status": "review"})
eng._announce_review(store.project_get(o["id"]))
c = [x for x in cards() if "overran" in x["title"]]
check("10. a 3.3x overrun tells the person, with both numbers",
      len(c) == 1 and "99000" in c[0]["body"] and "30000" in c[0]["body"] and c[0]["important"] == 1,
      str(c)[:160])

clear_cards()
WORKER["says"] = "Same report again. [project: continue]"
s1 = new_project(title="stalling", max_turns=1)
eng._project_tick(store.project_get(s1["id"]))
wait_for(lambda: store.project_get(s1["id"])["status"] == "review")
idle(main, s1["chat_id"])
after_one = [x for x in cards() if "stalled" in x["title"].lower()]
ok, _ = tools.execute(uid, "project.note", {"project_id": s1["id"], "note": "keep going", "max_turns": 1},
                      store, Sandbox(), eng._cfg(uid), main)
eng._project_tick(store.project_get(s1["id"]))
wait_for(lambda: store.project_get(s1["id"])["status"] == "review"
         and store.project_get(s1["id"])["stint"] == 2)
idle(main, s1["chat_id"])
c = [x for x in cards() if "stalled" in x["title"].lower()]
check("11. the same report two stints in a row is a stall; one is not",
      not after_one and len(c) == 1 and c[0]["important"] == 1, f"after_one={after_one} cards={c}")

clear_cards()
m = new_project(title="manager stops")
ok, _ = tools.execute(uid, "project.stop", {"project_id": m["id"]}, store, Sandbox(), eng._cfg(uid), main)
by_manager = [x for x in cards() if "manager stops" in x["title"]]
u = new_project(title="owner stops")
eng.project_stop(store.project_get(u["id"]), by="user")
by_owner = [x for x in cards() if "owner stops" in x["title"]]
check("12. the manager stopping tells the person; the owner stopping does not",
      ok and len(by_manager) == 1 and not by_owner, f"{by_manager} {by_owner}")

clear_cards()
store.settings_put(uid, {"quiet_hours": {"on": True, "start": "00:00", "end": "23:59"}})
eng.notify_human(uid, "held card", "x", chat_id=main)
held = [x for x in cards() if x["title"] == "held card"]
store.settings_put(uid, {"quiet_hours": {"on": False, "start": "01:00", "end": "05:00"}})
check("13. inside quiet hours a card is held, not dropped",
      len(held) == 1 and held[0]["deliver_at"] and held[0]["deliver_at"] > time.time(), str(held)[:120])

# ------------------------------------------------------------------ NOTIFY VERDICT
def background(text, dial_value="only-important"):
    clear_cards()
    dial(dial_value)
    BACKGROUND["says"] = text
    REQUESTS.clear()
    eng.submit_user_message(uid, main, "check on the build", source="engine", label="Check-in")
    idle(main)
    time.sleep(0.4)
    return cards()


from server.notify_verdict import parse  # noqa: E402
check("14-. the verdict parses on its own line and at the end of a sentence, last one wins",
      parse("Done.\n[notify: feed]") == ("feed", "Done.")
      and parse("Done. [notify: none]") == ("none", "Done.")
      and parse("[notify: none] x\nreal. [notify: urgent]")[0] == "urgent"
      and parse("no verdict here") == (None, "no verdict here"))
c = background("Build is red, 3 failing. [notify: urgent]")
check("14a. [notify: urgent] -> an important card, verdict line stripped",
      len(c) == 1 and c[0]["important"] == 1 and "notify" not in c[0]["body"] and "Build is red" in c[0]["body"],
      str(c)[:160])
sent = "\n".join(str(m.get("content")) for m in REQUESTS[0] if m.get("role") == "user")
stored = [e for e in store.events_after(main, 0) if e["type"] == "user_message"
          and (e["payload"] or {}).get("label") == "Check-in"][-1]["payload"]
check("14b. the model was told the convention; the stored prompt text is unchanged",
      "[notify: urgent]" in sent and stored["text"] == "check on the build" and "[notify:" in stored["note"])
check("14c. [notify: none] -> nothing", background("Nothing to report. [notify: none]") == [])
check("14d. [notify: feed] -> no card under 'only important'",
      background("A pleasant update. [notify: feed]") == [])
c = background("A pleasant update. [notify: feed]", dial_value="all")
check("14e. ... and a card under 'all'", len(c) == 1 and c[0]["important"] == 0)
dial("only-important")

clear_cards()
BACKGROUND["says"] = "__error__"
eng.submit_user_message(uid, main, "check on the build", source="engine", label="Check-in")
idle(main)
time.sleep(0.4)
c = cards()
check("15. a background turn that errors always tells the person",
      len(c) == 1 and c[0]["important"] == 1 and "failed" in c[0]["title"], str(c)[:140])
BACKGROUND["says"] = "ok. [notify: none]"

for verdict, expect_cards, label in (("none", 0, "16a. a scheduled task saying none posts no digest"),
                                     ("urgent", 1, "16b. ... saying urgent posts an important one")):
    clear_cards()
    BACKGROUND["says"] = f"Backup finished. [notify: {verdict}]"
    cid = store.cron_add(uid, "run the backup", "03:00")
    eng.fire_cron(uid, dict(store._conn.execute("SELECT * FROM crons WHERE id = ?", (cid,)).fetchone()))
    idle(main)
    time.sleep(1.5)
    c = cards()
    check(label, len(c) == expect_cards and (expect_cards == 0 or c[0]["important"] == 1), str(c)[:120])

# ------------------------------------------------------------------ ARCHIVE
a = new_project(title="to archive")
b = store.project_archive(uid, a["id"])
check("17a. a live project cannot be archived", b is None)
store.project_set(a["id"], {"status": "done", "finished_at": time.time()})
ok, out = tools.execute(uid, "project.archive", {"project_id": a["id"]}, store, Sandbox(), eng._cfg(uid), main)
on_list = [r["id"] for r in store.project_list(uid)]
on_archive = [r["id"] for r in store.project_list(uid, archived=True)]
check("17b. a finished project archives: off the list, on the archive",
      ok and a["id"] not in on_list and a["id"] in on_archive, out)
ok, out = tools.execute(uid, "project.archive", {"project_id": a["id"], "restore": True}, store,
                        Sandbox(), eng._cfg(uid), main)
check("17c. restore brings it back", ok and a["id"] in [r["id"] for r in store.project_list(uid)])

# ------------------------------------------------------------------ HEARTBEAT
clear_cards()
store.memory_write(uid, "HEARTBEAT", "# Heartbeat\n\n## Checks\nIs any project waiting on me?\n")
seen = []


def hb_chat(cfg, messages, tools=None, **kw):
    seen.append(messages)
    return {"content": json.dumps({"notes": [{"i": 1, "text": "Project 'needs a path' is waiting."}]}),
            "reasoning": None, "tool_calls": [], "usage": {}}


client.chat = hb_chat
dial("only-important")
added = heartbeat.tick(store, eng, uid, store.settings_get(uid))
payload = json.loads(seen[0][1]["content"])
titles = [pr["title"] for pr in payload["account"]["projects"]]
c = cards()
check("18a. the heartbeat model is sent the account's projects",
      "needs a path" in titles and "recent_feed" in payload["account"], str(titles)[:100])
check("18b. its note is important, so 'only important' keeps it",
      added == 1 and len(c) == 1 and c[0]["important"] == 1, str(c)[:100])

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
