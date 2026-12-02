"""Dormant accounts do not cost a running desktop each; stale sessions
and open database files are cleaned up (reliability audit H-1, H-2, H-3).

Mechanism pinned:

  H-1  ``Engine.warm_start`` ensured a sandbox for EVERY account at
       every boot. The live host held 930 accounts -- 912 running
       containers, ~90 GB of RAM, almost all of it test accounts that
       never came back -- and a restart re-booted them sequentially. A
       sandbox is now warmed only for an account seen within
       ``TROUBADOUR_WARM_ACTIVE_DAYS`` (default 14; 0 = every account,
       the old behaviour). "Seen" is ``users.last_seen``: set at
       sign-up and sign-in, refreshed at most hourly by authenticated
       requests, backfilled for existing accounts from their newest
       session. A dormant account's sandbox still starts lazily on its
       first turn.
  H-2  expired ``sessions`` rows were deleted only if their own token
       was presented again (1,044 rows, all expired, in the live DB).
       Creating a session now reaps every expired one.
  H-3  the SQLite files (API keys in the clear, password hashes) were
       created 0644. They are 0600.

Script-style like the other tests/: PASS/FAIL per check, non-zero exit
on any FAIL. In-process, temp store, stub manager.
"""
from __future__ import annotations

import os
import stat
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="tbah-", dir=os.environ.get("TMPDIR") or None)
os.environ.update(TROUBADOUR_DB_PATH=TMP + "/d.db",
                  TROUBADOUR_SANDBOX_ROOT=TMP + "/sand")
sys.path.insert(0, ROOT)

from server import config  # noqa: E402
from server.bus import Hub  # noqa: E402
from server.db import Store  # noqa: E402
from server.engine import Engine  # noqa: E402

RESULTS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok))
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail[:160]}")


class Box:
    def __init__(self):
        self.ensured: list[int] = []

    def ensure(self, uid):
        self.ensured.append(uid)


def sql(store, stmt, *args):
    with store._lock:
        store._conn.execute(stmt, args)
        store._conn.commit()


store = Store(TMP + "/a.db")
a = store.create_user("a@t.co", "secret1")           # signed up just now
b = store.create_user("b@t.co", "secret1")           # dormant
c = store.create_user("c@t.co", "secret1")           # recent but paused
store.settings_put(c, {"paused": True})
day = 86400
sql(store, "UPDATE users SET last_seen = ? WHERE id = ?",
    int(time.time()) - 60 * day, b)

box = Box()
eng = Engine(store=store, manager=box, hub=Hub())
config.WARM_ACTIVE_DAYS = 14
eng.warm_start()
check("H-1 a recently seen account is warmed", a in box.ensured,
      str(box.ensured))
check("H-1 a dormant account is not warmed", b not in box.ensured,
      str(box.ensured))
check("H-1 a paused account is still left stopped", c not in box.ensured,
      str(box.ensured))
box.ensured.clear()
config.WARM_ACTIVE_DAYS = 0
eng.warm_start()
check("H-1 WARM_ACTIVE_DAYS=0 restores warm-everyone (not paused)",
      sorted(box.ensured) == [a, b], str(box.ensured))

# the cap bounds a restart however many accounts look recent
many = Store(TMP + "/many.db")
ids = [many.create_user(f"m{i}@t.co", "secret1") for i in range(12)]
for rank, uid_ in enumerate(ids):          # later ids were seen more recently
    sql(many, "UPDATE users SET last_seen = ? WHERE id = ?",
        int(time.time()) - 3600 * (len(ids) - rank), uid_)
box2 = Box()
config.WARM_ACTIVE_DAYS, config.WARM_MAX = 14, 5
Engine(store=many, manager=box2, hub=Hub()).warm_start()
check("H-1 WARM_MAX warms only the N most recently seen accounts",
      sorted(box2.ensured) == sorted(ids[-5:]), str(box2.ensured))
config.WARM_MAX = 25

# a request from the dormant account counts as being seen
sql(store, "UPDATE users SET last_seen = ? WHERE id = ?",
    int(time.time()) - 60 * day, b)
tok = store.new_session(b)
row = store._conn.execute("SELECT last_seen FROM users WHERE id = ?",
                          (b,)).fetchone()
check("H-1 signing in marks the account seen",
      time.time() - row["last_seen"] < 5, str(row["last_seen"]))
sql(store, "UPDATE users SET last_seen = ? WHERE id = ?",
    int(time.time()) - 2 * 3600, b)
store.session_user(tok)
row = store._conn.execute("SELECT last_seen FROM users WHERE id = ?",
                          (b,)).fetchone()
check("H-1 an authenticated request refreshes a stale last_seen",
      time.time() - row["last_seen"] < 5, str(row["last_seen"]))
before = row["last_seen"]
time.sleep(1.1)
store.session_user(tok)
row = store._conn.execute("SELECT last_seen FROM users WHERE id = ?",
                          (b,)).fetchone()
check("H-1 ...but not on every request (throttled to hourly)",
      row["last_seen"] == before, f"{before} -> {row['last_seen']}")

# migration backfill: an old DB gets last_seen from its newest session
legacy = Store(TMP + "/legacy.db")
lu = legacy.create_user("l@t.co", "secret1")
sql(legacy, "UPDATE users SET last_seen = 0, created_at = ? WHERE id = ?",
    int(time.time()) - 90 * day, lu)
sql(legacy, "INSERT INTO sessions (token_hash, user_id, created_at) "
    "VALUES ('x', ?, ?)", lu, int(time.time()) - 3 * day)
again = Store(TMP + "/legacy.db")
row = again._conn.execute("SELECT last_seen FROM users WHERE id = ?",
                          (lu,)).fetchone()
check("H-1 backfill: last_seen starts at the newest session",
      abs(row["last_seen"] - (time.time() - 3 * day)) < 10,
      str(row["last_seen"]))

# --- H-2 ---------------------------------------------------------------------
s2 = Store(TMP + "/s.db")
u = s2.create_user("s@t.co", "secret1")
old = int(time.time()) - config.SESSION_TTL_S - 100
for i in range(5):
    sql(s2, "INSERT INTO sessions (token_hash, user_id, created_at) "
        "VALUES (?, ?, ?)", f"dead{i}", u, old)
fresh = s2.new_session(u)
n_dead = s2._conn.execute("SELECT COUNT(*) FROM sessions WHERE "
                          "token_hash LIKE 'dead%'").fetchone()[0]
check("H-2 creating a session reaps every expired one", n_dead == 0,
      f"{n_dead} expired rows left")
check("H-2 the new session survives and works",
      s2.session_user(fresh) is not None)

# --- H-3 ---------------------------------------------------------------------
for suffix in ("", "-wal", "-shm"):
    p = TMP + "/a.db" + suffix
    if os.path.exists(p):
        mode = stat.S_IMODE(os.stat(p).st_mode)
        check(f"H-3 a.db{suffix or ' (main)'} is 0600", mode == 0o600,
              oct(mode))

failed = [n for n, ok in RESULTS if not ok]
print(f"TOTAL {len(RESULTS)} FAIL {len(failed)}")
sys.exit(1 if failed else 0)
