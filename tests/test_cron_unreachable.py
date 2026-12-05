"""gh #90: a transient model-endpoint outage must not disable scheduled tasks,
cron runs must always close, and the disable card must name the task.

Expected values, written before running:

CLASSIFIER (agentcore.errtext.is_endpoint_down)
 1. explain() output for cooling-off / 502 / 429 is endpoint-down;
    401, a sandbox failure, and a generic turn failure are not.

UNREACHABLE (defect 1)
 2. five consecutive endpoint-down outcomes leave the task enabled,
    failures 0, last_status 'unreachable', next run backed off, and
    nobody is told to fix a task that is not broken; five consecutive
    genuine errors after that still disable it.
 3. end to end: a cron turn that dies with an endpoint-down error event
    closes its run row 'unreachable' with finished_at set, leaves the
    task enabled with failures 0, and sends no failure notice; a turn
    that dies with a genuine error closes 'error', counts one failure,
    and its first-failure notice names the task id and the error text.

RUNS CLOSE (defect 2, acceptance 2)
 4. after a completed run, cron_runs.status is ok/silent/error/timeout
    and finished_at is non-NULL — asserted for ok, error and unreachable
    turns, and for a stale row closed by the sweep.
 5. the sweep closes a 'running' row older than the threshold as
    'timeout' without touching the task's failure count, and leaves a
    fresh running row alone.
 6. a submit that raises closes the run row 'error' instead of leaving
    it 'running' forever.

DISABLE CARD (defect 3, acceptance 3)
 7. the turned-off notice names the task id and carries the last error
    text, and the task name is cut at a word boundary, never mid-word.

Script-style: PASS/FAIL per check, non-zero exit on any FAIL. Temp DB; no LLM.
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="tbcron90-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(TMP / "d.db"),
                  TROUBADOUR_SANDBOX_ROOT=str(TMP / "sand"), TROUBADOUR_UPLOAD_ROOT=str(TMP / "up"),
                  TROUBADOUR_CRON_WAIT_S="2", TROUBADOUR_CRON_TICK_S="1",
                  TROUBADOUR_CRON_FAIL_LIMIT="5", TROUBADOUR_CRON_BACKOFF_MAX_S="86400")
from agentcore import errtext  # noqa: E402
from agentcore.client import LLMError  # noqa: E402
from server import deps  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:200]}")


store, eng = deps.store, deps.engine


def row(uid, cid):
    return next(c for c in store.cron_list(uid) if c["id"] == cid)


def notices(uid):
    return [r for r in store.feed_list(uid, after_id=0)
            if r["title"].startswith("Scheduled task")]


def wait_run_closed(uid, cid, deadline_s=10):
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        runs = store.cron_runs(uid, cid, limit=5)
        if runs and runs[0]["status"] != "running":
            return runs[0]
        time.sleep(0.1)
    return store.cron_runs(uid, cid, limit=5)[0]


def wait_last_status(uid, cid, status, deadline_s=10):
    """True once the cron row shows ``status``.

    The watcher closes the run row *before* recording the outcome, so
    polling on the run row alone races the outcome write (and the
    notice after it): under suite load the watcher thread can sit
    between the two. The cron row's last_status is written by the
    outcome itself, so it is the race-free signal.
    """
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        if row(uid, cid)["last_status"] == status:
            return True
        time.sleep(0.05)
    return False


def wait_notices(uid, deadline_s=10):
    """Notices for the account, waiting for at least one to land."""
    deadline = time.time() + deadline_s
    while time.time() < deadline:
        n = notices(uid)
        if n:
            return n
        time.sleep(0.05)
    return notices(uid)


# 1: the classifier sees explain() output, not raw exceptions
down_cooling = errtext.explain(
    LLMError("network error: endpoint down, cooling off (590s left)"),
    "https://atelier.astralkeep.com")
down_502 = errtext.explain(
    LLMError('LLM HTTP 502: {"error":{"message":"error sending request",'
             '"type":"upstream_error"}}'),
    "https://atelier.astralkeep.com")
down_429 = errtext.explain(LLMError("LLM HTTP 429: too many requests"),
                           "https://atelier.astralkeep.com")
bad_key = errtext.explain(LLMError("LLM HTTP 401: unauthorized"),
                          "https://atelier.astralkeep.com")
check("1. cooling-off / 502 / 429 are endpoint-down; 401 / sandbox / generic are not",
      errtext.is_endpoint_down(down_cooling)
      and errtext.is_endpoint_down(down_502)
      and errtext.is_endpoint_down(down_429)
      and not errtext.is_endpoint_down(bad_key)
      and not errtext.is_endpoint_down("The sandbox could not start: docker CLI not found")
      and not errtext.is_endpoint_down("That turn failed: ValueError: boom"),
      f"cooling={down_cooling[:60]!r} 502={down_502[:60]!r}")

# 2: five unreachable outcomes do not disable; five errors still do
uid = store.create_user("cron90@x.io", "pass-123")
store.settings_put(uid, {"base_url": "http://127.0.0.1:9/v1", "model": "m"})
cid = store.cron_add(uid, "check the build", "60")
for _ in range(5):
    eng._cron_outcome(uid, row(uid, cid), "unreachable")
mid = dict(row(uid, cid))
wait = mid["next_run"] - time.time()
check("2a. five endpoint-down outcomes: still enabled, failures 0, backed off, silent",
      mid["active"] == 1 and mid["failures"] == 0
      and mid["last_status"] == "unreachable"
      and 100 <= wait <= 140 and not notices(uid),
      f"{mid} wait={wait:.0f} notices={len(notices(uid))}")
for _ in range(5):
    eng._cron_outcome(uid, row(uid, cid), "error")
after = dict(row(uid, cid))
check("2b. five genuine errors after that still disable the task",
      after["active"] == 0 and after["failures"] == 5
      and after["last_status"] == "error", dict(after))

# 3 + 4: end to end, scripted turns (no LLM, no sandbox)
uid2 = store.create_user("cron90b@x.io", "pass-123")
store.settings_put(uid2, {"base_url": "http://127.0.0.1:9/v1", "model": "m"})
cid2 = store.cron_add(uid2, "watch the deploy", "60")
chat2 = store.assistant_chat(uid2)
real_submit = eng.submit_user_message


def scripted_down(user_id, chat_id, text, source="engine", label=None, **kw):
    store.events_append(chat_id, "user_message", {"text": text, "source": source})
    store.events_append(chat_id, "error", {"text": down_cooling})


def scripted_error(user_id, chat_id, text, source="engine", label=None, **kw):
    store.events_append(chat_id, "user_message", {"text": text, "source": source})
    store.events_append(chat_id, "error",
                        {"text": "The sandbox could not start: docker CLI not found"})


def scripted_ok(user_id, chat_id, text, source="engine", label=None, **kw):
    store.events_append(chat_id, "user_message", {"text": text, "source": source})
    store.events_append(chat_id, "assistant_message", {"text": "Build is green."})


eng.submit_user_message = scripted_down
eng.fire_cron(uid2, row(uid2, cid2))
run_down = wait_run_closed(uid2, cid2)
wait_last_status(uid2, cid2, "unreachable")
r_down = dict(row(uid2, cid2))
check("3a. endpoint-down turn closes 'unreachable', task stays enabled, no notice",
      run_down["status"] == "unreachable" and run_down["finished_at"]
      and r_down["active"] == 1 and r_down["failures"] == 0
      and not notices(uid2), f"run={run_down} row={r_down}")

eng.submit_user_message = scripted_error
eng.fire_cron(uid2, row(uid2, cid2))
run_err = wait_run_closed(uid2, cid2)
wait_last_status(uid2, cid2, "error")
r_err = dict(row(uid2, cid2))
n_err = wait_notices(uid2)
check("3b. genuine-error turn closes 'error', counts one failure, notice names task + error",
      run_err["status"] == "error" and run_err["finished_at"]
      and r_err["failures"] == 1
      and len(n_err) == 1 and n_err[0]["title"] == "Scheduled task failed"
      and f"(task #{cid2})" in n_err[0]["body"]
      and "The sandbox could not start" in n_err[0]["body"],
      f"run={run_err} notice={n_err[0]['body'][:160] if n_err else None!r}")

eng.submit_user_message = scripted_ok
eng.fire_cron(uid2, row(uid2, cid2))
run_ok = wait_run_closed(uid2, cid2)
wait_last_status(uid2, cid2, "ok")
r_ok = dict(row(uid2, cid2))
check("4. a completed ok turn closes 'ok' with finished_at set and resets failures",
      run_ok["status"] == "ok" and run_ok["finished_at"]
      and r_ok["failures"] == 0 and r_ok["last_status"] == "ok",
      f"run={run_ok}")
eng.submit_user_message = real_submit

# 5: the sweep closes stale rows only, without counting a failure
uid3 = store.create_user("cron90c@x.io", "pass-123")
store.settings_put(uid3, {"base_url": "http://127.0.0.1:9/v1", "model": "m"})
cid3 = store.cron_add(uid3, "nightly sweep check", "60")
rid_old = store.cron_run_start(cid3, uid3)
store._conn.execute("UPDATE cron_runs SET started_at = ? WHERE id = ?",
                    (time.time() - 10000, rid_old))
store._conn.commit()
rid_fresh = store.cron_run_start(cid3, uid3)
closed = store.cron_runs_close_stale(3600)
runs3 = {r["id"]: r for r in store.cron_runs(uid3, cid3, limit=5)}
check("5. sweep closes the stale row as 'timeout', leaves the fresh one, count untouched",
      closed == 1 and runs3[rid_old]["status"] == "timeout"
      and runs3[rid_old]["finished_at"]
      and runs3[rid_fresh]["status"] == "running"
      and row(uid3, cid3)["failures"] == 0,
      f"closed={closed} old={runs3[rid_old]} fresh={runs3[rid_fresh]}")
store.cron_run_finish(rid_fresh, "ok")

# 6: a submit that raises closes the row instead of stranding it
uid4 = store.create_user("cron90d@x.io", "pass-123")
store.settings_put(uid4, {"base_url": "http://127.0.0.1:9/v1", "model": "m"})
cid4 = store.cron_add(uid4, "fragile submit", "60")


def raising_submit(*a, **kw):
    raise RuntimeError("boom: store locked")


eng.submit_user_message = raising_submit
eng.fire_cron(uid4, row(uid4, cid4))
run_raise = wait_run_closed(uid4, cid4)
check("6. a raising submit closes the run 'error' with finished_at set",
      run_raise["status"] == "error" and run_raise["finished_at"]
      and row(uid4, cid4)["failures"] == 1, f"run={run_raise}")
eng.submit_user_message = real_submit

# 7: the disable card names the task and the last error, cut at a word
uid5 = store.create_user("cron90e@x.io", "pass-123")
store.settings_put(uid5, {"base_url": "http://127.0.0.1:9/v1", "model": "m"})
cid5 = store.cron_add(uid5, "check " + "x" * 100, "60")
for _ in range(5):
    eng._cron_outcome(uid5, row(uid5, cid5), "error",
                      detail="The sandbox could not start: docker CLI not found")
off = [r for r in notices(uid5) if r["title"] == "Scheduled task turned off"]
check("7. turned-off notice names task id + last error, name cut at a word boundary",
      len(off) == 1 and f"(task #{cid5})" in off[0]["body"]
      and "Last error: The sandbox could not start" in off[0]["body"]
      and "\u201ccheck\u2026\u201d" in off[0]["body"]
      and "xxxx" not in off[0]["body"],
      f"{off[0]['body'][:220] if off else None!r}")

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
