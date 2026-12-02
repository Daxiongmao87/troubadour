"""One account's stuck background job never holds the other accounts.

Expected values, written before running (live, 2026-11-30: an account whose endpoint was down
retried with backoff inline on the nightly loop, and the owner's Feed pass never started):

1. spawn() returns at once while the job runs on its own thread; the same job for the same
   account is refused while it runs; another account's job starts
2. the nightly loop: account A's pass is stuck; account B's pass AND B's Feed refresh still run
   within a tick
3. the heartbeat loop: A's tick is stuck; B's tick still runs

Script-style: PASS/FAIL per check, non-zero exit on any FAIL.
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
tmp = Path(tempfile.mkdtemp(prefix="tbjobs-"))
os.environ.update(TROUBADOUR_ENV_FILE="", TROUBADOUR_DB_PATH=str(tmp / "d.db"))

from server import account_jobs, config, deps, heartbeat, nightly  # noqa: E402
from server.db import Store  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'PASS' if ok else 'FAIL'} {name} {str(detail)[:160]}")


# 1
gate = threading.Event()
ran: list = []
t0 = time.time()
first = account_jobs.spawn("x", 1, lambda: (ran.append(1), gate.wait(10)))
quick = time.time() - t0 < 0.5
time.sleep(0.2)
again = account_jobs.spawn("x", 1, lambda: ran.append("dup"))
other = account_jobs.spawn("x", 2, lambda: ran.append(2))
time.sleep(0.3)
gate.set()
check("1. spawn returns at once, refuses a duplicate while running, runs another account",
      first and quick and not again and other and ran.count(1) == 1 and 2 in ran and "dup" not in ran, str(ran))

# 2: nightly loop
store = Store(str(tmp / "d.db"))
deps.store = store
a = store.create_user("a@e.dev", "pass-123")
b = store.create_user("b@e.dev", "pass-123")
stuck = threading.Event()
seen = {"fire": [], "feed": []}


def fake_fire(uid):
    seen["fire"].append(uid)
    if uid == a:
        stuck.wait(30)


nightly._fire = fake_fire
nightly.feed_refresh = lambda store_, engine, uid, now=None, wait=False: seen["feed"].append(uid)
config.CRON_TICK_S, config.NIGHTLY_ENABLED = 0.1, True
stop = threading.Event()
th = threading.Thread(target=nightly.nightly_loop, args=(stop,), daemon=True)
th.start()
time.sleep(1.0)
stop.set()
th.join(5)
check("2. the nightly loop: A's pass is stuck, B's pass and B's Feed refresh still run",
      a in seen["fire"] and b in seen["fire"] and b in seen["feed"] and not th.is_alive(), str(seen))
stuck.set()

# 3: heartbeat loop
hb_stuck = threading.Event()
ticks: list = []


def fake_tick(store_, engine, uid, settings, now=None):
    ticks.append(uid)
    if uid == a:
        hb_stuck.wait(30)
    return 0


class Eng:
    def user_busy_human(self, uid):
        return False


deps.engine = Eng()
for uid in (a, b):
    store.settings_put(uid, {"base_url": "http://x/v1", "model": "m", "proactive": "all"})
heartbeat.tick = fake_tick
config.HEARTBEAT_TICK_S, config.HEARTBEAT_ENABLED = 0.1, True
stop2 = threading.Event()
th2 = threading.Thread(target=heartbeat.heartbeat_loop, args=(stop2,), daemon=True)
th2.start()
time.sleep(1.0)
stop2.set()
th2.join(5)
check("3. the heartbeat loop: A's tick is stuck, B's tick still runs", a in ticks and b in ticks, str(ticks))
hb_stuck.set()

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
