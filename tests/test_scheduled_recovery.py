"""Scheduled recovery (#108) using real SQLite and scripted engine events."""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
tmp = Path(tempfile.mkdtemp(prefix="scheduled-recovery-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "store.db"),
                  TROUBADOUR_CRON_TICK_S="30", TROUBADOUR_SANDBOX_ROOT=str(tmp / "sand"),
                  TROUBADOUR_UPLOAD_ROOT=str(tmp / "uploads"))
from server import deps  # noqa: E402

s, engine = deps.store, deps.engine
uid = s.create_user("schedule@example.test", "a-test-password")
s.settings_put(uid, {"base_url": "http://127.0.0.1:9/v1", "model": "test"})
notices, turns = [], []
engine.notify_human = lambda *args, **kw: notices.append(args)
events = []


def submit(user, chat, text, **kw):
    turns.append((text, kw))
    if events and events[0][0] == "stale":
        s.events_append(chat, "assistant_message", {"text": "earlier [verified]"})
        events.pop(0)
    s.events_append(chat, "user_message", {"text": text.strip(), **kw})
    for kind, payload in events:
        s.events_append(chat, kind, payload)


engine.submit_user_message = submit


def row(cid):
    return next(c for c in s.cron_list(uid) if c["id"] == cid)


def run(cid, *script):
    events[:] = script
    before = len(s.cron_runs(uid, cid))
    engine.fire_cron(uid, row(cid))
    end = time.monotonic() + 10
    while time.monotonic() < end:
        runs = s.cron_runs(uid, cid)
        if len(runs) > before and runs[0]["status"] != "running":
            current = row(cid)
            if current["active"] or any(f"task #{cid}," in notice[2] for notice in notices):
                return current
        time.sleep(0.01)
    raise AssertionError("scheduled run did not finish")


def check(label, ok):
    assert ok, label
    print("PASS", label)


error = ("error", {"text": "Request timeout with credential PRIVATE-DIAGNOSTIC"})
ok = ("assistant_message", {"text": "done [verified]"})
cid = s.cron_add(uid, "read the status", "3600")
first = run(cid, error)
check("first ordinary failure stays quiet", not notices and first["failures"] == 1)
check("first retry waits one scheduler tick", 28 < first["next_run"] - time.time() <= 30)
second = run(cid, error)
check("second wait doubles before recovery", 58 < second["next_run"] - time.time() <= 60)
check("normal scheduling paused for a single recovery", second["recovery"] == "recovery" and not notices)
reopened = type(s)(tmp / "store.db")
reopened.cron_runs_close_orphans()
check("pending recovery survives startup",
      [r["id"] for r in reopened.cron_list(uid) if r["recovery"] == "recovery"] == [cid])
restored = run(cid, ok)
check("recovery is a background turn with redacted context",
      turns[-1][1]["source"] == "engine" and "PRIVATE-DIAGNOSTIC" not in turns[-1][0]
      and f"task #{cid}" in turns[-1][0] and "run #" in turns[-1][0])
check("verified recovery restores the cadence quietly",
      not restored["recovery"] and restored["failures"] == 0 and restored["active"]
      and restored["next_run"] > time.time() + 3500 and not notices)
check("one recovery in run history", [r["triggered_by"] for r in s.cron_runs(uid, cid)]
      == ["recovery", "retry", "scheduler"])
cid = s.cron_add(uid, "can write externally", "60")
risk = run(cid, ("tool_call", {"name": "post"}), error)
check("no replay after possible external effect", not risk["active"] and not risk["recovery"])
cid = s.cron_add(uid, "inspect", "60")
run(cid, error)
run(cid, error)
failed = run(cid, error)
check("failed recovery escalates once and cannot queue itself",
      not failed["active"] and not failed["recovery"] and len(notices) == 2)
check("escalations omit raw diagnostic text", "PRIVATE-DIAGNOSTIC" not in str(notices))
cid = s.cron_add(uid, "old prompt", "60")
stale = run(cid, error)
s.cron_update(uid, cid, prompt="new prompt")
n = len(turns)
engine.fire_cron(uid, stale)
check("editing cancels stale retry", len(turns) == n and not row(cid)["recovery"])
stale = run(cid, error)
s.cron_update(uid, cid, active=False)
engine.fire_cron(uid, stale)
check("manual disable wins", len(turns) == n + 1 and not row(cid)["active"])

cid = s.cron_add(uid, "restart check", "60")
pending = run(cid, error)
claimed = s.cron_claim(uid, pending, "retry")
check("overlapping ticks cannot start a second attempt",
      claimed and s.cron_claim(uid, pending, "retry") is None)
stopped = []
s.cron_runs_close_orphans(stopped)
s.cron_runs_close_orphans(stopped)
check("interrupted retry is held for one owner decision",
      len(stopped) == 1 and not row(cid)["active"] and not row(cid)["recovery"])
cid = s.cron_add(uid, "edit in flight", "60")
pending = run(cid, error)
claimed = s.cron_claim(uid, pending, "retry")
s.cron_update(uid, cid, active=False)
s.cron_complete(pending, claimed, "ok", 30)
check("a late success cannot re-enable a disabled task", not row(cid)["active"])
cid = s.cron_add(uid, "verify", "60")
run(cid, error)
run(cid, error)
unverified = run(cid, ("assistant_message", {"text": "I need access [needs-owner]"}))
check("unverified recovery stays off", not unverified["active"])

cid = s.cron_add(uid, "another scheduled task", "60")
first = row(cid)
claim = s.cron_claim(uid, first, "scheduler")
other = s.cron_add(uid, "same hidden chat", "60")
check("same-channel overlap stays pending", claim and s.cron_claim(uid, row(other), "scheduler") is None)
s.cron_complete(first, claim, "ok", 30)
check("deferred task can still run", run(other, ok)["last_status"] == "ok")

cid = s.cron_add(uid, "manual verification", "60")
run(cid, error)
pending = run(cid, error)
events[:] = [ok]
engine.fire_cron(uid, pending, "manual")
check("manual run during verification uses recovery instructions",
      "Background recovery" in turns[-1][0])
end = time.monotonic() + 10
while s.cron_runs(uid, cid)[0]["status"] == "running" and time.monotonic() < end:
    time.sleep(0.01)
check("manual verification retains manual provenance",
      s.cron_runs(uid, cid)[0]["triggered_by"] == "manual" and not row(cid)["recovery"])

for kind, payload in (("tool_result", {"ok": False}),
                      ("approval_resolved", {"decision": "deny"}),
                      ("interrupted", {})):
    cid = s.cron_add(uid, "verify the outcome", "60")
    run(cid, error)
    run(cid, error)
    stopped = run(cid, (kind, payload), ok)
    check(f"{kind} failure overrides a claimed verification", not stopped["active"])

for label, script in (
        ("stale answer before silent recovery", [("stale", {})]),
        ("second turn cannot verify this run", [("user_message", {"text": "different task"}), ok]),
        ("final response supersedes earlier marker", [ok, ("assistant_message", {"text": "uncertain"})])):
    cid = s.cron_add(uid, "check the current run", "60")
    run(cid, error)
    run(cid, error)
    check(label, not run(cid, *script)["active"])
