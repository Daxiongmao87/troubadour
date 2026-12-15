"""gh #12 + gh #11: a failing scheduled task is reported, and the agent can see,
cancel, expire and one-off its tasks; the server answers a health probe.

Live, 2026-11-30: cron 1 (an account with no model set) had 126 runs, 126
errors over 5.5 days, still active, firing hourly, nobody told. The agent could
add a task but not list, cancel or expire one, so a wake-up task fired forever.

Expected values, written before running:

FAILURES (gh #12)
 1. a task on an account with no model is NOT submitted: the run is recorded
    'misconfigured' and the chat gets no turn
 2. a failing task keeps its own schedule: interval 60 -> every wait is 60 s,
    never doubled
 3. it is never turned off: after 8 failures in a row it is still active,
    failures = 8, last_status 'misconfigured'
 4. the owner is told exactly once, on the first failure; the notice does not
    land in the Feed tab (notifications are not Feed content)
 5. a failing task's error outcomes count the same way, and one success
    resets the count to 0 (and last_status to 'ok')

ONE-OFF AND EXPIRY (gh #11)
 8. a once task that came due while the server was down fires the first
    time the loop runs, then is off and does not fire again
 9. expires in the past is refused; a future expires is stored
10. agent tools: cron.add once / expires_in; cron.list shows schedule, on/off,
    failures, last outcome, expiry; cron.cancel deletes; classes list=read,
    add/cancel=write

HEALTH (gh #11)
11. GET /healthz is 200 {"ok": true, "store": "ok"} without a session

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Temp DB; no LLM.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="tbcronf-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(TMP / "d.db"),
                  TROUBADOUR_SANDBOX_ROOT=str(TMP / "sand"), TROUBADOUR_UPLOAD_ROOT=str(TMP / "up"),
                  TROUBADOUR_CRON_TICK_S="1")
from agentcore import tools  # noqa: E402
from server import config, deps  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


store, eng = deps.store, deps.engine
SUBMITS: list = []
real_submit = eng.submit_user_message


def counting_submit(*a, **kw):
    SUBMITS.append(a)


eng.submit_user_message = counting_submit


def row(uid, cid):
    return next(c for c in store.cron_list(uid) if c["id"] == cid)


def notices(uid):
    return [r["title"] for r in store.feed_list(uid, after_id=0)
            if r["title"].startswith("Scheduled task")]


# 1-4: an account with no model
uid = store.create_user("cronf@x.io", "pass-123")
chat = store.assistant_chat(uid)
cid = store.cron_add(uid, "check the build", "60")
waits = []
for i in range(8):
    r = row(uid, cid)
    store.cron_mark_run(cid, "60")              # what cron_loop does first
    eng.fire_cron(uid, r)
    waits.append(round(row(uid, cid)["next_run"] - time.time()))
runs = store.cron_runs(uid, cid, limit=50)
user_turns = [e for e in store.events_after(chat, 0) if e.get("type") == "user_message"]
check("1. no model: nothing submitted, runs recorded 'misconfigured'",
      not SUBMITS and not user_turns and runs and all(x["status"] == "misconfigured" for x in runs),
      f"submits={len(SUBMITS)} statuses={[x['status'] for x in runs]}")
check("2. a failing task keeps its schedule: every wait is the interval",
      len(waits) == 8 and all(abs(w - 60) <= 2 for w in waits), waits)
r = row(uid, cid)
check("3. 8 failures in a row: still on, failures counted", r["active"] == 1 and r["failures"] == 8
      and r["last_status"] == "misconfigured" and len(runs) == 8, dict(r))
n = notices(uid)
content = [x["title"] for x in store.feed_list(uid, content_only=True)]
check("4. told exactly once (first failure), not in the Feed tab",
      n == ["Scheduled task failed"]
      and not any(t.startswith("Scheduled task") for t in content), n)

# 5: errors count; a success resets
uid2 = store.create_user("cronf2@x.io", "pass-123")
store.settings_put(uid2, {"base_url": "http://127.0.0.1:9/v1", "model": "m"})
cid2 = store.cron_add(uid2, "summarize", "3600")
chat2 = store.assistant_chat(uid2)
for st in ("error", "error"):
    eng._finish_cron(uid2, row(uid2, cid2), store.cron_run_start(cid2, uid2), st)
mid = dict(row(uid2, cid2))
SUBMITS.clear()


def scripted_turn(user_id, chat_id, text, source="engine", label=None, **kw):
    # Preserve the exact submission metadata used to identify this run.
    store.events_append(chat_id, "user_message", {"text": text, "source": source,
                                                  "label": label, "note": kw["note"]})
    store.events_append(chat_id, "assistant_message", {"text": "Build is green. [verified]"})


eng.submit_user_message = scripted_turn
eng.fire_cron(uid2, row(uid2, cid2))
deadline = time.time() + 10
while row(uid2, cid2)["last_status"] != "ok" and time.time() < deadline:
    time.sleep(0.1)
after = dict(row(uid2, cid2))
check("5. errors count; one success resets to 0",
      mid["failures"] == 2 and mid["last_status"] == "error"
      and after["failures"] == 0 and after["last_status"] == "ok", f"{mid} -> {after}")
eng.submit_user_message = counting_submit

# 8: a once task that came due during downtime
uid3 = store.create_user("cronf3@x.io", "pass-123")
store.settings_put(uid3, {"base_url": "http://127.0.0.1:9/v1", "model": "m"})
cid5 = store.cron_add(uid3, "resume the deploy check", "60", once=True)
store._conn.execute("UPDATE crons SET next_run = ? WHERE id = ?", (time.time() - 3600, cid5))
store._conn.commit()
SUBMITS.clear()
config.CRON_ENABLED = True
stop = threading.Event()
th = threading.Thread(target=eng.cron_loop, args=(stop,), daemon=True)
th.start()
time.sleep(3.5)
stop.set()
th.join(5)
fired = [a for a in SUBMITS if a[0] == uid3]
check("8. a once task due during downtime fires once, then is off",
      len(fired) == 1 and row(uid3, cid5)["active"] == 0 and row(uid3, cid5)["once"] == 1,
      f"fired={len(fired)} row={dict(row(uid3, cid5))}")

# 9: expires
try:
    store.cron_add(uid3, "x", "60", expires=time.time() - 5)
    past = False
except Exception as exc:  # noqa: BLE001
    past = "future" in str(exc)
cid6 = store.cron_add(uid3, "y", "60", expires=time.time() + 600)
check("9. a past expiry is refused; a future one is stored",
      past and row(uid3, cid6)["expires"] > time.time())


# 10: tools
def run(name, args):
    return tools.execute(uid3, name, args, store, None, {"sandbox_root": str(TMP / "sand")}, 1)


ok_a, out_a = run("cron.add", {"prompt": "wake up and resume", "cron": "120", "once": True})
ok_e, out_e = run("cron.add", {"prompt": "temporary watch", "cron": "300", "expires_in": 3600})
ok_l, out_l = run("cron.list", {})
gone_id = int(out_e.split()[1])
ok_c, out_c = run("cron.cancel", {"id": gone_id})
ok_l2, out_l2 = run("cron.list", {})
check("10. tools: add once / expires_in, list shows state, cancel deletes, classes",
      ok_a and "runs once" in out_a and ok_e and "expires" in out_e
      and "once, after 120" in out_l and "every 300" in out_l and "expires" in out_l and "OFF" in out_l
      and ok_c and "temporary watch" not in out_l2
      and tools.TOOL_CLASS["cron.list"] == "read"
      and tools.TOOL_CLASS["cron.add"] == tools.TOOL_CLASS["cron.cancel"] == "write",
      out_l[:300])

# 11: health
from fastapi.testclient import TestClient  # noqa: E402
from server.app import create_app  # noqa: E402

with TestClient(create_app()) as cl:
    h = cl.get("/healthz")
check("11. /healthz answers without a session, checking the store",
      h.status_code == 200 and h.json() == {"ok": True, "store": "ok"}, f"{h.status_code} {h.text}")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
